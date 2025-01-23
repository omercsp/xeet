from ut import *
from ut.ut_dummy_defs import *
from ut.ut_exec_defs import ECHOCMD, gen_exec_step_desc
from xeet.__main__ import xrun
from xeet.core.api import fetch_schema
from xeet.core.driver import xeet_driver
from pathlib import Path
import json
import os
import re
import subprocess
import sys
import yaml


#  Runs the xeet command line, and returns its exit code and what it printed
@pytest.fixture
def xeet(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture):
    monkeypatch.setattr("xeet.pr._muted", False)
    monkeypatch.setattr("xeet.pr._colors_enabled", False)

    def run(*args: str) -> tuple[int, str, str]:
        #  As each command line is a process of its own
        xeet_driver.cache_clear()
        monkeypatch.setattr(sys, "argv", ["xeet", *args])
        rc = xrun()
        out, err = capsys.readouterr()
        return rc, out, err
    return run


def test_dump_test(xut: XeetUnittest, xeet):
    xut.add_test(TEST0, short_desc="a test", run=[DUMMY_OK_STEP_DESC], save=True)

    rc, out, _ = xeet("dump", "test", "-c", xut.file_path, "-t", TEST0)
    title, desc = out.split("\n", 1)
    assert rc == 0
    assert title == f"Test '{TEST0}' descriptor:"
    assert yaml.safe_load(desc) == xut.tests[0]

    rc, _, err = xeet("dump", "test", "-c", xut.file_path, "-t", "nope")
    assert rc == 255
    assert "No such test: nope" in err


def test_dump_config(xut: XeetUnittest, xeet, tmp_path: Path):
    included = tmp_path / "included.yaml"
    included.write_text(yaml.dump({"tests": [{"name": TEST1}]}))
    xut.add_include(str(included))
    xut.add_var("v", 1)
    xut.add_test(TEST0, save=True)

    def dump(*args: str) -> object:
        rc, out, _ = xeet("dump", "config", "-c", xut.file_path, *args)
        assert rc == 0
        return yaml.safe_load(out)

    config = dump()
    assert isinstance(config, dict)
    assert config["variables"] == {"v": 1}
    #  what is included is part of the configuration
    assert [t["name"] for t in config["tests"]] == [TEST1, TEST0]

    #  a path that matches one value gives the value, and one that matches more gives a list
    assert dump("-p", "variables.v") == 1
    assert dump("-p", "variables") == {"v": 1}
    assert dump("-p", "tests[*].name") == [TEST1, TEST0]

    rc, _, err = xeet("dump", "config", "-c", xut.file_path, "-p", "nope")
    assert rc == 255
    assert "Path not found 'nope'" in err


@pytest.mark.parametrize("args, schema_type, title", [
    ([], "config", "XeetConfModel"),
    (["-t", "config"], "config", "XeetConfModel"),
    (["-t", "test"], "test", "TestModel"),
    (["-t", "unified"], "unified", "_XeetFullModel"),
])
def test_dump_schema(xeet, args: list[str], schema_type: str, title: str):
    rc, out, _ = xeet("dump", "schema", *args)
    schema = json.loads(out)
    assert rc == 0
    assert schema["title"] == title
    assert schema == fetch_schema(schema_type)


def test_groups(xut: XeetUnittest, xeet):
    xut.add_test(TEST0, groups=[GROUP1])
    xut.add_test(TEST1, groups=[GROUP0, GROUP1], save=True)
    assert xeet("groups", "-c", xut.file_path) == (0, f"{GROUP1}, {GROUP0}\n", "")


def test_list(xut: XeetUnittest, xeet):
    xut.add_test(TEST0, short_desc="the first", run=[DUMMY_OK_STEP_DESC])
    xut.add_test(TEST1, abstract=True, short_desc="a base")
    xut.add_test(TEST2, base="nope", save=True)

    def listed(*args: str) -> list[str]:
        rc, out, _ = xeet("list", "-c", xut.file_path, *args)
        assert rc == 0
        return out.splitlines()

    header, ruler, first, broken = listed()
    assert header.split() == ["Name", "Description"]
    assert ruler.split() == ["----", "-----------"]
    assert first.split(maxsplit=1) == [TEST0, "the first"]
    assert broken.split(maxsplit=1) == [TEST2, "<error: No such base test 'nope'>"]

    assert [line.split()[0] for line in listed("-a")[2:]] == [TEST0, TEST1, TEST2]
    #  the names are for completion, so only the tests that can be run
    assert listed("--names-only") == [TEST0]
    assert listed("--names-only", "-a") == [f"{TEST0} {TEST1}"]


