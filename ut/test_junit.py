from ut import *
from ut import ut_exec_defs
from ut.ut_dummy_defs import *
from ut.ut_exec_defs import gen_exec_step_desc
from xeet import XeetException
from xeet.common import in_windows
from xeet.core import TestsCriteria
from xeet.core.api import XeetRunSettings
from xeet.core.events import EventReporter
from xeet.reporters import JunitReporter
from datetime import datetime
import xml.etree.ElementTree as ET
import glob
import os
import re


_CLASSNAME = "main"  # The stem of the unit tests' configuration file
_FAILED, _PRE_FAILS, _BAD_STEP, _SKIPPED = "failed", "pre_fails", "bad_step", "skipped"
_PASSED, _EXPECTED_FAIL, _UNEXPECTED_PASS = "passed", "expected_fail", "unexpected_pass"
_POST_FAILS, _FAIL_POST_FAILS = "post_fails", "fail_post_fails"
_NO_COMMAND = "no_command"


def _report_path(name: str = "report.xml") -> str:
    return os.path.join(xeet_ut_dir_name(), name)


def _run(xut: XeetUnittest, path: str = "", **kwargs) -> ET.Element:
    path = path or _report_path()
    xut.driver().rti.add_run_reporter(JunitReporter(path=path))
    xut.driver().run(XeetRunSettings(**kwargs))
    return ET.parse(path).getroot()


def _suites(root: ET.Element) -> list[ET.Element]:
    return root.findall("testsuite")


def _case(root: ET.Element, name: str, suite: int = 0) -> ET.Element:
    ret = _suites(root)[suite].find(f"testcase[@name='{name}']")
    assert ret is not None
    return ret


def _verdict(case: ET.Element, tag: str) -> ET.Element:
    ret = case.find(tag)
    assert ret is not None
    return ret


def _msg(elem: ET.Element) -> str:
    return elem.get("message", "")


def _check_timestamp(suite: ET.Element) -> None:
    datetime.fromisoformat(suite.get("timestamp", ""))


def _verdicts(case: ET.Element) -> list[str]:
    return [c.tag for c in case if c.tag in ("failure", "error", "skipped")]


def _add_mixed_tests(xut: XeetUnittest) -> None:
    xut.add_test(_PASSED, run=[DUMMY_OK_STEP_DESC])
    xut.add_test(_FAILED, run=[DUMMY_FAILING_STEP_DESC])
    xut.add_test(_PRE_FAILS, pre_run=[DUMMY_FAILING_STEP_DESC], run=[DUMMY_OK_STEP_DESC])
    xut.add_test(_BAD_STEP, run=[{"type": "no_such_step_type"}])
    xut.add_test(_SKIPPED, skip=True, skip_reason="not today", run=[DUMMY_OK_STEP_DESC])
    xut.add_test(_EXPECTED_FAIL, expected_failure=True, run=[DUMMY_FAILING_STEP_DESC])
    xut.add_test(_UNEXPECTED_PASS, expected_failure=True, run=[DUMMY_OK_STEP_DESC])
    xut.add_test(_POST_FAILS, run=[DUMMY_OK_STEP_DESC], post_run=[DUMMY_FAILING_STEP_DESC])
    xut.add_test(_FAIL_POST_FAILS, run=[DUMMY_FAILING_STEP_DESC],
                 post_run=[DUMMY_FAILING_STEP_DESC])
    xut.add_test(_NO_COMMAND, save=True)


