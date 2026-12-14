import io

import pytest

import pip._internal.cli.parser


def test_option_error_usage_is_rendered(capsys: pytest.CaptureFixture[str]) -> None:
    formatter = pip._internal.cli.parser.PrettyHelpFormatter()
    parser = pip._internal.cli.parser.ConfigOptionParser(
        usage="\n%prog [options]",
        name="test",
        formatter=formatter,
    )

    with pytest.raises(SystemExit):
        parser.error("no such option: --updgrade")

    stderr = capsys.readouterr().err
    assert "no such option: --updgrade" in stderr
    assert "Usage:" in stderr
    assert "[optparse." not in stderr
    assert "\\[options]" not in stderr


def test_color_formatter_option_strings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.setenv("TTY_COMPATIBLE", "1")
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("PIP_NO_COLOR", raising=False)
    parser = pip._internal.cli.parser.ConfigOptionParser(
        name="test", formatter=pip._internal.cli.parser.PrettyHelpFormatter()
    )
    parser.add_option("--test-option", "-t", help="A test option for colors")
    stream = io.StringIO()

    parser.print_help(stream)

    assert (
        "\x1b[32m-t\x1b[0m, \x1b[36m--test-option\x1b[0m "
        "\x1b[33m<test_option>\x1b[0m"
    ) in stream.getvalue()
