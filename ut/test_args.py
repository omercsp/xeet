from ut import pytest, XeetUnittest, TEST0, TEST1, GROUP0, GROUP1
from xeet.args import (parse_arguments, _DISPLAY_COMPONENTS, _display_component_complete,
                       _groups_complete, _tests_complete, _token_list_complete)
import argparse
import os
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


def _actions(parser: argparse.ArgumentParser) -> list[argparse.Action]:
    ret = []
    for action in parser._actions:
        ret.append(action)
        if isinstance(action.choices, dict):  # the sub-commands
            for sub_parser in action.choices.values():
                ret += _actions(sub_parser)
    return ret


# parse_arguments() doesn't return the parser it builds
def _parser(monkeypatch: pytest.MonkeyPatch) -> argparse.ArgumentParser:
    parsers: list[argparse.ArgumentParser] = []
    parse_args = argparse.ArgumentParser.parse_args

    def spy(self: argparse.ArgumentParser, *args, **kwargs):
        parsers.append(self)
        return parse_args(self, *args, **kwargs)

    monkeypatch.setattr(argparse.ArgumentParser, "parse_args", spy)
    _parse(monkeypatch, "groups")
    assert len(parsers) == 1
    return parsers[0]


@pytest.mark.parametrize("argv, expected", [
    # values that are refused by their type
    (["run", "-g", ""], "tokens list cannot be empty"),
    (["run", "-t", " , "], "tokens list cannot be empty"),
    (["run", "-p", ""], "index list cannot be empty"),
    (["run", "-p", "1,a"], "'a' is not a valid index"),
    (["run", "--permutations=-1"], "'-1' is not a valid index"),
    (["run", "-P", "1,,2"], "'' is not a valid index"),
    (["run", "--display", " "], "display argument cannot be empty"),
    (["run", "--display", "header"], "'header' is missing a '+' or '-' prefix"),
    (["run", "--display=+nope"], "'nope' is not a valid choice"),
    (["info", "--permutation=-1"], "-1 is an invalid positive int value"),
    (["info", "-p", "x"], "argument -p/--permutation: invalid"),
    # values that are out of range
    (["run", "-r", "0"], "repeat count"),
    (["run", "--repeat=-2"], "repeat count"),
    (["run", "-r", "x"], "argument -r/--repeat: invalid int value"),
    (["run", "-j", "0"], "number of jobs must be a positive integer"),
    (["run", "--jobs=-1"], "number of jobs must be a positive integer"),
    (["run", "-j", "x"], "argument -j/--jobs: invalid int value"),
    # options that exclude each other
    (["run", "-t", "a", "-g", "g"], "test name and groups are mutually exclusive"),
    (["run", "-t", "a", "-G", "g"], "test name and groups are mutually exclusive"),
    (["run", "-t", "a", "-X", "g"], "test name and groups are mutually exclusive"),
    (["run", "--concise", "--verbose"], "not allowed with argument --concise"),
    (["run", "--verbose", "--quiet"], "not allowed with argument --verbose"),
    (["run", "--debug", "--quiet"], "cannot use '--debug' with '--quiet'"),
    (["run", "--debug", "--verbose"], "cannot use '--debug' with '--verbose'"),
    (["run", "--debug", "--display=+header"], "cannot use '--debug' with '--display'"),
    # missing
    ([], "the following arguments are required"),
    (["dump"], "the following arguments are required"),
    (["dump", "test"], "the following arguments are required: -t/--test-name"),
    (["dump", "schema", "-t", "nope"], "invalid choice: 'nope'"),
])
def test_bad_command_line(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture,
                          argv: list[str], expected: str):
    with pytest.raises(SystemExit) as exc:
        _parse(monkeypatch, *argv)
    assert exc.value.code == 2
    assert expected in capsys.readouterr().err


@pytest.mark.parametrize("argv, field, expected", [
    (["run", "-g", " a , ,b "], "groups", ["a", "b"]),
    (["run", "-p", " 2, 1,2 "], "permutations", {1, 2}),
    (["run", "--display", " +criteria, ,-header "], "display", (["criteria"], ["header"])),
    (["info", "-p", "0"], "permutation", 0),
])
def test_option_values(monkeypatch: pytest.MonkeyPatch, argv: list[str], field: str,
                       expected: object):
    assert getattr(_parse(monkeypatch, *argv), field) == expected


@pytest.mark.parametrize("cpus, expected", [(6, 6), (None, 1), (0, 1)])
def test_jobs_without_a_number(monkeypatch: pytest.MonkeyPatch, cpus: int | None, expected: int):
    warnings: list[str] = []
    monkeypatch.setattr(os, "cpu_count", lambda: cpus)
    monkeypatch.setattr("xeet.args.pr_warn", warnings.append)
    assert _parse(monkeypatch, "run", "-j").jobs == expected
    assert bool(warnings) == (not cpus)


@pytest.mark.parametrize("prefix, expected", [
    ("", ["alpha", "beta", "gamma"]),
    ("b", ["beta"]),
    ("a", ["alpha"]),
    ("x", []),
    # what was already given isn't offered again, and stays in front of the offers
    ("beta,", ["beta,alpha", "beta,gamma"]),
    ("beta,g", ["beta,gamma"]),
    ("beta,alpha,", ["beta,alpha,gamma"]),
    ("beta,b", []),
])
def test_token_list_completion(prefix: str, expected: list[str]):
    assert _token_list_complete({"gamma", "alpha", "beta"}, prefix) == expected


def test_completion_from_the_configuration(xut: XeetUnittest):
    xut.add_test(TEST0, groups=[GROUP0])
    xut.add_test(TEST1, groups=[GROUP1, GROUP0], save=True)
    args = argparse.Namespace(conf=xut.file_path)

    assert _tests_complete("", parsed_args=args) == [TEST0, TEST1]
    assert _tests_complete(f"{TEST0},", parsed_args=args) == [f"{TEST0},{TEST1}"]
    assert _groups_complete("", parsed_args=args) == [GROUP0, GROUP1]
    assert _groups_complete(f"{GROUP1},", parsed_args=args) == [f"{GROUP1},{GROUP0}"]


def test_display_completion():
    offers = _display_component_complete("")
    assert offers == sorted(f"{op}{c}" for op in "+-" for c in _DISPLAY_COMPONENTS)
    assert _display_component_complete("+head") == ["+header"]
    assert _display_component_complete("-header,+summ") == ["-header,+summary"]


def test_options_have_their_completers(monkeypatch: pytest.MonkeyPatch):
    completers = {action.option_strings[-1]: action.completer  # type: ignore[attr-defined]
                  for action in _actions(_parser(monkeypatch)) if hasattr(action, "completer")}
    assert completers == {"--group": _groups_complete,
                          "--require-group": _groups_complete,
                          "--exclude-group": _groups_complete,
                          "--test": _tests_complete,
                          "--exclude-test": _tests_complete,
                          "--display": _display_component_complete}
