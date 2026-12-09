from functools import partial
from io import StringIO
from pathlib import Path
from textwrap import dedent

import hiyapyco
import pytest
import yaml
from click.testing import CliRunner
from ruamel.yaml import YAML

from dso._compile_config import (
    _destination,
    _get_list_of_configs_to_compile,
    _get_parent_configs,
    _load_yaml_with_auto_adjusting_paths,
)
from dso.cli import dso_compile_config


def _setup_yaml_configs(tmp_path, configs: dict[str, dict]):
    for path, dict in configs.items():
        path = tmp_path / path
        path.parent.mkdir(exist_ok=True, parents=True)
        with path.open("w") as f:
            yaml.dump(dict, f)


@pytest.mark.parametrize("relative", [True, False])
@pytest.mark.parametrize("interpolate", [True, False])
def test_auto_adjusting_path(tmp_path, interpolate, relative):
    """Test that audo-adjusting paths work as expected.

    If `interpolate` is `True`, the AutoAdjustingPath object
    is already evaluated by hiyapyco, otherwise it is returned
    as an object that can be dumped by ruamel using the custom representer.
    """
    test_file = tmp_path / "params.in.yaml"
    (tmp_path / ".git").mkdir()
    destination = tmp_path / "subproject1" / "stageA"
    destination.mkdir(parents=True)
    (tmp_path / "test.txt").touch()  # create fake file, otherwise check for missing file will fail.

    with test_file.open("w") as f:
        f.write(
            dedent(
                """\
                my_path: !path ./test.txt
                """
            )
        )
    with _destination(destination):
        res = hiyapyco.load(
            str(test_file),
            method=hiyapyco.METHOD_MERGE,
            interpolate=interpolate,
            loader_callback=partial(
                _load_yaml_with_auto_adjusting_paths,
                missing_path_warnings=set(),
                relative=relative,
            ),
        )

        ruamel = YAML()
        with StringIO() as s:
            ruamel.dump(res, s)
            actual = s.getvalue()

    # using .split() to ignore differences in whitespace
    if relative:
        assert actual.split() == ["my_path:", "../../test.txt"]
    else:
        assert actual.split() == ["my_path:", f"{tmp_path}/test.txt"]


@pytest.mark.parametrize("relative", [True, False])
@pytest.mark.parametrize(
    "test_yaml,expected",
    [
        (
            """\
            A: !path dir_A
            B: "{{ A }}/B.txt"
            """,
            "dir_A/B.txt",
        ),
        (
            """\
            A: dir_A
            B: !path "{{ A }}/B.txt"
            """,
            "dir_A/B.txt",
        ),
    ],
)
def test_auto_adjusting_path_with_jinja(tmp_path, relative, test_yaml, expected):
    runner = CliRunner()
    with runner.isolated_filesystem(temp_dir=tmp_path) as td:
        td = Path(td)
        test_file = td / "params.in.yaml"
        (td / ".git").mkdir()

        # relative = true is the default for now
        # to ensure it really is the default, we don't add a configuration file
        # in that case.
        if not relative:
            (td / "pyproject.toml").write_text("[tool.dso]\nuse_relative_paths = false")

        with test_file.open("w") as f:
            f.write(dedent(test_yaml))

        result = runner.invoke(dso_compile_config, [])
        print(result.output)
        td = Path(td)
        assert result.exit_code == 0
        with (td / "params.yaml").open() as f:
            if relative:
                assert yaml.safe_load(f)["B"] == expected
            else:
                assert yaml.safe_load(f)["B"] == str(td / expected)


def test_compile_configs(tmp_path):
    runner = CliRunner()
    with runner.isolated_filesystem(temp_dir=tmp_path) as td:
        td = Path(td)
        (td / ".git").mkdir()
        _setup_yaml_configs(
            td,
            {
                "params.in.yaml": {"only_root": "foo", "value": "root", "list": [1, 2, 3]},
                "A/B/params.in.yaml": {"value": "B", "list": [3, 4]},
                "A/B/C/params.in.yaml": {"value": "C", "jinja2": "{{ only_root }}", "list": [5]},
            },
        )
        result = runner.invoke(dso_compile_config, [])
        print(result.output)
        td = Path(td)
        assert result.exit_code == 0
        with (td / "params.yaml").open() as f:
            assert yaml.safe_load(f) == {"only_root": "foo", "value": "root", "list": [1, 2, 3]}
        with (td / "A/B/params.yaml").open() as f:
            assert yaml.safe_load(f) == {"only_root": "foo", "value": "B", "list": [1, 2, 3, 4]}
        with (td / "A/B/C/params.yaml").open() as f:
            assert yaml.safe_load(f) == {"only_root": "foo", "value": "C", "list": [1, 2, 3, 4, 5], "jinja2": "foo"}


