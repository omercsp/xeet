from ut import pytest, XeetUnittest, TEST0, TEST1, GROUP0, GROUP1
from xeet import xeet_version
from xeet.args import (parse_arguments, _DISPLAY_COMPONENTS, _display_component_complete,
                       _groups_complete, _tests_complete, _token_list_complete)
from xeet.core import TestsCriteria, XeetRunSettings
from xeet.reporters import BaseConsoleReporterOpts, ConsolePrinterOpts
from collections.abc import Callable
from dataclasses import replace
import argparse
import os
import sys
import xeet.__main__ as xmain
import xeet.cli as actions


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


def test_version_option(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture):
    with pytest.raises(SystemExit) as exc:
        _parse(monkeypatch, "--version")
    assert exc.value.code == 0
    assert capsys.readouterr().out.strip() == f"v{xeet_version}"


# What xrun() passes on for a command line with no options. Every case below changes the
# expectation only by what its option is meant to change, so an option that is wired to the wrong
# field fails too.
_RUN_CRITERIA = TestsCriteria(matrix_tests=False)
_LIST_CRITERIA = TestsCriteria(implicit_prmttn_tests=False)
_INFO_CRITERIA = TestsCriteria(implicit_prmttn_tests=False, abstract_tests=True)
_CRITERIA = {"run": _RUN_CRITERIA, "list": _LIST_CRITERIA, "info": _INFO_CRITERIA}


def _run_call(conf: str | None = None, junit: str | None = None,
              display: BaseConsoleReporterOpts | None = None, **settings) -> list[tuple]:
    base = XeetRunSettings(criteria=_RUN_CRITERIA, output_dir=None)  # type: ignore[arg-type]
    return [("run_tests", (conf, replace(base, **settings), display or ConsolePrinterOpts(),
                           junit))]


def _list_call(conf: str | None = None, names_only: bool = False,
               criteria: TestsCriteria = _LIST_CRITERIA) -> list[tuple]:
    return [("list_tests", (conf, names_only, criteria))]


def _info_call(conf: str | None = None, criteria: TestsCriteria = _INFO_CRITERIA,
               expand: bool = False, full: bool = False, permutation: int = -1,
               no_wrap: bool = False) -> list[tuple]:
    return [("show_test_info", (conf, criteria, expand, full, permutation, no_wrap))]


def _groups_call(conf: str | None = None) -> list[tuple]:
    return [("list_groups", (conf,))]


_CALLS: dict[str, Callable[..., list[tuple]]] = {
    "run": _run_call, "list": _list_call, "info": _info_call, "groups": _groups_call}


def _printer(verbosity: str = "", cls: type[BaseConsoleReporterOpts] = ConsolePrinterOpts
             ) -> BaseConsoleReporterOpts:
    opts = cls()
    if verbosity:
        getattr(opts, f"set_{verbosity}")()
    return opts


# option strings, value, the TestsCriteria field it sets, and what the field must hold
_FILTERS = [
    (("-g", "--group"), "g1,g2", "include_groups", ["g1", "g2"]),
    (("-G", "--require-group"), "g1,g2", "require_groups", {"g1", "g2"}),
    (("-X", "--exclude-group"), "g1,g2", "exclude_groups", {"g1", "g2"}),
    (("-t", "--test"), "t1,t2", "names", ["t1", "t2"]),
    (("-T", "--exclude-test"), "t1,t2", "exclude_names", {"t1", "t2"}),
    (("-z", "--fuzzy-test"), "z1,z2", "fuzzy_names", ["z1", "z2"]),
    (("-Z", "--fuzzy-exclude-test"), "z1,z2", "fuzzy_exclude_names", {"z1", "z2"}),
]

# What each way of asking for the log verbosity must pass on
_LOG_VERBOSITY = [([], 0), (["-v"], 1), (["-vv"], 2), (["--log-verbosity"], 1)]

