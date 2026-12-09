from __future__ import annotations

import json
import os
import subprocess
import sys
import tomllib
from collections.abc import Collection, Iterable, Sequence
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from functools import cache
from os import environ
from pathlib import Path

from rich.prompt import Confirm

from dso._logging import console, log


def check_project_roots(paths: Sequence[Path]) -> Path:
    """Check project roots for multiple paths and raise an error if they are ambiguous"""
    try:
        tmp_project_roots = {get_project_root(p) for p in paths}
    except FileNotFoundError:
        log.error("Not in a dso project (no .git directory found)")
        sys.exit(1)
    if len(tmp_project_roots) != 1:
        log.error("Specified paths point to an ambiguous project root.")
        sys.exit(1)
    return tmp_project_roots.pop()


def find_in_parent(start_directory: Path, file_or_folder: str, recurse_barrier: Path | None = None) -> Path | None:
    """
    Recursively walk up to the folder directory until we either find `file_or_folder` or reach the root.

    If recurse_barrier is specified, we don't recurse past this level.

    By using @cache this is efficient, even when called repeatedly.

    If the root is reached without finding the file, None is returned.
    """
    return _find_in_parent_abs(
        start_directory.absolute(),
        file_or_folder,
        recurse_barrier.absolute() if recurse_barrier is not None else None,
    )


@cache
def _find_in_parent_abs(start_directory: Path, file_or_folder: str, recurse_barrier: Path | None = None) -> Path | None:
    """
    Implementation of `_find_in_parent`, work only with absolute paths here.

    This is to ensure @cache doesn't lead to wrong results when calling this from different working directories.
    """
    if start_directory == Path("/"):
        return None
    if recurse_barrier is not None:
        if not start_directory.is_relative_to(recurse_barrier):
            return None
    if start_directory.is_file():
        return _find_in_parent_abs(start_directory.parent, file_or_folder, recurse_barrier)
    if (start_directory / file_or_folder).exists():
        return start_directory / file_or_folder
    else:
        return _find_in_parent_abs(start_directory.parent, file_or_folder, recurse_barrier)


def get_project_root(start_directory: Path) -> Path:
    """
    Find the dso project root.

    This is defined as the next parent directory that contains a `.git` directory.

    Parameters
    ----------
    start_directory : Path
        The directory to start the search from.

    Returns
    -------
    The project root

    Raises
    ------
    FileNotFoundError
        If the .git folder is not found.
    """
    proj_root = find_in_parent(start_directory, ".git")
    if proj_root is None:
        raise FileNotFoundError("Not within a dso project (No .git directory found)")
    else:
        # .parent, because proj_root points to the git directory
        return proj_root.parent


def git_list_files(dir: Path) -> list[Path]:
    """
    Recursively list all files in `dir` that are not .gitignored.

    This lists both files that are tracked and untracked by git.
    Source: https://stackoverflow.com/a/77197460/2340703
    """
    res = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=dir,
        capture_output=True,
    )
    if res.returncode:
        sys.exit(res.returncode)
    return [dir / Path(p) for p in res.stdout.decode("utf-8").strip().split("\n")]


SKIP_DIRS = frozenset(
    {
        ".git",
        ".dvc",
        ".venv",
        ".pixi",
        ".tox",
        ".nox",
        ".snakemake",
        "node_modules",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".ipynb_checkpoints",
        ".Rproj.user",
        ".nextflow",
    }
)
"""Directories that are never searched for config files, because they only contain tool data (e.g. virtual
environments or caches). Skipping them makes a big difference on network file systems."""