def test_compile_configs_null_override(tmp_path):
    """Test that null overrides any value"""
    runner = CliRunner()
    with runner.isolated_filesystem(temp_dir=tmp_path) as td:
        td = Path(td)
        (td / ".git").mkdir()
        _setup_yaml_configs(
            td,
            {
                "params.in.yaml": {"str": "str", "list": [1, 2, 3], "dict": {"A": 1, "B": 2}, "null": None},
                "A/B/params.in.yaml": {"str": None, "list": None, "dict": None, "null": None},
            },
        )
        result = runner.invoke(dso_compile_config, [])
        print(result.output)
        td = Path(td)
        assert result.exit_code == 0
        with (td / "params.yaml").open() as f:
            assert yaml.safe_load(f) == {"str": "str", "list": [1, 2, 3], "dict": {"A": 1, "B": 2}, "null": None}
        with (td / "A/B/params.yaml").open() as f:
            assert yaml.safe_load(f) == {"str": None, "list": None, "dict": None, "null": None}


@pytest.mark.parametrize(
    "current_config,expected",
    [
        ["params.in.yaml", ["params.in.yaml"]],
        ["A/B/C/params.in.yaml", ["params.in.yaml", "A/B/params.in.yaml", "A/B/C/params.in.yaml"]],
        ["D/params.in.yaml", ["params.in.yaml", "D/params.in.yaml"]],
        ["E/params.in.yaml", ["params.in.yaml", "E/params.in.yaml"]],
    ],
)
def test_get_parent_configs(tmp_path, current_config, expected):
    current_config = tmp_path / current_config
    expected = [tmp_path / x for x in expected]
    all_configs = {
        tmp_path / x
        for x in [
            "params.in.yaml",
            "A/B/params.in.yaml",
            "A/B/C/params.in.yaml",
            "D/params.in.yaml",
            "E/params.in.yaml",
            "E/F/params.in.yaml",
        ]
    }

    res = _get_parent_configs(current_config, all_configs)
    assert res == expected


@pytest.mark.parametrize(
    "paths,expected",
    [
        [
            ["."],
            [
                "params.in.yaml",
                "A/B/params.in.yaml",
                "A/B/C/params.in.yaml",
                "D/params.in.yaml",
                "E/params.in.yaml",
                "E/F/params.in.yaml",
            ],
        ],
        [
            ["A"],
            [
                "params.in.yaml",
                "A/B/params.in.yaml",
                "A/B/C/params.in.yaml",
            ],
        ],
        [
            ["E"],
            [
                "params.in.yaml",
                "E/params.in.yaml",
                "E/F/params.in.yaml",
            ],
        ],
        [
            ["E/F"],
            [
                "params.in.yaml",
                "E/params.in.yaml",
                "E/F/params.in.yaml",
            ],
        ],
        [
            ["A", "E/F/"],
            [
                "params.in.yaml",
                "A/B/params.in.yaml",
                "A/B/C/params.in.yaml",
                "E/params.in.yaml",
                "E/F/params.in.yaml",
            ],
        ],
        # test that parents are also compiled if no params.in.yaml is in the selected directory.
        [["E/G/"], ["params.in.yaml", "E/params.in.yaml"]],
    ],
)
def test_get_list_of_configs_to_compile(tmp_path, paths, expected):
    # pretend this is a git repo
    (tmp_path / ".git").mkdir()
    # create mock directory structure
    for x in [
        "params.in.yaml",
        "A/B/params.in.yaml",
        "A/B/C/params.in.yaml",
        "D/params.in.yaml",
        "E/params.in.yaml",
        "E/F/params.in.yaml",
        "E/G/test.qmd",
    ]:
        (tmp_path / x).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / x).touch()

    expected = [tmp_path / x for x in expected]
    paths = [tmp_path / x for x in paths]

    res = _get_list_of_configs_to_compile(paths, tmp_path)
    assert sorted(res) == sorted(expected)


