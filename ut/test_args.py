from ut import pytest
from xeet.args import parse_arguments
import sys


def _parse(monkeypatch: pytest.MonkeyPatch, *args: str):
    monkeypatch.setattr(sys, "argv", ["xeet", *args])
    return parse_arguments()


def test_deadline_option(monkeypatch: pytest.MonkeyPatch):
    assert _parse(monkeypatch, "run").deadline is None
    assert _parse(monkeypatch, "run", "--deadline", "270").deadline == 270
    assert _parse(monkeypatch, "run", "--deadline", "0.5").deadline == 0.5


def test_fail_fast_option(monkeypatch: pytest.MonkeyPatch):
    assert not _parse(monkeypatch, "run").fail_fast
    assert _parse(monkeypatch, "run", "-x").fail_fast
    assert _parse(monkeypatch, "run", "--fail-fast").fail_fast


@pytest.mark.parametrize("value", ["0", "-1", "-0.5", "abc", "", "inf", "nan"])
def test_deadline_bad_value(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture,
                            value: str):
    with pytest.raises(SystemExit):
        _parse(monkeypatch, "run", "--deadline", value)
    assert "--deadline" in capsys.readouterr().err