def find_files(
    roots: Iterable[Path], filename: str, *, skip_dirs: Collection[str] = SKIP_DIRS, max_workers: int = 16
) -> list[Path]:
    """
    Recursively find all files named `filename` in the `roots` directories.

    Directories are scanned in parallel using a thread pool. On network file systems, the walk is limited by
    the round trip per directory rather than by CPU, so parallel scanning is much faster than a sequential walk.
    Symlinks to directories are not followed and directories whose name is in `skip_dirs` are not descended into.

    Parameters
    ----------
    roots
        Directories to search
    filename
        Name of the files to find
    skip_dirs
        Names of directories to skip
    max_workers
        Number of threads to use for scanning directories

    Returns
    -------
    Sorted list of paths to all matching files
    """

    def scan(directory: str) -> tuple[list[Path], list[str]]:
        files, subdirs = [], []
        try:
            with os.scandir(directory) as it:
                for entry in it:
                    try:
                        is_dir = entry.is_dir(follow_symlinks=False)
                    except OSError:
                        continue
                    if is_dir:
                        if entry.name not in skip_dirs:
                            subdirs.append(entry.path)
                    elif entry.name == filename:
                        files.append(Path(entry.path))
        except OSError:
            # same behavior as `Path.glob`: ignore directories that cannot be read
            pass
        return files, subdirs

    result: set[Path] = set()
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        pending = {executor.submit(scan, str(root)) for root in set(roots)}
        while pending:
            done, pending = wait(pending, return_when=FIRST_COMPLETED)
            for future in done:
                files, subdirs = future.result()
                result.update(files)
                pending.update(executor.submit(scan, d) for d in subdirs)
    return sorted(result)


@cache
def get_dso_config_from_pyproject_toml(dir: Path) -> dict:
    """
    Read the pyproject.toml file when within a project and return the [tool.dso] section as dict

    If the pyproject.toml file doesn't exist, or it doesn't have a [tool.dso] section,
    an empty dictionary is returned
    """
    project_root = get_project_root(dir)
    pyproject_toml = project_root / "pyproject.toml"
    if not pyproject_toml.exists():
        return {}
    with pyproject_toml.open("rb") as f:
        data = tomllib.load(f)
    return data.get("tool", {}).get("dso", {})


def _read_dot_dso_json(dir: Path):
    """
    Read .dso.json from the project directory

    The `.dso.json` file is file that can store project-specific settings and data generated by the dso CLI.
    It is not intended to be edited by the user.

    If the file doesn not exist it just means that is has not been generated yet. We return an empty dict in such a case.
    """
    project_root = get_project_root(dir)
    dot_dso_json = project_root / ".dso.json"
    if (dot_dso_json).exists():
        with dot_dso_json.open("rb") as f:
            return json.load(f)
    else:
        return {}


def _update_dot_dso_json(dir: Path, update_dict: dict):
    """
    Update the .dso.json with `update_dict`.

    Only keys present in `update_dict` will be updated. All other keys will be left as they are.
    """
    project_root = get_project_root(dir)
    dot_dso_json = project_root / ".dso.json"
    config = _read_dot_dso_json(dir)
    config.update(update_dict)

    with dot_dso_json.open("w") as f:
        json.dump(config, f)


def check_ask_pre_commit(dir: Path):
    """
    Check if pre-commit hooks are installed and asks to install them

    If the user declines, info will be written to `.dso.json` to not ask again in the future.

    Additionally, we respect a `DSO_SKIP_CHECK_ASK_PRE_COMMIT` environment variable. If it is set
    to anything that evaluates as `True`, we skip the check and question altogether. This was a
    requirement introduced by the R API package: https://github.com/Boehringer-Ingelheim/dso/issues/50.
    """
    if environ.get("DSO_SKIP_CHECK_ASK_PRE_COMMIT", None):
        return
    config = _read_dot_dso_json(dir)
    if config.get("check_ask_pre_commit", True):
        project_root = get_project_root(dir)
        hook = project_root / ".git" / "hooks" / "pre-commit"
        # Hooks installed by either prek or the legacy pre-commit tool are accepted
        if not hook.is_file() or not any(x in hook.read_text() for x in ["prek", "pre-commit"]):
            console.print("Pre-commit hooks are not installed in this project.")
            console.print(
                "This hooks will take care of running consistency checks and automatically syncing [bold]dvc."
            )
            if Confirm.ask("[bold]Do you want to install the pre-commit hooks now?"):
                res = subprocess.run(["prek", "install"], cwd=project_root)
                if res.returncode:
                    log.error("Failed to install pre-commit hooks")
                    sys.exit(res.returncode)
                else:
                    log.info("Pre-commit hooks installed successfully")
            else:
                _update_dot_dso_json(dir, {"check_ask_pre_commit": False})
