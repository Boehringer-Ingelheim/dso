import pytest

from dso._util import (
    _read_dot_dso_json,
    _update_dot_dso_json,
    find_files,
    find_in_parent,
    get_dso_config_from_pyproject_toml,
    git_list_files,
)


@pytest.mark.parametrize(
    "file_or_folder,recurse_barrier,expected",
    [
        [".git", None, ".git"],
        ["params.in.yaml", None, "A/params.in.yaml"],
        ["doesntexist", None, None],
        [".git", "A/B", None],
        [".git", ".", ".git"],
        ["params.in.yaml", "A", "A/params.in.yaml"],
    ],
)
def test_find_in_parent(tmp_path, file_or_folder, recurse_barrier, expected):
    subfolder = tmp_path / "A/B/C/D"
    subfolder.mkdir(parents=True)
    (tmp_path / ".git").mkdir()
    (tmp_path / "A" / "params.in.yaml").touch()
    (tmp_path / "params.in.yaml").touch()
    if expected is not None:
        expected = tmp_path / expected
    if recurse_barrier is not None:
        recurse_barrier = tmp_path / recurse_barrier
    assert find_in_parent(subfolder, file_or_folder, recurse_barrier) == expected


@pytest.mark.parametrize(
    "config,expected",
    [
        ["", {}],
        ["\n[tool.dso]\ntest_bool = true\ntest_string = 'foo'", {"test_bool": True, "test_string": "foo"}],
    ],
)
def test_get_config_from_pyproject_toml(config, expected, dso_project):
    pyproject_toml = dso_project / "pyproject.toml"
    with pyproject_toml.open("wt") as f:
        f.write(config)
    # this is necessary because `compile_config` is called by the dso_project fixture which already loads the pyproject.toml
    get_dso_config_from_pyproject_toml.cache_clear()
    config = get_dso_config_from_pyproject_toml(dso_project)
    assert config == expected


def test_dot_dso_json(dso_project):
    config = _read_dot_dso_json(dso_project)
    assert config == {}
    _update_dot_dso_json(dso_project, {"foo": "bar"})
    config = _read_dot_dso_json(dso_project)
    assert config["foo"] == "bar"
    _update_dot_dso_json(dso_project, {"xxx": "yyy"})
    config = _read_dot_dso_json(dso_project)
    assert config["foo"] == "bar"
    assert config["xxx"] == "yyy"
    _update_dot_dso_json(dso_project, {"xxx": "zzz"})
    config = _read_dot_dso_json(dso_project)
    assert config["foo"] == "bar"
    assert config["xxx"] == "zzz"


def test_git_list_files(dso_project):
    files = git_list_files(dso_project)
    assert files == [
        dso_project / x
        for x in [
            ".dvc/.gitignore",
            ".dvc/config",
            ".dvcignore",
            ".editorconfig",
            ".gitattributes",
            ".gitignore",
            ".pre-commit-config.yaml",
            "Project.toml",
            "README.md",
            "dvc.yaml",
            "params.in.yaml",
            "pyproject.toml",
        ]
    ]


def test_find_files(tmp_path):
    for x in [
        "params.in.yaml",
        "A/params.in.yaml",
        "A/B/C/params.in.yaml",
        "D/params.in.yaml/not_a_file.txt",
        "E/other.yaml",
        ".hidden/params.in.yaml",
        ".venv/lib/params.in.yaml",
        "A/.dvc/params.in.yaml",
        "A/node_modules/x/params.in.yaml",
        "outside/params.in.yaml",
    ]:
        (tmp_path / x).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / x).touch()
    proj = tmp_path
    (proj / "A" / "symlinked_dir").symlink_to(proj / "outside")
    (proj / "E" / "params.in.yaml").symlink_to(proj / "A" / "params.in.yaml")

    expected = [
        proj / x
        for x in [
            ".hidden/params.in.yaml",
            "A/B/C/params.in.yaml",
            "A/params.in.yaml",
            "E/params.in.yaml",
            "outside/params.in.yaml",
            "params.in.yaml",
        ]
    ]
    assert find_files([proj], "params.in.yaml") == expected
    # overlapping roots don't produce duplicates
    assert find_files([proj / "A", proj / "A" / "B"], "params.in.yaml") == [
        proj / "A/B/C/params.in.yaml",
        proj / "A/params.in.yaml",
    ]
