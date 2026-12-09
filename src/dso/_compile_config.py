import os
import stat
import tempfile
from collections.abc import Callable, Collection, Sequence
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from copy import deepcopy
from io import StringIO, TextIOWrapper
from pathlib import Path
from textwrap import dedent
from typing import Any

import hiyapyco
from ruamel.yaml import YAML, RoundTripConstructor, RoundTripRepresenter

from ._logging import log
from ._util import check_project_roots, find_in_parent, get_dso_config_from_pyproject_toml, get_project_root

PARAMS_YAML_DISCLAIMER = dedent(
    """\
    ################################# !!! WARNING !!! #############################################
    #                                                                                             #
    # params.yaml is AUTOMATICALLY GENERATED. DO NOT EDIT BY HAND or your changes might be lost.  #
    #                                                                                             #
    # Instead, edit `params.in.yaml` and compile the changes using `dso compile-config`.          #
    # If you do not wish to use this feature, simply delete `params.in.yaml`                      #
    # and remove this notice                                                                      #
    ###############################################################################################
    """
)


_DESTINATION: ContextVar[Path] = ContextVar("_DESTINATION")
"""Directory of the params.yaml currently being compiled. `!path` objects are adjusted relative to it."""


@contextmanager
def _destination(destination: Path):
    """Set the directory that `!path` objects are adjusted to within this context."""
    token = _DESTINATION.set(destination)
    try:
        yield
    finally:
        _DESTINATION.reset(token)


class AutoAdjustingPath(str):
    """
    Represents a YAML node that adjusts a relative path relative to a destination directory.

    The source directory (folder of the params.in.yaml file that declared the path) is stored on the object.
    The destination directory is resolved lazily from the `_destination` context. This allows parsing each
    params.in.yaml file only once and reusing the parsed object for all params.yaml files that inherit from it.

    Can be evaluated either using Ruamel during dumping YAML to file, or whenever it is cast
    to a string (e.g. by hiyapyco). To this end, __repr__ and __str__ are overridden.
    Inherits from `str` to make this compatible with hiyapyco interpolation.
    """

    yaml_tag = "!path"

    source: Path
    path: Path
    relative: bool

    def get_adjusted(self) -> Path:
        """Get the path adjusted to the current destination directory"""
        if self.relative:
            # not possible with pathlib, because pathlib requires the paths to be subpaths of each other
            return Path(os.path.relpath(self.source / self.path, _DESTINATION.get()))
        else:
            return (self.source / self.path).absolute()

    def __repr__(self):
        return str(self.get_adjusted())

    def __str__(self):
        return str(self.get_adjusted())


RoundTripRepresenter.add_representer(
    AutoAdjustingPath, lambda representer, node: representer.represent_str(str(node.get_adjusted()))
)


def _load_yaml_with_auto_adjusting_paths(
    yaml_stream: TextIOWrapper,
    missing_path_warnings: set[tuple[Path, Path]],
    relative: bool = True,
) -> list:
    """
    Load a yaml file and register a constructor for `!path` objects

    The returned `!path` objects are resolved relative to the destination directory set via `_destination`
    at the time they are evaluated.

    Parameters
    ----------
    yaml_stream
        Opened yaml file to load
    missing_path_warnings
        set in which we keep track of warnings for missing paths to ensure we are
        not emitting the same warning twice.
    relative
        If True, compile to relative paths. Otherwise compile to absolute paths.

    Returns
    -------
    List of all YAML documents in the file
    """
    # The folder of the source config file
    source = Path(yaml_stream.name).parent
    # stage name for logging purposes only
    stage = source.relative_to(get_project_root(source))

    def construct_path(constructor, node) -> AutoAdjustingPath:
        obj = AutoAdjustingPath(node.value)
        obj.source = source
        obj.path = Path(node.value)
        obj.relative = relative
        if (obj.path, source) not in missing_path_warnings and not (source / obj.path).exists():
            # Warn, but do not fail (it could also be an output path to be populated by a dvc stage)
            log.warning(f"Path {obj.path} in stage {stage} does not exist!")
            missing_path_warnings.add((obj.path, source))
        return obj

    # Subclass to avoid registering the constructor globally (ruamel registers constructors on the class)
    class _Constructor(RoundTripConstructor):
        pass

    _Constructor.add_constructor(AutoAdjustingPath.yaml_tag, construct_path)
    ruamel = YAML()
    ruamel.Constructor = _Constructor
    return list(ruamel.load_all(yaml_stream))


