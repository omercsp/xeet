from ut import *
from ut.ut_dummy_defs import *
from ut import ut_exec_defs
from ut.ut_exec_defs import TRUE_CMD, FALSE_CMD, gen_rc_cmd, gen_sleep_cmd, gen_exec_step_desc
from xeet.core import TestsCriteria
from xeet.core.api import XeetRunSettings
from xeet.core.driver import _XeetDriver
from xeet.core.events import EventReporter
from xeet.core.result import (FixtureResult, RunResult, TestResult, TestPrimaryStatus,
                              TestSecondaryStatus, TestStatus)
from xeet.core.step import Step
from xeet.cli import show_test_info
from xeet.reporters import JunitReporter
from threading import Event, Thread
from time import monotonic
from typing import Any
import xml.etree.ElementTree as ET
import os


_WAIT = 10
_SKIPPED = TestStatus(TestPrimaryStatus.Skipped)
_INIT_ERR = TestStatus(TestPrimaryStatus.NotRun, TestSecondaryStatus.InitErr)
_TEST_ERR = TestStatus(TestPrimaryStatus.NotRun, TestSecondaryStatus.TestErr)
_FIXTURE_ERR = TestStatus(TestPrimaryStatus.NotRun, TestSecondaryStatus.FixtureErr)
_ABORTED = TestStatus(TestPrimaryStatus.NotRun, TestSecondaryStatus.Aborted)
F0 = "f0"


def _cond(cmd: str, reason: str = "", **kwargs) -> dict:
    ret: dict[str, Any] = {"cmd": cmd, **kwargs}
    if reason:
        ret["reason"] = reason
    return ret


def _rc_cmd(arg: str) -> str:
    return ut_exec_defs.tests_utils_command("rc.py", arg)


def _run(xut: XeetUnittest, **kwargs) -> RunResult:
    return xut.driver().run(XeetRunSettings(**kwargs))


def _res(run_res: RunResult, name: str = TEST0, iteration: int = 0, mtrx: int = 0) -> TestResult:
    return run_res.iter_results[iteration].mtrx_results[mtrx].results[name]


def _fixture_res(run_res: RunResult, name: str = F0) -> FixtureResult:
    ret = run_res.iter_results[0].mtrx_results[0].fixture_result(name)
    assert ret is not None
    return ret


#  Runs a test with the given conditions, and returns its result. Replaces the configuration,
#  unless asked to keep it.
def _run_conditions(xut: XeetUnittest, conditions: list, keep: bool = False) -> TestResult:
    if keep:
        xut.tests.clear()
    xut.add_test(TEST0, run_if=conditions, run=[DUMMY_OK_STEP_DESC], reset=not keep, save=True)
    return xut.run_test(TEST0)


def _assert_not_run(res: TestResult) -> None:
    assert not res.main_res.steps_results


def test_condition_holds(xut: XeetUnittest):
    res = _run_conditions(xut, [_cond(TRUE_CMD)])
    assert res.status == PASSED_TEST_STTS
    assert len(res.cond_res.steps_results) == 1
    step_res = res.cond_res.steps_results[0]
    assert step_res.completed and not step_res.failed
    assert os.path.basename(step_res.output_dir) == "cnd0"
    assert os.path.isfile(os.path.join(step_res.output_dir, "stdout"))  # type: ignore


def test_condition_doesnt_hold(xut: XeetUnittest):
    res = _run_conditions(xut, [_cond(FALSE_CMD, "not on this lane")])
    assert res.status == _SKIPPED
    assert res.status_reason == "not on this lane"
    assert res.error_summary() == "not on this lane"
    _assert_not_run(res)
    assert len(res.cond_res.steps_results) == 1

    #  Without a reason, the condition is named
    res = _run_conditions(xut, [_cond(FALSE_CMD)])
    assert res.status == _SKIPPED
    assert "condition #0" in res.status_reason
    assert FALSE_CMD in res.status_reason


def test_skipped_by_condition_isnt_a_failure(xut: XeetUnittest):
    xut.add_test(TEST0, run_if=[_cond(FALSE_CMD)], run=[DUMMY_OK_STEP_DESC])
    xut.add_test(TEST1, run=[DUMMY_OK_STEP_DESC], save=True)
    run_res = _run(xut)
    assert _res(run_res).status == _SKIPPED
    assert _res(run_res, TEST1).status == PASSED_TEST_STTS
    assert not run_res.failed_tests
    assert not run_res.not_run_tests