def test_statuses(xut: XeetUnittest):
    _add_mixed_tests(xut)
    root = _run(xut)

    assert root.tag == "testsuites"
    assert root.get("name") == "xeet"
    suites = _suites(root)
    assert len(suites) == 1
    suite = suites[0]
    #  A single iteration and permutation need no scope in the names
    assert suite.get("name") == "xeet"
    assert (suite.get("tests"), suite.get("failures"), suite.get("errors"),
            suite.get("skipped")) == ("10", "3", "3", "1")
    assert (root.get("tests"), root.get("failures"), root.get("errors")) == ("10", "3", "3")
    assert root.get("skipped") is None  # Not part of the schema
    _check_timestamp(suite)
    for elem in [root, suite] + list(suite.iter("testcase")):
        assert re.fullmatch(r"\d+\.\d{3}", elem.get("time", ""))

    #  The cases keep the order of the tests
    cases = suite.findall("testcase")
    assert [c.get("name") for c in cases] == [
        _PASSED, _FAILED, _PRE_FAILS, _BAD_STEP, _SKIPPED, _EXPECTED_FAIL, _UNEXPECTED_PASS,
        _POST_FAILS, _FAIL_POST_FAILS, _NO_COMMAND]
    assert {c.get("classname") for c in cases} == {_CLASSNAME}

    #  Passed, also as expected failures, are plain cases
    for name in (_PASSED, _EXPECTED_FAIL):
        assert len(_case(root, name)) == 0

    failure = _case(root, _FAILED).find("failure")
    assert failure is not None
    assert failure.get("type") == "Failed"
    assert failure.get("message") == "Run step #0 failed: Dummy step failure"
    assert failure.text == "Run step #0 failed: Dummy step failure"

    #  No failure text to tell, so the status tells
    unexpected = _case(root, _UNEXPECTED_PASS).find("failure")
    assert unexpected is not None
    assert (unexpected.get("type"), unexpected.get("message")) == ("Unexpected pass",) * 2

    for name, status in ((_PRE_FAILS, "Pre-test error"), (_BAD_STEP, "Initialization error")):
        error = _case(root, name).find("error")
        assert error is not None
        assert error.get("type") == status
        assert error.get("message")
    assert "Unknown step type" in _msg(_verdict(_case(root, _BAD_STEP), "error"))

    #  The only thing to tell is the reason of the status
    no_command = _case(root, _NO_COMMAND).find("error")
    assert no_command is not None
    assert (no_command.get("type"), no_command.get("message")) == ("Not run", "No command")

    skipped = _case(root, _SKIPPED).find("skipped")
    assert skipped is not None
    assert skipped.get("message") == "not today"
    assert _verdicts(_case(root, _SKIPPED)) == ["skipped"]


def test_post_run_failures(xut: XeetUnittest):
    _add_mixed_tests(xut)
    root = _run(xut)

    #  A failed post-run doesn't change the status, but is told
    case = _case(root, _POST_FAILS)
    assert _verdicts(case) == []
    assert case.findtext("system-out", "").startswith("NOTICE: Post-test failed")

    #  And doesn't hide why the test failed
    case = _case(root, _FAIL_POST_FAILS)
    assert _verdicts(case) == ["failure"]
    assert _msg(_verdict(case, "failure")) == "Run step #0 failed: Dummy step failure"
    assert "Post-run step #0 failed" in case.findtext("system-out", "")


@pytest.mark.parametrize("iterations, matrix, names", [
    (1, [], ["xeet"]),
    (2, [], ["xeet[i0]", "xeet[i1]"]),
    (1, [1, 2], ["xeet[p0]", "xeet[p1]"]),
    (2, [1, 2], ["xeet[i0][p0]", "xeet[i0][p1]", "xeet[i1][p0]", "xeet[i1][p1]"]),
])
def test_scopes(xut: XeetUnittest, iterations: int, matrix: list[int], names: list[str]):
    xut.add_test(TEST0, run=[DUMMY_OK_STEP_DESC])
    xut.add_test(TEST1, run=[DUMMY_FAILING_STEP_DESC])
    if matrix:
        xut.add_matrix("mtrx", matrix)
    xut.save()
    root = _run(xut, iterations=iterations)

    suites = _suites(root)
    assert [s.get("name") for s in suites] == names
    for suite, name in zip(suites, names):
        #  The same test of different scopes must not have the same class and name
        assert {c.get("classname") for c in suite.findall("testcase")} == \
            {name.replace("xeet", _CLASSNAME)}
        assert (suite.get("tests"), suite.get("failures")) == ("2", "1")
        _check_timestamp(suite)
    count = len(names)
    assert (root.get("tests"), root.get("failures"), root.get("errors")) == \
        (str(2 * count), str(count), "0")

    props = [[(p.get("name"), p.get("value")) for p in s.iterfind("properties/property")]
             for s in suites]
    if matrix:
        assert props == [[("matrix.mtrx", str(m))] for m in matrix] * iterations
    else:
        assert props == [[]] * count


def test_output_directory_of_each_scope(xut: XeetUnittest):
    xut.add_test(TEST0, run=[DUMMY_FAILING_STEP_DESC], save=True)
    root = _run(xut, iterations=2)

    #  The test and its steps are the same objects in every iteration, with the directory of the
    #  last of them
    outs = [_case(root, TEST0, suite).findtext("system-out", "") for suite in (0, 1)]
    assert re.search(r"Output directory: .*/i0/", outs[0])
    assert re.search(r"Output directory: .*/i1/", outs[1])


class _AbortAfterFirstTest(EventReporter):
    def __init__(self, driver) -> None:
        super().__init__()
        self.driver = driver

    def on_test_end(self, _) -> None:
        self.driver._stop_runners()