class _ConstantTemplate:
    """Stand-in for a jinja template whose output does not depend on the context"""

    def __init__(self, rendered: str):
        self._rendered = rendered

    def render(self, *args, **kwargs) -> str:
        return self._rendered


@contextmanager
def _cached_jinja_templates():
    """
    Memoize jinja templates compiled by hiyapyco during interpolation.

    hiyapyco compiles every string value of the config into a jinja template. Most of these strings are
    identical between configs (they are inherited) and the vast majority do not contain any jinja syntax at all.
    Within this context, compiled templates are cached by their source and strings that cannot contain
    jinja syntax are rendered only once.
    """
    env = hiyapyco.jinja2env
    # Only take the shortcut for strings without `{` if the environment uses the default jinja syntax
    can_skip_plain_strings = (
        env.line_statement_prefix is None
        and env.line_comment_prefix is None
        and all(
            delim.startswith("{")
            for delim in (env.block_start_string, env.variable_start_string, env.comment_start_string)
        )
    )
    patched_instance_attr = "from_string" in vars(env)
    original_from_string = env.from_string
    cache: dict[str, Any] = {}

    def from_string(source, globals=None, template_class=None):
        if globals is not None or template_class is not None:
            return original_from_string(source, globals, template_class)
        # `str()` is important: `!path` objects render differently depending on the destination
        key = str(source)
        try:
            return cache[key]
        except KeyError:
            template = original_from_string(key)
            if can_skip_plain_strings and "{" not in key:
                template = _ConstantTemplate(template.render())
            cache[key] = template
            return template

    env.from_string = from_string
    try:
        yield
    finally:
        if patched_instance_attr:
            env.from_string = original_from_string
        else:
            del env.from_string


def _get_list_of_configs_to_compile(paths: Sequence[Path], project_root: Path):
    """Find all files named params.in.yaml in `dir` and all subdirectories"""
    # Get all configs that are children of the current working directory
    all_configs = {x for dir in paths for x in dir.glob("**/params.in.yaml")}
    for c in all_configs:
        assert c.is_relative_to(project_root), "Config file not relative to project root"

    # Now we still need to find all config.in.yaml files in any parent directory (to enable the hierarchical compilation).
    # We can start with the input paths, as they are per definition a parent of all config files found.
    for tmp_path in paths:
        # Check each parent directory if it contains a "params.in.yaml" - If yes, add it to the list of all configs.
        # We don't need to re-check the parents of added items, because their parent is per definition also a parent
        # of a config that was already part of the list.
        while (tmp_path := find_in_parent(tmp_path.parent, "params.in.yaml", project_root)) is not None:
            all_configs.add(tmp_path)
            # we don't want to find the current config again, therefore .parent
            tmp_path = tmp_path.parent

    return all_configs


def _get_parent_configs(current_config: Path, all_configs: Collection[Path]) -> list[Path]:
    """For a particular config file, find all config files that are parent to it in a list of config files.

    The files are sorted from parent to child. The current_config is always the last item in the list.
    Pass `all_configs` as a set for efficient lookups.
    """
    if not isinstance(all_configs, set | frozenset):
        all_configs = set(all_configs)
    candidates = (d / current_config.name for d in reversed(current_config.parents))
    return [c for c in candidates if c in all_configs]


