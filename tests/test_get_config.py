from os import chdir
from textwrap import dedent

import pytest
from click.testing import CliRunner

from dso._get_config import _filter_nested_dict, get_config
from dso.cli import dso_get_config


@pytest.mark.parametrize(
    "data, keys, expected",
    [
        ({"xxx": {"yyy": 123}}, ["xxx.yyy"], {"xxx": {"yyy": 123}}),
        ({"xxx": {"yyy": 123, "zzz": 123}}, ["xxx", "xxx.zzz"], {"xxx": {"yyy": 123, "zzz": 123}}),
        ({"xxx": {"yyy": 123, "zzz": 123}, "aaa": "bbb"}, ["xxx.yyy"], {"xxx": {"yyy": 123}}),
        ({"xxx": {"yyy": {"zzz": 123}}}, ["xxx.yyy.zzz"], {"xxx": {"yyy": {"zzz": 123}}}),
        ({"xxx": 123, "yyy": 123}, ["xxx", "yyy"], {"xxx": 123, "yyy": 123}),
        ({"xxx": {"yyy": 123, "zzz": 123, "aaa": 123}}, ["xxx.yyy", "xxx.zzz"], {"xxx": {"yyy": 123, "zzz": 123}}),
        (
            {"xxx": {"yyy": {"zzz": 123, "aaa": 123}, "bbb": 123, "ccc": {"ddd": 123}}},
            ["xxx.yyy.zzz", "xxx.yyy.aaa"],
            {"xxx": {"yyy": {"zzz": 123, "aaa": 123}}},
        ),
        # lists referenced by index are kept entirely, so that indices stay valid
        ({"xxx": [1, 2, 3], "yyy": 123}, ["xxx.1"], {"xxx": [1, 2, 3]}),
        ({"xxx": [1, 2, 3], "yyy": 123}, ["xxx.0", "xxx.2"], {"xxx": [1, 2, 3]}),
        ({"xxx": {"yyy": [{"zzz": 1}], "aaa": 2}}, ["xxx.yyy.0.zzz"], {"xxx": {"yyy": [{"zzz": 1}]}}),
    ],
)
def test_get_nested_dict(data, keys, expected):
    assert _filter_nested_dict(data, keys) == expected


def test_get_config(dso_project):
    chdir(dso_project)
    stage = dso_project / "mystage"
    stage.mkdir()
    (stage / "params.in.yaml").touch()

    (dso_project / "params.in.yaml").write_text(
        dedent(
            """\
            parent:
               foo: !path mystage/input/A.txt
               bar: !path mystage/input/B.txt
               baz: !path mystage/input/C.txt
            param: 42
            other: "rocket"
            """
        )
    )

    (stage / "dvc.yaml").write_text(
        dedent(
            """\
            stages:
               mystage01:
                 params:
                   - param
                 deps:
                   - ${ parent.foo }
                 outs:
                   - ${ parent.bar }
                 cmd: "echo Hello World!"
               mystage02:
                 params:
                   - parent.foo
                 deps:
                   - parent.bar
                   - ${ param }
                 cmd: ""
               mystage03:
                 deps:
                   - /some/path/${ parent.foo }/xxx/${other}
            """
        )
    )

    # raises an error because there are multiple stages
    with pytest.raises(SystemExit):
        get_config("mystage")

    assert get_config("mystage", all=True) == {
        "parent": {"foo": "input/A.txt", "bar": "input/B.txt", "baz": "input/C.txt"},
        "param": 42,
        "other": "rocket",
    }

    assert get_config("mystage:mystage01") == {"parent": {"foo": "input/A.txt", "bar": "input/B.txt"}, "param": 42}
    assert get_config("mystage:mystage02") == {"parent": {"foo": "input/A.txt"}, "param": 42}
    assert get_config("mystage:mystage03") == {"parent": {"foo": "input/A.txt"}, "other": "rocket"}


def test_get_config_order(dso_project):
    chdir(dso_project)
    stage = dso_project / "mystage"
    stage.mkdir()
    (stage / "params.in.yaml").touch()

    (dso_project / "params.in.yaml").write_text(
        dedent(
            """\
            B1:
               C: 5
               A: 42
               D: 600
               B: 20
               Z: 19
               X: 27
            A1:
              - C
              - B
              - A
              - Z
              - X
            Z1:
              ZZ1: 1
              ZZ7: 2
              ZZ3: 42
              ZZ2: 0
            X1: "bar"
            """
        )
    )

    (stage / "dvc.yaml").write_text(
        dedent(
            """\
            stages:
               mystage01:
                 params:
                   - B1
                   - Z1.ZZ3
                   - Z1.ZZ7
                   - A1
                   - X1
                 cmd: "echo Hello World!"
            """
        )
    )

    config = get_config("mystage")
    assert list(config) == ["B1", "A1", "Z1", "X1"]
    assert config["A1"] == ["C", "B", "A", "Z", "X"]
    assert list(config["Z1"]) == ["ZZ7", "ZZ3"]
    assert list(config["B1"]) == ["C", "A", "D", "B", "Z", "X"]