def test_aborted_run(xut: XeetUnittest):
    names = [TEST0, TEST1, TEST2]
    for name in names:
        xut.add_test(name, run=[DUMMY_OK_STEP_DESC])
    xut.save()
    xut.driver().rti.add_run_reporter(_AbortAfterFirstTest(xut.driver()))
    root = _run(xut, iterations=2)

    assert [s.get("name") for s in _suites(root)] == ["xeet[i0]", "xeet[i1]"]
    assert _verdicts(_case(root, TEST0)) == []
    for suite, name in ((0, TEST1), (0, TEST2), (1, TEST0), (1, TEST1), (1, TEST2)):
        error = _case(root, name, suite).find("error")
        assert error is not None
        assert (error.get("type"), error.get("message")) == ("Aborted", "Interrupted by user")
    assert [s.get("errors") for s in _suites(root)] == ["2", "3"]
    assert root.get("errors") == "5"


def test_aborted_matrix_permutation(xut: XeetUnittest):
    xut.add_matrix("m", ["a", "b"], reset=True)
    xut.add_test(TEST0, abort_on_failure=True, run=[DUMMY_FAILING_STEP_DESC])
    xut.add_test(TEST1, run=[DUMMY_OK_STEP_DESC], save=True)
    root = _run(xut)

    #  The tests of an aborted permutation that never started are errors, with the reason
    reason = f"Test '{TEST0}' failed, and is set to abort on failure"
    for suite in (0, 1):
        assert _verdicts(_case(root, TEST0, suite)) == ["failure"]
        error = _verdict(_case(root, TEST1, suite), "error")
        assert (error.get("type"), error.get("message")) == ("Aborted", reason)


def test_no_tests(xut: XeetUnittest):
    xut.add_test(TEST0, run=[DUMMY_OK_STEP_DESC], save=True)
    root = _run(xut, criteria=TestsCriteria(names=["no_such_test"]))
    assert (root.get("tests"), root.get("failures"), root.get("errors")) == ("0", "0", "0")
    assert not root.findall("testsuite/testcase")


def test_threads(xut: XeetUnittest):
    names = [f"test{i}" for i in range(8)]
    for i, name in enumerate(names):
        xut.add_test(name, run=[DUMMY_FAILING_STEP_DESC if i % 3 == 0 else DUMMY_OK_STEP_DESC])
    xut.save()
    root = _run(xut, jobs=3)
    assert [c.get("name") for c in root.iter("testcase")] == names
    assert root.get("tests") == "8"
    assert root.get("failures") == "3"


def _fixture_tests(xut: XeetUnittest) -> None:
    xut.add_fixture("broken_setup", setup=[DUMMY_FAILING_STEP_DESC])
    xut.add_fixture("broken_teardown", setup=[DUMMY_OK_STEP_DESC],
                    teardown=[DUMMY_FAILING_STEP_DESC])
    xut.add_test(TEST0, run=[DUMMY_OK_STEP_DESC])
    xut.add_test(TEST1, fixtures=["broken_setup"], run=[DUMMY_OK_STEP_DESC])
    xut.add_test(TEST2, fixtures=["broken_teardown"], run=[DUMMY_OK_STEP_DESC], save=True)


def test_fixtures(xut: XeetUnittest):
    _fixture_tests(xut)
    root = _run(xut)
    suite = _suites(root)[0]

    #  A fixture whose setup failed is a case of its own, telling why its tests didn't run
    cases = [c.get("name") for c in suite.findall("testcase")]
    assert cases == ["fixture:broken_setup:setup", TEST0, TEST1, TEST2]
    setup = _case(root, "fixture:broken_setup:setup")
    error = setup.find("error")
    assert error is not None
    assert error.get("type") == "Fixture setup error"
    assert "Dummy step failure" in _msg(error)
    assert setup.get("classname") == _CLASSNAME
    blocked = _case(root, TEST1).find("error")
    assert blocked is not None
    assert blocked.get("type") == "Fixture error"
    assert "broken_setup" in _msg(blocked)
    assert _verdicts(_case(root, TEST0)) == []

    #  A failed teardown doesn't change the status of any test, so it's no case. It's only told.
    assert _verdicts(_case(root, TEST2)) == []
    assert (suite.get("tests"), suite.get("errors")) == ("4", "2")
    notes = suite.findtext("system-err", "")
    assert "fixture 'broken_teardown' teardown failed" in notes
    assert "broken_setup" not in notes


_EMIT = "emit.py"


def _emit_step(rc: int, stdout: bytes = b"", stderr: bytes = b"", repeat: int = 1,
               **kwargs) -> dict:
    stdout_hex = stdout.hex() or "-"
    if repeat > 1 and stdout:
        stdout_hex += f"*{repeat}"
    cmd = ut_exec_defs.tests_utils_command(_EMIT, str(rc), stdout_hex, stderr.hex() or "-")
    return gen_exec_step_desc(cmd=cmd, **kwargs)