def _write_if_changed(out_file: Path, content: str) -> bool:
    """
    Write `content` to `out_file`, unless the file already has exactly this content.

    The file is written atomically, i.e. to a temporary file in the same directory that is then renamed.
    This ensures concurrent readers never see a partially written file.
    The permissions of an existing file are preserved. New files are created according to the umask.

    Returns
    -------
    True if the file was written, False if it was already up-to-date.
    """
    try:
        # newline="" disables newline translation for an exact comparison
        with out_file.open(newline="") as f:
            if f.read() == content:
                return False
    except (FileNotFoundError, UnicodeDecodeError):
        pass

    try:
        mode = stat.S_IMODE(out_file.stat().st_mode)
    except FileNotFoundError:
        umask = os.umask(0)
        os.umask(umask)
        mode = 0o666 & ~umask

    fd, tmp_name = tempfile.mkstemp(dir=out_file.parent, prefix=f".{out_file.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(content)
        os.chmod(tmp_name, mode)
        os.replace(tmp_name, out_file)
    except BaseException:
        with suppress(FileNotFoundError):
            os.unlink(tmp_name)
        raise
    return True


def _load_config(config: Path, docs: Callable[[TextIOWrapper], list], interpolate: bool):
    """Merge the yaml documents returned by `docs` using hiyapyco"""
    return hiyapyco.load(
        str(config),
        method=hiyapyco.METHOD_MERGE,
        none_behavior=hiyapyco.NONE_BEHAVIOR_OVERRIDE,
        interpolate=interpolate,
        loader_callback=docs,
    )


def compile_all_configs(paths: Sequence[Path]):
    """Compile params.in.yaml into params.yaml using Jinja2 templating and resolving recursive templates.

    paths:
        One or multiple locations within the project. Can be files or directories -- instead of files, their
        parent directory will be used. Will compile all params.in.yaml files in child directories
        and the respective parent config files.
    """
    # If files are specified, use the respective parent dir
    paths = [p.parent.resolve() if p.is_file() else p.resolve() for p in paths]

    project_root = check_project_roots(paths)
    log.info(f"Detected {project_root} as project root.")

    all_configs = _get_list_of_configs_to_compile(paths, project_root)
    log.info(f"Compiling a total of {len(all_configs)} config files.")

    dso_config = get_dso_config_from_pyproject_toml(project_root)
    # by default, use relative paths
    use_relative_paths = dso_config.get("use_relative_paths", True)

    # keep track of paths for which we emitted a warning that the path doesn't exist to ensure
    # we are only emitting one warning for each (file path, source yaml file path)
    missing_path_warnings: set[tuple[Path, Path]] = set()

    def load_docs(config: Path) -> list:
        with config.open() as f:
            return _load_yaml_with_auto_adjusting_paths(f, missing_path_warnings, relative=use_relative_paths)

    # Nearest parent config of each config (None for the top-level config)
    parent_of: dict[Path, Path | None] = {}
    for config in all_configs:
        parent_configs = _get_parent_configs(config, all_configs)
        parent_of[config] = parent_configs[-2] if len(parent_configs) > 1 else None
    has_children = {p for p in parent_of.values() if p is not None}

    # Merged (but not yet interpolated) result for each config, including all of its parents.
    # Children are merged onto the result of their parent such that each file is parsed and merged only once.
    # hiyapyco deep-copies both sides when merging two documents, so the parent's result is not modified.
    merged: dict[Path, Any] = {}
    # hiyapyco does *not* copy a document if it is the only (non-null) document in the chain of configs. To produce
    # exactly the same output (e.g. YAML merge keys referencing an anchor), we need to know if a merged result is
    # still such a parsed document. We keep a reference to each parsed document, such that ids are not reused.
    parsed_docs: dict[int, tuple[Any, Path, int]] = {}

    with _cached_jinja_templates():
        # Process parents before their children
        for config in sorted(all_configs, key=lambda x: (len(x.parts), x)):
            parent = parent_of[config]
            parent_merged = None if parent is None else merged[parent]
            docs = load_docs(config)
            for i, doc in enumerate(docs):
                if isinstance(doc, dict | list):
                    parsed_docs[id(doc)] = (doc, config, i)
            # hiyapyco gives precedence to documents later in the list
            all_docs = docs if parent_merged is None else [parent_merged, *docs]

            with _destination(config.parent):
                merged[config] = _load_config(config, lambda _, all_docs=all_docs: all_docs, interpolate=False)

                # hiyapyco interpolates in-place. Unless no other config depends on the merged result anymore,
                # we need to interpolate a copy.
                to_interpolate = merged[config]
                if config in has_children or (parent is not None and to_interpolate is parent_merged):
                    doc, source_config, doc_idx = parsed_docs.get(id(to_interpolate), (None, None, None))
                    if doc is to_interpolate and source_config is not None:
                        # load the document again instead of copying it, because deepcopy does not preserve
                        # references to anchors for merge keys.
                        to_interpolate = load_docs(source_config)[doc_idx]
                    else:
                        to_interpolate = deepcopy(to_interpolate)
                conf = _load_config(config, lambda _, doc=to_interpolate: [doc], interpolate=True)

                # an empty configuration should actually be an empty dictionary.
                if conf is None:
                    conf = {}

                with StringIO() as s:
                    s.write(PARAMS_YAML_DISCLAIMER)
                    s.write("\n")
                    YAML().dump(conf, s)
                    content = s.getvalue()

            # write config to "params.yaml" in same directory
            if _write_if_changed(config.parent / "params.yaml", content):
                log.debug(f"Compiled ./{config.relative_to(project_root)} to params.yaml")
            else:
                log.debug(f"./{config.relative_to(project_root)} [green]is already up-to-date!")

    log.info("[green]Configuration compiled successfully.")