@pytest.mark.parametrize("rc", [2, 3, 127, 255])
def test_condition_other_return_code(xut: XeetUnittest, rc: int):
    res = _run_conditions(xut, [_cond(gen_rc_cmd(rc), "never shown")])
    assert res.status == _TEST_ERR
    assert f"condition #0 ('{gen_rc_cmd(rc)}') returned {rc}" in res.status_reason
    assert "never shown" not in res.status_reason
    #  The output helps understanding why
    assert "empty output" in res.status_reason
    _assert_not_run(res)


def test_condition_failing_to_run(xut: XeetUnittest):
    res = _run_conditions(xut, [_cond("no_such_command_xeet_ut")])
    assert res.status == _TEST_ERR
    assert "condition #0" in res.status_reason
    assert "didn't complete" in res.status_reason
    _assert_not_run(res)

    res = _run_conditions(xut, [_cond(gen_sleep_cmd(30), timeout=0.2)])
    assert res.status == _TEST_ERR
    assert "Timeout" in res.status_reason
    _assert_not_run(res)

    run_res = _run(xut)
    assert run_res.not_run_tests
    assert not run_res.failed_tests


def test_conditions_order(xut: XeetUnittest):
    res = _run_conditions(xut, [_cond(TRUE_CMD), _cond(TRUE_CMD)])
    assert res.status == PASSED_TEST_STTS
    assert len(res.cond_res.steps_results) == 2

    #  The first condition that doesn't hold decides, and the rest aren't run
    res = _run_conditions(xut, [_cond(TRUE_CMD), _cond(FALSE_CMD, "second"),
                                _cond(gen_rc_cmd(2)), _cond(FALSE_CMD, "fourth")])
    assert res.status == _SKIPPED
    assert res.status_reason == "second"
    assert len(res.cond_res.steps_results) == 2

    res = _run_conditions(xut, [_cond(TRUE_CMD), _cond(gen_rc_cmd(2)),
                                _cond(FALSE_CMD, "third")])
    assert res.status == _TEST_ERR
    assert "condition #1" in res.status_reason
    assert len(res.cond_res.steps_results) == 2