def test_failed_step_output(xut: XeetUnittest):
    stdout_lines = [f"out{i}".encode() for i in range(50)]
    xut.add_test(TEST0, run=[_emit_step(3, b"\n".join(stdout_lines) + b"\n", b"err0\nerr1\n",
                                        output_behavior="split")])
    xut.add_test(TEST1, run=[_emit_step(0, b"passed output\n", b"passed error\n",
                                        output_behavior="split")])
    xut.add_test(TEST2, run=[_emit_step(3, b"out\n", b"err\n")], save=True)
    root = _run(xut)

    case = _case(root, TEST0)
    assert _msg(_verdict(case, "failure")).startswith("Run step #0 failed")
    out = case.findtext("system-out", "")
    assert out.startswith("Run step #0 (exec)\nOutput directory: ")
    #  A tail, rather than all of the output
    assert "--- stdout tail ---" in out and "out49" in out and "out0\n" not in out
    assert case.findtext("system-err", "") == "err0\nerr1"

    #  A test that passes carries no output
    assert len(_case(root, TEST1)) == 0

    #  Without splitting, everything is in the output
    case = _case(root, TEST2)
    assert "out" in case.findtext("system-out", "") and "err" in case.findtext("system-out", "")
    assert case.find("system-err") is None


def test_unreadable_text(xut: XeetUnittest):
    #  Not text, color codes, and characters that no XML can have
    raw = b"ok \xff\xfe \x1b[31mred\x1b[0m \x00 nul \x0b \xed\xa0\x80\n"
    xut.add_test(TEST0, run=[_emit_step(3, raw, raw, output_behavior="split")], save=True)
    root = _run(xut)    # Fails if what was written isn't XML

    case = _case(root, TEST0)
    assert _verdicts(case) == ["failure"]
    #  Reports what happened, rather than the failure to read the output
    assert "code 3 not in allowed return codes" in _msg(_verdict(case, "failure"))
    for text in (case.findtext("system-out", ""), case.findtext("system-err", ""),
                 case.findtext("failure", "")):
        assert "red" in text and "nul" in text
        assert "\x1b" not in text and "\x00" not in text and "\x0b" not in text


def test_bounded_texts(xut: XeetUnittest):
    #  Repeated by the command, as a command line is limited (to 32767 characters on Windows)
    xut.add_test(TEST0, run=[_emit_step(0, b"y", repeat=30_000, expected_stdout="x\n")], save=True)
    root = _run(xut)

    case = _case(root, TEST0)
    failure = _verdict(case, "failure")
    text = failure.text or ""
    assert len(_msg(failure)) <= 300
    assert len(text) < 17_000
    assert "more characters]" in text
    #  Only the tail of the output
    assert len(case.findtext("system-out", "")) < 9_000


def test_bad_paths(xut: XeetUnittest, tmp_path):
    with pytest.raises(XeetException, match="Empty"):
        JunitReporter(path="")
    with pytest.raises(XeetException, match="is a directory"):
        JunitReporter(path=str(tmp_path))
    not_a_dir = tmp_path / "file"
    not_a_dir.write_text("")
    with pytest.raises(XeetException, match="Can't create the directory"):
        JunitReporter(path=str(not_a_dir / "report.xml"))

    #  The directory of the file is created
    path = tmp_path / "new" / "sub" / "report.xml"
    xut.add_test(TEST0, run=[DUMMY_OK_STEP_DESC], save=True)
    assert _run(xut, path=str(path)).get("tests") == "1"


def test_replaced_report(xut: XeetUnittest, tmp_path):
    path = tmp_path / "report.xml"
    path.write_text("old content that is not XML")
    xut.add_test(TEST0, run=[DUMMY_OK_STEP_DESC], save=True)
    assert _run(xut, path=str(path)).get("tests") == "1"
    #  Nothing is left next to it
    assert os.listdir(tmp_path) == ["report.xml"]
    if not in_windows():
        assert os.stat(path).st_mode & 0o777 == 0o644


def test_failure_to_write(xut: XeetUnittest, tmp_path, monkeypatch):
    path = tmp_path / "report.xml"
    xut.add_test(TEST0, run=[DUMMY_OK_STEP_DESC], save=True)
    xut.driver().rti.add_run_reporter(JunitReporter(path=str(path)))

    def _fail(*_, **__) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "replace", _fail)
    with pytest.raises(XeetException, match="Error writing JUnit file.*No space left"):
        xut.driver().run(XeetRunSettings())
    #  No partial report, and no temporary file
    assert os.listdir(tmp_path) == []
    assert not glob.glob(str(tmp_path / ".xeet-junit-*"))
