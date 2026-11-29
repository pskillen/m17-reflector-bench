from m17bench import __version__
from m17bench.cli import main


def test_version_prints_and_returns_zero(capsys):
    assert main(["--version"]) == 0
    assert capsys.readouterr().out.strip() == __version__