def test_conditions_variables(xut: XeetUnittest, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("XEET_UT_COND_ENV", "1")
    xut.add_var("global_var", "0")
    xut.add_var("global_one", "1")
    xut.add_test(TEST0, variables={"test_var": "0"}, run=[DUMMY_OK_STEP_DESC], run_if=[
        _cond(_rc_cmd("{global_var}")),
        _cond(_rc_cmd("{test_var}")),
        _cond(_rc_cmd("{$XEET_UT_COND_ENV}"), "{XEET_TEST_NAME}: {global_one} and env "
              "'{$XEET_UT_COND_ENV}'"),
    ], save=True)
    res = xut.run_test(TEST0)
    assert res.status == _SKIPPED
    assert res.status_reason == f"{TEST0}: 1 and env '1'"
    assert len(res.cond_res.steps_results) == 3


def test_unknown_variable_in_condition(xut: XeetUnittest):
    res = _run_conditions(xut, [_cond(_rc_cmd("{no_such_var}"))])
    assert res.status == _INIT_ERR
    assert "error setting up condition #0" in res.status_reason
    assert "no_such_var" in res.status_reason
    _assert_not_run(res)

    #  In the reason too
    res = _run_conditions(xut, [_cond(TRUE_CMD, "{no_such_var}")])
    assert res.status == _INIT_ERR

    #  A condition is set up right before it runs, so one after a condition that doesn't hold
    #  doesn't matter
    res = _run_conditions(xut, [_cond(FALSE_CMD, "first"), _cond("{no_such_var}")])
    assert res.status == _SKIPPED
    assert res.status_reason == "first"


def test_conditions_inheritance(xut: XeetUnittest):
    xut.add_test("base", abstract=True, run_if=[_cond(FALSE_CMD, "from base")],
                 run=[DUMMY_OK_STEP_DESC])
    xut.add_test(TEST0, base="base")
    xut.add_test(TEST1, base="base", run_if=[])
    xut.add_test(TEST2, base="base", run_if=[_cond(FALSE_CMD, "own")])
    xut.add_test(TEST3, base="base", run_if=[_cond(TRUE_CMD)], save=True)
    run_res = _run(xut)
    assert _res(run_res, TEST0).status == _SKIPPED
    assert _res(run_res, TEST0).status_reason == "from base"
    #  An empty list clears the inherited conditions
    assert _res(run_res, TEST1).status == PASSED_TEST_STTS
    assert not _res(run_res, TEST1).cond_res.steps_results
    #  Conditions replace the inherited ones
    assert _res(run_res, TEST2).status_reason == "own"
    assert _res(run_res, TEST3).status == PASSED_TEST_STTS
    assert len(_res(run_res, TEST3).cond_res.steps_results) == 1


def test_condition_base_step(xut: XeetUnittest):
    xut.add_setting("common_steps", {
        "unmet": gen_exec_step_desc(cmd=FALSE_CMD, timeout=5),
        "with_rc": gen_exec_step_desc(cmd=FALSE_CMD, allowed_rc=[1]),
    })
    res = _run_conditions(xut, [{"base": "settings.common_steps.unmet", "reason": "from base"}],
                          keep=True)
    assert res.status == _SKIPPED
    assert res.status_reason == "from base"

    #  What a condition can't set, it can't inherit
    res = _run_conditions(xut, [{"base": "settings.common_steps.with_rc"}], keep=True)
    assert res.status == _INIT_ERR
    assert "allowed_rc" in res.status_reason

    res = _run_conditions(xut, [{"base": "settings.common_steps.no_such_step"}], keep=True)
    assert res.status == _INIT_ERR
    assert "not found" in res.status_reason


@pytest.mark.parametrize("cond, expected", [
    pytest.param("not a condition", "Invalid condition", id="not_a_dict"),
    pytest.param({"cmd": TRUE_CMD, "allowed_rc": [0, 1]}, "allowed_rc", id="allowed_rc"),
    pytest.param({"cmd": TRUE_CMD, "not_run_rcs": [3]}, "not_run_rcs", id="not_run_rcs"),
    pytest.param({"cmd": TRUE_CMD, "expected_stdout": "x"}, "expected_stdout",
                 id="expected_stdout"),
    pytest.param({"cmd": TRUE_CMD, "expected_stderr_file": "x"}, "expected_stderr_file",
                 id="expected_stderr_file"),
    pytest.param({"type": "dummy"}, "must be an exec step", id="not_exec"),
    pytest.param({"cmd": TRUE_CMD, "reason": 5}, "must be a string", id="reason_type"),
    pytest.param({"cmd": TRUE_CMD, "no_such_field": 1}, "no_such_field", id="unknown_field"),
    pytest.param({"reason": "no command"}, "Invalid command", id="no_command"),
])
def test_invalid_condition(xut: XeetUnittest, cond: Any, expected: str):
    xut.add_test(TEST1, run=[DUMMY_OK_STEP_DESC])
    res = _run_conditions(xut, [cond])
    assert res.status == _INIT_ERR
    assert "condition" in res.status_reason
    assert expected in res.status_reason
    assert res.cond_res.steps_results == []
    _assert_not_run(res)

    #  The other tests aren't affected
    xut.add_test(TEST1, run=[DUMMY_OK_STEP_DESC], save=True)
    assert xut.run_test(TEST1).status == PASSED_TEST_STTS


def test_skip_wins(xut: XeetUnittest):
    #  The conditions of a skipped test aren't checked
    xut.add_test(TEST0, skip=True, skip_reason="skipped", run_if=[_cond(gen_rc_cmd(2))],
                 run=[DUMMY_OK_STEP_DESC], save=True)
    res = xut.run_test(TEST0)
    assert res.status == _SKIPPED
    assert res.status_reason == "skipped"
    assert not res.cond_res.steps_results


def test_unmet_conditions_dont_obtain_resources(xut: XeetUnittest):
    xut.add_resource("pool", "r0", "value")
    #  More resources than the pool has is an error, if they are requested
    resources = [{"pool": "pool", "count": 2}]
    xut.add_test(TEST0, run_if=[_cond(FALSE_CMD)], resources=resources, run=[DUMMY_OK_STEP_DESC])
    xut.add_test(TEST1, run_if=[_cond(TRUE_CMD)], resources=resources, run=[DUMMY_OK_STEP_DESC],
                 save=True)
    run_res = _run(xut)
    assert _res(run_res, TEST0).status == _SKIPPED
    assert _res(run_res, TEST1).status == _INIT_ERR


def _add_fixture_tests(xut: XeetUnittest, setup: list[dict], cond0: str = FALSE_CMD,
                       cond1: str = TRUE_CMD) -> None:
    xut.add_fixture(F0, setup=setup, teardown=[DUMMY_OK_STEP_DESC], reset=True)
    xut.add_test(TEST0, fixtures=[F0], run_if=[_cond(cond0)], run=[DUMMY_OK_STEP_DESC])
    xut.add_test(TEST1, fixtures=[F0], run_if=[_cond(cond1)], run=[DUMMY_OK_STEP_DESC],
                 save=True)


def test_unmet_conditions_dont_set_up_fixtures(xut: XeetUnittest):
    _add_fixture_tests(xut, [DUMMY_OK_STEP_DESC])
    #  Nothing needs the fixture
    run_res = _run(xut, criteria=TestsCriteria(names={TEST0}))
    assert _res(run_res).status == _SKIPPED
    fixture_res = _fixture_res(run_res)
    assert fixture_res.skipped
    assert "No runnable test" in fixture_res.skip_reason
    assert not fixture_res.setup_res.steps_results
    assert not fixture_res.teardown_res.steps_results

    #  Something does
    run_res = _run(xut)
    assert _res(run_res, TEST0).status == _SKIPPED
    assert _res(run_res, TEST1).status == PASSED_TEST_STTS
    assert not _fixture_res(run_res).skipped
    assert _fixture_res(run_res).setup_res.steps_results

    #  Conditions that can't be checked don't need it either
    _add_fixture_tests(xut, [DUMMY_OK_STEP_DESC], cond0=gen_rc_cmd(2))
    run_res = _run(xut, criteria=TestsCriteria(names={TEST0}))
    assert _res(run_res).status == _TEST_ERR
    assert _fixture_res(run_res).skipped


def test_failed_fixture_doesnt_hide_unmet_conditions(xut: XeetUnittest):
    _add_fixture_tests(xut, [DUMMY_FAILING_STEP_DESC])
    run_res = _run(xut)
    assert _res(run_res, TEST0).status == _SKIPPED
    assert _res(run_res, TEST1).status == _FIXTURE_ERR
    assert _fixture_res(run_res).setup_failed


def test_conditions_with_disabled_fixtures(xut: XeetUnittest):
    _add_fixture_tests(xut, [DUMMY_FAILING_STEP_DESC])
    run_res = _run(xut, fixtures=False)
    assert _res(run_res, TEST0).status == _SKIPPED
    assert _res(run_res, TEST1).status == PASSED_TEST_STTS


def test_conditions_per_matrix_permutation_and_iteration(xut: XeetUnittest):
    xut.add_matrix("m", ["0", "1"])
    xut.add_test(TEST0, run_if=[_cond(_rc_cmd("{m}"), "m is {m}")], run=[DUMMY_OK_STEP_DESC],
                 save=True)
    run_res = _run(xut, iterations=2)
    for iteration in range(2):
        assert _res(run_res, TEST0, iteration, 0).status == PASSED_TEST_STTS
        res = _res(run_res, TEST0, iteration, 1)
        assert res.status == _SKIPPED
        assert res.status_reason == "m is 1"
        for mtrx in range(2):
            assert len(_res(run_res, TEST0, iteration, mtrx).cond_res.steps_results) == 1


def test_conditions_of_test_matrix_permutations(xut: XeetUnittest):
    xut.add_test(TEST0, matrix={"t": ["0", "1", "2"]}, run=[DUMMY_OK_STEP_DESC],
                 run_if=[_cond(_rc_cmd("{t}"), "t is {t}")], save=True)
    run_res = _run(xut, criteria=TestsCriteria(matrix_tests=False))
    assert _res(run_res, f"{TEST0}:0").status == PASSED_TEST_STTS
    assert _res(run_res, f"{TEST0}:1").status_reason == "t is 1"
    assert _res(run_res, f"{TEST0}:2").status == _TEST_ERR


def test_condition_failure_stops_a_fail_fast_run(xut: XeetUnittest):
    xut.add_test(TEST0, run_if=[_cond(gen_rc_cmd(2))], run=[DUMMY_OK_STEP_DESC])
    xut.add_test(TEST1, run=[DUMMY_OK_STEP_DESC], save=True)
    run_res = _run(xut, fail_fast=True)
    assert _res(run_res, TEST0).status == _TEST_ERR
    assert _res(run_res, TEST1).status == _ABORTED

    #  Not a failure to skip
    xut.add_test(TEST0, run_if=[_cond(FALSE_CMD)], run=[DUMMY_OK_STEP_DESC], reset=True)
    xut.add_test(TEST1, run=[DUMMY_OK_STEP_DESC], save=True)
    run_res = _run(xut, fail_fast=True)
    assert _res(run_res, TEST0).status == _SKIPPED
    assert _res(run_res, TEST1).status == PASSED_TEST_STTS


#  Interrupts the run, as the SIGINT handler does, once a process of a step was started
class _InterruptOnProcess(EventReporter):
    def __init__(self, driver: _XeetDriver) -> None:
        super().__init__()
        self.driver = driver
        self.started = Event()
        self.thread = Thread(target=self._interrupt, daemon=True)
        self.thread.start()

    def _interrupt(self) -> None:
        assert self.started.wait(_WAIT)
        self.driver._stop_runners()

    def on_step_message(self, step: Step, *args, **_) -> None:
        if args and str(args[0]).startswith("process started"):
            self.started.set()


def test_interrupt_a_condition(xut: XeetUnittest):
    _add_fixture_tests(xut, [DUMMY_OK_STEP_DESC], cond0=gen_sleep_cmd(30), cond1=TRUE_CMD)
    reporter = _InterruptOnProcess(xut.driver())
    xut.driver().rti.add_run_reporter(reporter)
    start = monotonic()
    run_res = _run(xut)
    reporter.thread.join(_WAIT)
    assert monotonic() - start < _WAIT
    assert run_res.abort_reason == "Interrupted by user"
    for name in (TEST0, TEST1):
        assert _res(run_res, name).status == _ABORTED
    #  A run that ended while checking the conditions doesn't set up fixtures
    assert _fixture_res(run_res).skip_reason == "Run aborted"


def test_deadline_ends_a_condition(xut: XeetUnittest):
    xut.add_test(TEST0, run_if=[_cond(gen_sleep_cmd(30))], run=[DUMMY_OK_STEP_DESC])
    xut.add_test(TEST1, run=[DUMMY_OK_STEP_DESC], save=True)
    start = monotonic()
    run_res = _run(xut, deadline=0.5)
    assert monotonic() - start < _WAIT
    assert "Deadline" in run_res.abort_reason
    for name in (TEST0, TEST1):
        assert _res(run_res, name).status == _ABORTED


def test_condition_in_junit_report(xut: XeetUnittest, tmp_path):
    xut.add_test(TEST0, run_if=[_cond(FALSE_CMD, "not on this lane")], run=[DUMMY_OK_STEP_DESC])
    xut.add_test(TEST1, run_if=[_cond(gen_rc_cmd(2))], run=[DUMMY_OK_STEP_DESC])
    xut.add_test(TEST2, run_if=[_cond(TRUE_CMD)], run=[DUMMY_OK_STEP_DESC], save=True)
    path = str(tmp_path / "report.xml")
    xut.driver().rti.add_run_reporter(JunitReporter(path=path))
    _run(xut)
    suite = ET.parse(path).getroot().find("testsuite")
    assert suite is not None

    def _case(name: str) -> ET.Element:
        ret = suite.find(f"testcase[@name='{name}']")  # type: ignore
        assert ret is not None
        return ret

    skipped = _case(TEST0).find("skipped")
    assert skipped is not None
    assert skipped.get("message") == "not on this lane"
    error = _case(TEST1).find("error")
    assert error is not None
    assert "condition #0" in error.get("message", "")
    assert not [c for c in _case(TEST2) if c.tag in ("failure", "error", "skipped")]


def test_show_conditions(xut: XeetUnittest, capsys: pytest.CaptureFixture,
                         monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("xeet.pr._muted", False)
    xut.add_test(TEST0, run_if=[_cond(_rc_cmd("{v}"), "v is {v}")], run=[DUMMY_OK_STEP_DESC],
                 save=True)
    xut.add_var("v", "7")
    xut.save()
    crit = TestsCriteria(names={TEST0})
    show_test_info(xut.file_path, crit, setup=False, full_details=False)
    out = capsys.readouterr().out
    assert "Run conditions" in out
    assert "{v}" in out

    show_test_info(xut.file_path, crit, setup=True, full_details=False)
    out = capsys.readouterr().out
    assert "v is 7" in out
    assert "{v}" not in out

    xut.add_test(TEST0, run_if=[_cond(TRUE_CMD, allowed_rc=[0])], run=[DUMMY_OK_STEP_DESC],
                 reset=True, save=True)
    show_test_info(xut.file_path, crit, setup=False, full_details=False)
    assert "allowed_rc" in capsys.readouterr().out