# --------------------------------------------------------------------------------------------------------------------
# Equivalence tests: the optimized implementation must produce byte-identical output to the original implementation
# (dso <= v1.1.3), which parsed and merged the full chain of parent configs with hiyapyco for each config separately.
# --------------------------------------------------------------------------------------------------------------------


def _reference_load_yaml(yaml_stream, destination, missing_path_warnings, relative=True):
    """Verbatim copy of the original `_load_yaml_with_auto_adjusting_paths`"""
    import os

    from ruamel.yaml import yaml_object

    from dso._logging import log
    from dso._util import get_project_root

    ruamel = YAML()
    source = Path(yaml_stream.name).parent
    stage = source.relative_to(get_project_root(source))

    @yaml_object(ruamel)
    class AutoAdjustingPathWithLocation(str):
        yaml_tag = "!path"

        def __init__(self, path: str):
            self.path = Path(path)
            if not (source / self.path).exists():
                if (self.path, source) not in missing_path_warnings:
                    log.warning(f"Path {self.path} in stage {stage} does not exist!")
                    missing_path_warnings.add((self.path, source))

        def get_adjusted(self):
            if relative:
                return Path(os.path.relpath(source / self.path, destination))
            else:
                return (source / self.path).absolute()

        @classmethod
        def to_yaml(cls, representer, node):
            return representer.represent_str(str(node.get_adjusted()))

        def __repr__(self):
            return str(self.get_adjusted())

        def __str__(self):
            return str(self.get_adjusted())

        @classmethod
        def from_yaml(cls, constructor, node):
            return cls(node.value)

    return ruamel.load_all(yaml_stream)


def _reference_compile(project_root: Path, relative: bool) -> dict[Path, bytes]:
    """Original compilation loop. Returns the content of each params.yaml instead of writing it."""
    from dso._compile_config import PARAMS_YAML_DISCLAIMER

    all_configs = set(project_root.glob("**/params.in.yaml"))
    missing_path_warnings = set()
    result = {}
    for config in all_configs:
        configs_to_merge = sorted(
            (c for c in all_configs if config.is_relative_to(c.parent)), key=lambda x: len(x.parts)
        )
        conf = hiyapyco.load(
            *[str(x) for x in configs_to_merge],
            method=hiyapyco.METHOD_MERGE,
            none_behavior=hiyapyco.NONE_BEHAVIOR_OVERRIDE,
            interpolate=True,
            loader_callback=partial(
                _reference_load_yaml,
                destination=config.parent,
                missing_path_warnings=missing_path_warnings,
                relative=relative,
            ),
        )
        if conf is None:
            conf = {}
        out_file = project_root / "reference_output.yaml"
        with open(out_file, "w") as f:
            f.write(PARAMS_YAML_DISCLAIMER)
            f.write("\n")
            YAML().dump(conf, f)
        result[config.parent / "params.yaml"] = out_file.read_bytes()
        out_file.unlink()
    return result