def test_info_expansion(xut: XeetUnittest, xeet):
    xut.add_var("v", "value")
    xut.add_test(TEST0, run=[gen_dummy_step_desc(dummy_val0="is {v}")])
    xut.add_test(TEST1, run=[DUMMY_OK_STEP_DESC], save=True)

    rc, out, _ = xeet("info", "-c", xut.file_path, "-t", TEST0)
    assert rc == 0
    assert "Printable is {v}" in out
    assert "Printable is value" not in out

    rc, out, _ = xeet("info", "-c", xut.file_path, "-t", TEST0, "-x")
    assert rc == 0
    assert "Printable is value" in out

    #  the tests are separated
    rc, out, _ = xeet("info", "-c", xut.file_path, "-t", f"{TEST0},{TEST1}")
    assert rc == 0
    assert out.count("-" * 80) == 1
    assert out.index(TEST0) < out.index("-" * 80) < out.index(TEST1)


@pytest.mark.parametrize("args, shown", [
    ([], "Printable {m}"),
    (["-p", "1"], "Printable {m}"),
    (["-x"], "Printable a"),
    (["-x", "-p", "0"], "Printable a"),
    (["-x", "-p", "1"], "Printable b"),
])
def test_info_of_a_global_matrix_permutation(xut: XeetUnittest, xeet, args: list[str],
                                             shown: str):
    xut.add_matrix("m", ["a", "b"])
    xut.add_test(TEST0, run=[gen_dummy_step_desc(dummy_val0="{m}")], save=True)
    rc, out, _ = xeet("info", "-c", xut.file_path, "-t", TEST0, *args)
    assert rc == 0
    assert shown in out


@pytest.mark.parametrize("matrix, args, error", [
    (True, ["-t", TEST0, "-p", "2"], "Matrix permutation index 2 out of range"),
    (False, ["-t", TEST0, "-p", "0"], "Configuration has no global matrix"),
    (False, ["-t", "nope"], "No tests found"),
])
def test_info_errors(xut: XeetUnittest, xeet, matrix: bool, args: list[str], error: str):
    if matrix:
        xut.add_matrix("m", ["a", "b"])
    xut.add_test(TEST0, run=[DUMMY_OK_STEP_DESC], save=True)
    rc, _, err = xeet("info", "-c", xut.file_path, *args)
    assert rc == 255
    assert error in err


@pytest.mark.parametrize("args, shown", [
    ([], False),
    (["--verbose"], True),
    (["--display=+matrix_values"], True),
    (["--verbose", "--display=-matrix_values"], False),
])
def test_run_shows_matrix_values(xut: XeetUnittest, xeet, args: list[str], shown: bool):
    xut.add_matrix("m", ["a", "b"])
    xut.add_matrix("n", [1])
    xut.add_test(TEST0, run=[DUMMY_OK_STEP_DESC], save=True)
    rc, out, _ = xeet("run", "-c", xut.file_path, *args)
    assert rc == 0
    assert ("Matrix values:\n  m: a, b\n  n: 1\n" in out) == shown


def test_run_without_tests(xut: XeetUnittest, xeet):
    xut.add_test(TEST0, run=[DUMMY_OK_STEP_DESC], save=True)
    _, out, _ = xeet("run", "-c", xut.file_path, "-t", "nope")
    assert "No tests to run" in out
    assert "Running tests" not in out


@pytest.mark.parametrize("args, expected", [
    (["--display=+criteria"], "No test criteria specified. All tests will be run.\n"),
    (["--verbose"], "Test criteria (No test criteria specified. All tests will be run):\n"),
    (["--display=+criteria", "-t", TEST0], f"Explicity included tests - {TEST0}\n"),
    (["--display=+criteria", "-z", "test"], "Fuzzy included tests - test\n"),
])
def test_run_shows_criteria(xut: XeetUnittest, xeet, args: list[str], expected: str):
    xut.add_test(TEST0, run=[DUMMY_OK_STEP_DESC], save=True)
    rc, out, _ = xeet("run", "-c", xut.file_path, *args)
    assert rc == 0
    assert expected in out

    rc, out, _ = xeet("run", "-c", xut.file_path)
    assert rc == 0
    assert "criteria" not in out


#  What looks like markup or an emoji to the console
_TEXT = "[abc] [bold] :smile: [/x]"


def test_dumped_text_is_unchanged(xut: XeetUnittest, xeet):
    xut.add_var("v", _TEXT)
    xut.add_test(TEST0, short_desc=_TEXT, groups=[GROUP0], run=[DUMMY_OK_STEP_DESC], save=True)

    rc, out, _ = xeet("dump", "test", "-c", xut.file_path, "-t", TEST0)
    assert rc == 0
    assert yaml.safe_load(out.split("\n", 1)[1]) == xut.tests[0]

    rc, out, _ = xeet("dump", "config", "-c", xut.file_path, "-p", "variables.v")
    assert rc == 0
    assert out == f"{_TEXT}\n"  # a single value is printed as it is


def test_listed_text_is_unchanged(xut: XeetUnittest, xeet):
    xut.add_test(TEST0, short_desc=_TEXT, run=[DUMMY_OK_STEP_DESC])
    #  a test with an invalid name and group, which are shown all the same
    xut.add_test("bad [bold]", groups=["[g] :ok:"], save=True)

    rc, out, _ = xeet("list", "-c", xut.file_path)
    lines = out.splitlines()
    assert rc == 0
    assert lines[2].split(maxsplit=1) == [TEST0, _TEXT]
    assert lines[3].startswith("bad [bold] ")

    assert xeet("list", "-c", xut.file_path, "--names-only")[1] == f"{TEST0}\n"
    assert xeet("groups", "-c", xut.file_path)[1] == "[g] :ok:\n"