_CASES: list[tuple[list[str], list[tuple]]] = [
    # no options
    (["run"], _run_call()),
    (["list"], _list_call()),
    (["info"], _info_call()),
    (["groups"], _groups_call()),
    (["dump", "schema"], [("dump_schema", ("config",))]),

    # run
    (["run", "-r", "3"], _run_call(iterations=3)),
    (["run", "--repeat", "3"], _run_call(iterations=3)),
    (["run", "-j", "4"], _run_call(jobs=4)),
    (["run", "--jobs", "4"], _run_call(jobs=4)),
    (["run", "-O", "out"], _run_call(output_dir="out")),
    (["run", "--output-dir", "out"], _run_call(output_dir="out")),
    (["run", "--junit", "res.xml"], _run_call(junit="res.xml")),
    (["run", "--deadline", "2.5"], _run_call(deadline=2.5)),
    (["run", "-x"], _run_call(fail_fast=True)),
    (["run", "--fail-fast"], _run_call(fail_fast=True)),
    (["run", "--randomize"], _run_call(randomize=True)),
    (["run", "--no-fixtures"], _run_call(fixtures=False)),
    (["run", "--no-deps"], _run_call(deps=False)),
    (["run", "-p", "1,3"], _run_call(criteria=replace(_RUN_CRITERIA, prmttn_idxs_inc={1, 3}))),
    (["run", "--permutations", "1,3"],
     _run_call(criteria=replace(_RUN_CRITERIA, prmttn_idxs_inc={1, 3}))),
    (["run", "-P", "2"], _run_call(criteria=replace(_RUN_CRITERIA, prmttn_idxs_exc={2}))),
    (["run", "--no-permutations", "2"],
     _run_call(criteria=replace(_RUN_CRITERIA, prmttn_idxs_exc={2}))),

    # run output
    (["run", "--concise"], _run_call(display=_printer("concise"))),
    (["run", "--verbose"], _run_call(display=_printer("verbose"))),
    (["run", "--quiet"], _run_call(display=_printer("quiet"))),
    (["run", "--full-timing"], _run_call(display=ConsolePrinterOpts(full_timing=True))),
    (["run", "--display", "+criteria,-header"],
     _run_call(display=ConsolePrinterOpts(criteria=True, header=False))),
    (["run", "--debug"], _run_call(debug=True, display=_printer(cls=BaseConsoleReporterOpts))),
    (["run", "--debug", "--concise"],
     _run_call(debug=True, display=_printer("concise", BaseConsoleReporterOpts))),

    # list
    (["list", "-a"], _list_call(criteria=replace(_LIST_CRITERIA, abstract_tests=True))),
    (["list", "--all"], _list_call(criteria=replace(_LIST_CRITERIA, abstract_tests=True))),
    (["list", "--names-only"], _list_call(names_only=True)),

    # list and info
    *[([cmd, "--no-matrix-tests"], _CALLS[cmd](criteria=replace(_CRITERIA[cmd],
                                                                matrix_tests=False)))
      for cmd in ("list", "info")],
    *[([cmd, "--show-permutations-tests"],
       _CALLS[cmd](criteria=replace(_CRITERIA[cmd], implicit_prmttn_tests=True)))
      for cmd in ("list", "info")],

    # info
    (["info", "-x"], _info_call(expand=True)),
    (["info", "--expand"], _info_call(expand=True)),
    (["info", "-f"], _info_call(full=True)),
    (["info", "--full"], _info_call(full=True)),
    (["info", "--no-wrap"], _info_call(no_wrap=True)),
    (["info", "-p", "2"], _info_call(permutation=2)),
    (["info", "--permutation", "2"], _info_call(permutation=2)),

    # dump
    (["dump", "schema", "-t", "unified"], [("dump_schema", ("unified",))]),
    (["dump", "schema", "--type", "test"], [("dump_schema", ("test",))]),
    (["dump", "test", "-t", "t1"], [("dump_test", (None, "t1"))]),
    (["dump", "test", "--test-name", "t1", "-c", "x.yaml"], [("dump_test", ("x.yaml", "t1"))]),
    (["dump", "test", "-t", "t1", "--conf", "x.yaml"], [("dump_test", ("x.yaml", "t1"))]),
    (["dump", "config"], [("dump_config", (None, None))]),
    (["dump", "config", "-c", "x.yaml"], [("dump_config", ("x.yaml", None))]),
    (["dump", "config", "--conf", "x.yaml"], [("dump_config", ("x.yaml", None))]),
    (["dump", "config", "-p", "tests"], [("dump_config", (None, "tests"))]),
    (["dump", "config", "--path", "tests"], [("dump_config", (None, "tests"))]),

    # global options
    (["--no-colors", "groups"], [("disable_colors", ())] + _groups_call()),
    (["--no-colors", "dump", "schema"], [("disable_colors", ()), ("dump_schema", ("config",))]),

    # the options that every command with a configuration file has
    *[([cmd, opt, "x.yaml"], _CALLS[cmd](conf="x.yaml"))
      for cmd in _CALLS for opt in ("-c", "--conf")],
    *[([cmd, "--log-file", "f.log", *verbosity],
       [("init_logging", ("Xeet", "f.log", count))] + _CALLS[cmd]())
      for cmd in _CALLS for verbosity, count in _LOG_VERBOSITY],

    # the test filters, which run, list and info share
    *[([cmd, opt, value], _CALLS[cmd](criteria=replace(_CRITERIA[cmd], **{field: expected})))
      for cmd in _CRITERIA for opts, value, field, expected in _FILTERS for opt in opts],
]


@pytest.fixture
def cmd_line(monkeypatch: pytest.MonkeyPatch) -> Callable[..., list[tuple]]:
    calls: list[tuple] = []

    def spy(name: str) -> Callable[..., int]:
        def _spy(*args) -> int:
            calls.append((name, args))
            return 0
        return _spy

    for name in ("run_tests", "list_tests", "list_groups", "show_test_info", "dump_schema",
                 "dump_test", "dump_config"):
        monkeypatch.setattr(actions, name, spy(name))
    for name in ("init_logging", "disable_colors"):
        monkeypatch.setattr(xmain, name, spy(name))

    def run(*argv: str) -> list[tuple]:
        calls.clear()
        monkeypatch.setattr(sys, "argv", ["xeet", *argv])
        assert xmain.xrun() == 0
        return list(calls)
    return run


@pytest.mark.parametrize("argv, expected", [pytest.param(argv, expected, id=" ".join(argv))
                                            for argv, expected in _CASES])
def test_options_reach_the_actions(cmd_line: Callable[..., list[tuple]], argv: list[str],
                                   expected: list[tuple]):
    assert cmd_line(*argv) == expected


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


def test_every_option_has_a_case(monkeypatch: pytest.MonkeyPatch):
    options = {option for action in _actions(_parser(monkeypatch))
               for option in action.option_strings}
    # '--version' has a test of its own
    options -= {"-h", "--help", "--version"}
    assert options
    assert options <= {arg for argv, _ in _CASES for arg in argv}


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