def test_get_config_list_index(dso_project):
    """Test that list items referenced by index (`${ files.0 }` or `${ files[0] }`) are supported, see #127"""
    chdir(dso_project)
    stage = dso_project / "mystage"
    stage.mkdir()
    (stage / "params.in.yaml").write_text(
        dedent(
            """\
            files:
              - !path input/A.txt
              - !path input/B.txt
            other: "rocket"
            """
        )
    )

    (stage / "dvc.yaml").write_text(
        dedent(
            """\
            stages:
               mystage01:
                 deps:
                   - ${ files.0 }
                 outs:
                   - ${ files[1] }
                 cmd: "echo Hello World!"
            """
        )
    )

    assert get_config("mystage") == {"files": ["input/A.txt", "input/B.txt"]}


def test_get_config_matrix(dso_project):
    """Test that get-config is compatible with dvc's matrix feature"""
    chdir(dso_project)
    stage = dso_project / "mystage"
    stage.mkdir()
    (stage / "params.in.yaml").touch()

    (dso_project / "params.in.yaml").write_text(
        dedent(
            """\
            matrix_param: ['p1', 'p2']
            A: "aaa"
            B: "bbb"
            """
        )
    )

    (stage / "dvc.yaml").write_text(
        dedent(
            """\
            stages:
               mystage01:
                 matrix:
                    mp: ${ matrix_param }
                 params:
                   - A
                   - item.mp
                 outs:
                   - output/${ item.mp }
                 cmd: "echo Hello World!"
            """
        )
    )

    config = get_config("mystage")
    assert list(config) == ["A"]


def test_get_config_malformed_variable_substitution(dso_project, capfd):
    """Test that get_config warns when dvc.yaml contains malformed variable substitution syntax"""
    chdir(dso_project)
    stage = dso_project / "mystage"
    stage.mkdir()
    (stage / "params.in.yaml").touch()

    (dso_project / "params.in.yaml").write_text(
        dedent(
            """\
            test_param: "output/test.txt"
            other_param: "something"
            """
        )
    )

    (stage / "dvc.yaml").write_text(
        dedent(
            """\
            stages:
               mystage01:
                 params:
                   - other_param
                 outs:
                   - ${ test_param ]
                 cmd: "echo Hello World!"
            """
        )
    )

    config = get_config("mystage")
    # The malformed entry should not be parsed as a parameter
    assert config == {"other_param": "something"}
    # Check that a warning was emitted
    captured = capfd.readouterr()
    assert "Possible syntax error" in captured.err or "Possible syntax error" in captured.out


def test_get_config_malformed_variable_substitution_deps(dso_project, capfd):
    """Test that get_config warns when deps section has malformed variable substitution"""
    chdir(dso_project)
    stage = dso_project / "mystage"
    stage.mkdir()
    (stage / "params.in.yaml").touch()

    (dso_project / "params.in.yaml").write_text(
        dedent(
            """\
            test_param: "input/test.txt"
            other_param: "something"
            """
        )
    )

    (stage / "dvc.yaml").write_text(
        dedent(
            """\
            stages:
               mystage01:
                 params:
                   - other_param
                 deps:
                   - ${ test_param ]
                 cmd: "echo Hello World!"
            """
        )
    )

    config = get_config("mystage")
    assert config == {"other_param": "something"}
    captured = capfd.readouterr()
    assert "Possible syntax error" in captured.err or "Possible syntax error" in captured.out


@pytest.mark.parametrize(
    "malformed_entry",
    [
        "${ test_param ]",  # ] instead of }
        "${ test_param )",  # ) instead of }
        "${ test_param",  # no closing brace at all
        "$( test_param )",  # wrong brackets $()
        "$[ test_param ]",  # wrong brackets $[]
        "${{ test_param }}",  # double braces (GitHub Actions syntax)
    ],
)
def test_get_config_malformed_variable_patterns(dso_project, capfd, malformed_entry):
    """Test that get_config warns for various common malformed variable substitution patterns"""
    chdir(dso_project)
    stage = dso_project / "mystage"
    stage.mkdir()
    (stage / "params.in.yaml").touch()

    (dso_project / "params.in.yaml").write_text(
        dedent(
            """\
            test_param: "output/test.txt"
            other_param: "something"
            """
        )
    )

    (stage / "dvc.yaml").write_text(
        dedent(
            f"""\
            stages:
               mystage01:
                 params:
                   - other_param
                 outs:
                   - {malformed_entry}
                 cmd: "echo Hello World!"
            """
        )
    )

    config = get_config("mystage")
    assert config == {"other_param": "something"}
    captured = capfd.readouterr()
    assert "Possible syntax error" in captured.err or "Possible syntax error" in captured.out


def test_get_config_path_relative_to_root_dir(quarto_stage):
    chdir(quarto_stage)
    config1 = get_config("quarto_stage")

    chdir("..")
    config2 = get_config("quarto_stage")

    assert config1 == config2


def test_get_config_invalid_stage(dso_project):
    chdir(dso_project)
    with pytest.raises(SystemExit):
        get_config("doesntexist")


def test_get_config_cli(quarto_stage):
    runner = CliRunner()
    chdir(quarto_stage)
    result = runner.invoke(dso_get_config, ["quarto_stage"])
    assert result.exit_code == 0
    assert "quarto:" in result.output