EQUIVALENCE_SCENARIOS = {
    "complex": {
        "params.in.yaml": """\
            # comment at the top
            project: demo  # inline comment
            data_dir: !path data
            abs_path: /absolute/path
            defaults: &defaults
              threads: 4
              mem: 8G
            tool_a:
              <<: *defaults
              name: a
            tool_b: *defaults
            shared_list: &shared [1, 2]
            shared_list_alias: *shared
            samples:
              - name: s1
                file: !path data/s1.txt
              - name: s2
                file: !path data/missing.txt
            null_value: null
            nested:
              level1:
                level2: [1, 2, 3]
            greeting: "hello {{ project }}"
            not_jinja: "{curly} braces"
            raw: "{% raw %}{{ not_interpolated }}{% endraw %}"
            number: 1.50
            sci: 1e-3
            quoted: 'single'
            multiline: |
              line1
              line2
            folded: >
              folded
              text
            """,
        "data/s1.txt": "",
        "A/params.in.yaml": """\
            project: demo_a
            samples:
              - name: s3
                file: !path ../data/s3.txt
            ---
            nested:
              level1:
                level2: [4]
                extra: "{{ project }}-x"
            override_me: first
            ---
            # third document
            override_me: second
            """,
        "A/B/params.in.yaml": "",
        "A/B/C/params.in.yaml": """\
            data_dir: null
            tool_a:
              threads: 8
            out: !path "{{ project }}/out"
            combined: "{{ greeting }} / {{ override_me }}"
            null_value: overridden
            """,
        "A/D/params.in.yaml": """\
            tool_a:
              threads: 2
            samples: null
            project: demo_d
            """,
        "E/F/params.in.yaml": """\
            path_in_jinja: "{{ data_dir }}/sub"
            list_of_dicts:
              - a: 1
              - b: !path ../../data
            """,
        "G/params.in.yaml": "# just a comment\n",
        "G/H/params.in.yaml": "value: !path .\n",
    },
    "empty_root": {
        "params.in.yaml": "",
        "A/params.in.yaml": "a: 1\nb: '{{ a }}'\n",
        "A/B/params.in.yaml": "a: 2\nc: !path ../x\n",
        "A/B/C/params.in.yaml": "\n",
    },
    "null_documents": {
        "params.in.yaml": "~\n",
        "A/params.in.yaml": "---\n...\n---\na: [1]\n",
        "A/B/params.in.yaml": "a: [2]\n---\n~\n",
        "A/B/C/params.in.yaml": "b: '{{ a }}'\n",
    },
}


@pytest.mark.parametrize("relative", [True, False])
@pytest.mark.parametrize("scenario", EQUIVALENCE_SCENARIOS)
def test_compile_config_equivalence(tmp_path, scenario, relative, caplog):
    from dso._compile_config import compile_all_configs

    (tmp_path / ".git").mkdir()
    (tmp_path / "pyproject.toml").write_text(f"[tool.dso]\nuse_relative_paths = {str(relative).lower()}\n")
    files = EQUIVALENCE_SCENARIOS[scenario]
    for path, content in files.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(dedent(content))

    with caplog.at_level("WARNING", logger="dso"):
        expected = _reference_compile(tmp_path, relative)
    expected_warnings = sorted(r.getMessage() for r in caplog.records)
    caplog.clear()

    with caplog.at_level("WARNING", logger="dso"):
        compile_all_configs([tmp_path])
    actual = {p: p.read_bytes() for p in tmp_path.glob("**/params.yaml")}
    actual_warnings = sorted(r.getMessage() for r in caplog.records)

    assert len(expected) == sum(p.endswith("params.in.yaml") for p in files)
    assert actual.keys() == expected.keys()
    for path in expected:
        assert actual[path] == expected[path], path.relative_to(tmp_path)
    assert actual_warnings == expected_warnings

    # compiling only a subtree (and its parents) gives the same result
    for path in expected:
        path.unlink()
    compile_all_configs([tmp_path / "A"])
    for path in tmp_path.glob("**/params.yaml"):
        assert path.read_bytes() == expected[path], path.relative_to(tmp_path)


def test_write_if_changed(tmp_path):
    import os

    from dso._compile_config import _write_if_changed

    out_file = tmp_path / "params.yaml"
    umask = os.umask(0o027)
    try:
        assert _write_if_changed(out_file, "a: 1\n")
    finally:
        os.umask(umask)
    assert out_file.read_text() == "a: 1\n"
    assert out_file.stat().st_mode & 0o777 == 0o640

    # unchanged content -> file is not touched
    inode = out_file.stat().st_ino
    assert not _write_if_changed(out_file, "a: 1\n")
    assert out_file.stat().st_ino == inode

    # changed content -> permissions of the existing file are preserved
    out_file.chmod(0o604)
    assert _write_if_changed(out_file, "a: 2\n")
    assert out_file.read_text() == "a: 2\n"
    assert out_file.stat().st_mode & 0o777 == 0o604

    # no temporary files are left behind
    assert [p.name for p in tmp_path.iterdir()] == ["params.yaml"]
