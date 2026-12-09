from click.testing import CliRunner

from dso.cli import dso


def test_root_command():
    runner = CliRunner()
    result = runner.invoke(dso)
    assert result.exit_code == 0


def test_version():
    from importlib.metadata import version

    result = CliRunner().invoke(dso, ["--version"])
    assert result.exit_code == 0
    assert result.output.strip() == f"dso, version {version('dso-core')}"


def test_import_is_lazy():
    import subprocess
    import sys

    code = """\
import sys
import dso
assert "dso.api" not in sys.modules
assert "dso._metadata" not in sys.modules
assert dso.read_params is sys.modules["dso.api"].read_params
assert dso.__version__
"""
    subprocess.run([sys.executable, "-c", code], check=True)