def test_error_message_is_unchanged(xut: XeetUnittest, xeet):
    xut.add_test(TEST0, save=True)
    rc, _, err = xeet("dump", "test", "-c", xut.file_path, "-t", _TEXT)
    assert rc == 255
    assert f"No such test: {_TEXT}" in err


def test_run_output_is_unchanged(xut: XeetUnittest, xeet):
    xut.add_matrix("m", [_TEXT, "other"])
    xut.add_test(TEST0, skip=True, skip_reason=_TEXT)
    xut.add_test("bad [/x]", save=True)

    rc, out, _ = xeet("run", "-c", xut.file_path, "--verbose")
    assert rc == 2
    assert f"  m: {_TEXT}, other\n" in out  # the matrix values
    assert f"(m={_TEXT})" in out  # the title of the permutation
    assert f"Running tests: {TEST0}, bad [/x]\n" in out
    assert _TEXT in out.split(f"{TEST0} ", 1)[1]  # the skip reason
    assert re.search(r"^bad \[/x\] +\[Not run\]", out, re.MULTILINE)
    assert "Initialization error (2): bad [/x], bad [/x]" in out  # once per permutation


def test_debug_output_is_unchanged(xut: XeetUnittest, xeet):
    step = gen_exec_step_desc(cmd=f"{ECHOCMD} '{_TEXT}'", name=_TEXT)
    xut.add_test(TEST0, run=[step], save=True)

    rc, out, _ = xeet("run", "-c", xut.file_path, "--debug")
    assert rc == 0
    assert f"Run step #0 (exec) '{_TEXT}'" in out.replace("Main step", "Run step")
    assert f"\n{_TEXT}\n" in out  # what the command printed


def _criteria_block(out: str) -> list[str]:
    return out[out.index("Test criteria"):].split("\n\n", 1)[0].splitlines()


@pytest.mark.parametrize("args, lines", [
    (["-z", "a,b", "-Z", "c", "-T", "d", "-g", "e", "-G", "f", "-X", "g"],
     ["Explicity excluded tests - d", "Fuzzy included tests - a, b", "Fuzzy excluded tests - c",
      "Included groups - e", "Required groups - f", "Excluded groups - g"]),
    (["-t", "a", "-p", "1,0", "-P", "2"],
     ["Explicity included tests - a", "Permutations indexes included: 0, 1",
      "Permutations indexes excluded: 2"]),
])
def test_run_criteria_lines(xut: XeetUnittest, xeet, args: list[str], lines: list[str]):
    xut.add_test(TEST0, run=[DUMMY_OK_STEP_DESC], save=True)
    _, out, _ = xeet("run", "-c", xut.file_path, "--display=+criteria", *args)
    assert _criteria_block(out) == ["Test criteria:", *lines]


def test_run_verbose_criteria_lines(xut: XeetUnittest, xeet):
    xut.add_test(TEST0, groups=[GROUP0], run=[DUMMY_OK_STEP_DESC], save=True)
    _, out, _ = xeet("run", "-c", xut.file_path, "--verbose", "-g", GROUP0)
    assert _criteria_block(out) == [
        "Test criteria:", "Explicity included tests - <none>",
        "Explicity excluded tests - <none>", "Fuzzy included tests - <none>",
        "Fuzzy excluded tests - <none>", f"Included groups - {GROUP0}", "Required groups - <none>",
        "Excluded groups - <none>"]


#  The unit tests set up logging when they are imported, so logging is tried in a process of its own
def _run_xeet(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "xeet", *args], capture_output=True, text=True,
                          timeout=60)


@pytest.mark.parametrize("verbosity, debug_lines", [([], False), (["-v"], True)])
def test_log_file(xut: XeetUnittest, tmp_path: Path, verbosity: list[str], debug_lines: bool):
    xut.add_test(TEST0, save=True)
    #  the directory of the log file is created
    log_file = tmp_path / "logs" / "xeet.log"
    res = _run_xeet("list", "-c", xut.file_path, "--log-file", str(log_file), *verbosity)

    assert res.returncode == 0, res.stderr
    assert TEST0 in res.stdout
    log = log_file.read_text()
    assert "running command 'list'" in log
    assert f"CWD is '{os.getcwd()}'" in log
    assert ("Fetch tests list" in log) == debug_lines


def test_bad_log_file(xut: XeetUnittest, tmp_path: Path):
    xut.add_test(TEST0, save=True)
    path = tmp_path / "[d]"
    path.mkdir()
    res = _run_xeet("list", "-c", xut.file_path, "--log-file", str(path))
    assert res.returncode == 0
    assert f"Log file path '{path}' is not a file" in res.stderr
    assert "Logging is disabled" in res.stderr
    assert TEST0 in res.stdout
