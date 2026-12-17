from ut import *
from ut.ut_dummy_defs import *
from ut.ut_exec_defs import gen_exec_step_desc, gen_sleep_cmd
from xeet.cli import show_test_info
from xeet.core import TestsCriteria
from xeet.core.api import XeetRunSettings
from xeet.core.events import EventReporter
from xeet.core.result import (RunResult, TestResult, TestPrimaryStatus, TestSecondaryStatus,
                              TestStatus)
from xeet.core.step import Step, StepModel
from xeet.core.stopper import StopTarget
from xeet.core.watchdog import Watchdog
from xeet.reporters import JunitReporter
from xeet.steps import _XSTEP_CLASSES
from pathlib import Path
from threading import Event, Thread
from time import monotonic, sleep
import signal
import threading
import xml.etree.ElementTree as ET


_WAIT = 10
_LIMIT = 0.3
_TIMED_OUT = TestStatus(TestPrimaryStatus.Failed, TestSecondaryStatus.Timeout)
_PRE_TIMED_OUT = TestStatus(TestPrimaryStatus.NotRun, TestSecondaryStatus.PreTestTimeout)
_STOPPED = TestStatus(TestPrimaryStatus.NotRun, TestSecondaryStatus.Stopped)
_INIT_ERR = TestStatus(TestPrimaryStatus.NotRun, TestSecondaryStatus.InitErr)
_FIXTURE_ERR = TestStatus(TestPrimaryStatus.NotRun, TestSecondaryStatus.FixtureErr)
_EXPECTED_FAIL = TestStatus(TestPrimaryStatus.Passed, TestSecondaryStatus.ExpectedFail)


class _SleeperModel(StepModel):
    #  Seconds that the step runs, unless it is stopped
    duration: float = _WAIT
    #  How the step reacts to a stop: 'soft' ends on a soft stop, 'hard' only on a hard one
    mode: str = "soft"
    grace: float = 0.2


#  A step that runs until it is stopped, or its duration is up, and completes only in the latter
class _Sleeper(Step):
    instances: list["_Sleeper"] = []

    @staticmethod
    def model_class() -> type[StepModel]:
        return _SleeperModel

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.sleeper_model: _SleeperModel = kwargs["model"]
        self.release = Event()
        self.calls: list[bool] = []
        _Sleeper.instances.append(self)

    @property
    def stop_grace(self) -> float:
        return self.sleeper_model.grace

    #  Steps are reused by every iteration and matrix permutation
    def _run(self, _) -> bool:  # type: ignore
        self.release.clear()
        if self.stop_requested:
            return False
        self.release.wait(self.sleeper_model.duration)
        return not self.stop_requested

    def _stop(self, hard_stop: bool) -> None:
        self.calls.append(hard_stop)
        if hard_stop or self.sleeper_model.mode == "soft":
            self.release.set()


@pytest.fixture
def sleeper(monkeypatch):
    _Sleeper.instances = []
    monkeypatch.setitem(_XSTEP_CLASSES, "sleeper", _Sleeper)
    yield _Sleeper
    for instance in _Sleeper.instances:
        instance.release.set()


def _sleep(duration: float = _WAIT, **kwargs) -> dict:
    return {"type": "sleeper", "duration": duration, **kwargs}


def _run(xut: XeetUnittest, **kwargs) -> RunResult:
    return xut.driver().run(XeetRunSettings(**kwargs))


def _res(run_res: RunResult, name: str = TEST0) -> TestResult:
    return run_res.iter_results[0].mtrx_results[0].results[name]


def _watchdog_threads() -> list[Thread]:
    return [t for t in threading.enumerate() if t.name == "xeet-watchdog"]


def _results_names(res: TestResult, phase: str) -> int:
    return len(getattr(res, phase).steps_results)


def test_run_phase_timeout(xut: XeetUnittest, sleeper):
    xut.add_test(TEST0, run_timeout=_LIMIT, run=[_sleep(), _sleep()],
                 post_run=[DUMMY_OK_STEP_DESC], save=True)
    start = monotonic()
    res = _res(_run(xut))
    assert monotonic() - start < _WAIT
    assert res.status == _TIMED_OUT
    assert res.status_reason == f"Run phase timed out after {_LIMIT:g}s (stopped at step #0)"
    assert res.error_summary() == res.status_reason
    assert res.main_res.timeout_period == _LIMIT
    #  The step that ran was stopped, and the other one didn't start
    assert sleeper.instances[0].calls == [False]
    assert not res.main_res.steps_results[0].completed
    assert _results_names(res, "main_res") == 1
    #  The cleanup isn't affected
    assert _results_names(res, "post_run_res") == 1
    assert res.post_run_res.completed
    assert not _watchdog_threads()


def test_run_timeout_counts_as_a_failure(xut: XeetUnittest, sleeper):
    xut.add_test(TEST0, run_timeout=_LIMIT, run=[_sleep()], save=True)
    run_res = _run(xut)
    assert run_res.failed_tests
    assert not run_res.not_run_tests


def test_pre_run_phase_timeout(xut: XeetUnittest, sleeper):
    xut.add_test(TEST0, pre_run_timeout=_LIMIT, pre_run=[_sleep()], run=[DUMMY_OK_STEP_DESC],
                 post_run=[DUMMY_OK_STEP_DESC], save=True)
    run_res = _run(xut)
    res = _res(run_res)
    assert res.status == _PRE_TIMED_OUT
    assert res.status_reason == f"Pre-run phase timed out after {_LIMIT:g}s (stopped at step #0)"
    #  A test that didn't get to run isn't a failure
    assert run_res.not_run_tests
    assert not run_res.failed_tests
    assert _results_names(res, "main_res") == 0
    assert _results_names(res, "post_run_res") == 1


def test_phase_limits_are_separate(xut: XeetUnittest, sleeper):
    #  The pre-run phase takes longer than the run phase may, which is no matter
    xut.add_test(TEST0, pre_run_timeout=5 * _LIMIT, run_timeout=_LIMIT,
                 pre_run=[_sleep(2 * _LIMIT)], run=[_sleep(_LIMIT / 3)], save=True)
    assert _res(_run(xut)).status == PASSED_TEST_STTS


def test_post_run_phase_timeout(xut: XeetUnittest, sleeper):
    xut.add_test(TEST0, post_run_timeout=_LIMIT, run=[DUMMY_OK_STEP_DESC],
                 post_run=[_sleep(), DUMMY_OK_STEP_DESC], save=True)
    res = _res(_run(xut))
    #  The cleanup that took too long is a notice, and not a failure of the test
    assert res.status == PASSED_TEST_STTS
    assert res.post_run_status == TestPrimaryStatus.NotRun
    assert "Post-run phase timed out" in res.post_run_notice()
    #  The steps after the one that was stopped don't start
    assert not res.post_run_res.steps_results[1].completed
    assert sleeper.instances[0].calls == [False]
    assert not _watchdog_threads()


def test_step_limit_in_each_phase(xut: XeetUnittest, sleeper):
    step = _sleep(timeout=_LIMIT)
    xut.add_test(TEST0, run=[step], reset=True)
    xut.add_test(TEST1, pre_run=[step], run=[DUMMY_OK_STEP_DESC])
    xut.add_test(TEST2, run=[DUMMY_OK_STEP_DESC], post_run=[step], save=True)
    run_res = _run(xut)

    res = _res(run_res, TEST0)
    assert res.status == _TIMED_OUT
    assert res.status_reason == f"Run step #0 timed out after {_LIMIT:g}s"
    assert res.main_res.steps_results[0].timeout_period == _LIMIT
    assert res.main_res.timeout_period is None

    res = _res(run_res, TEST1)
    assert res.status == _PRE_TIMED_OUT
    assert res.status_reason == f"Pre-run step #0 timed out after {_LIMIT:g}s"
    assert _results_names(res, "main_res") == 0

    res = _res(run_res, TEST2)
    assert res.status == PASSED_TEST_STTS
    assert res.post_run_status == TestPrimaryStatus.NotRun
    assert f"Post-run step #0 timed out after {_LIMIT:g}s" in res.post_run_notice()


def test_step_limit_is_shorter_than_the_phase_limit(xut: XeetUnittest, sleeper):
    xut.add_test(TEST0, run_timeout=5, run=[_sleep(timeout=_LIMIT)], save=True)
    res = _res(_run(xut))
    assert res.status == _TIMED_OUT
    assert res.status_reason == f"Run step #0 timed out after {_LIMIT:g}s"


def test_step_timeout_is_a_step_field(xut: XeetUnittest):
    #  Not only exec steps have one
    xut.add_test(TEST0, run=[gen_dummy_step_desc(dummy_val0="x", timeout=5)], save=True)
    assert xut.run_test(TEST0).status == PASSED_TEST_STTS
    assert xut.get_test(TEST0).main_phase.steps[0].model.timeout == 5


def test_within_the_limits(xut: XeetUnittest, sleeper):
    xut.add_test(TEST0, pre_run_timeout=5, run_timeout=5, post_run_timeout=5,
                 pre_run=[_sleep(0.05)], run=[_sleep(0.05, timeout=5)], post_run=[_sleep(0.05)],
                 save=True)
    res = _res(_run(xut))
    assert res.status == PASSED_TEST_STTS
    assert not res.post_run_notice()
    assert not _watchdog_threads()
    assert not any(instance.calls for instance in sleeper.instances)


def test_expected_failure_excuses_a_timeout(xut: XeetUnittest, sleeper):
    xut.add_test(TEST0, expected_failure=True, run_timeout=_LIMIT, run=[_sleep()], save=True)
    assert _res(_run(xut)).status == _EXPECTED_FAIL


def test_a_stop_isnt_a_timeout(xut: XeetUnittest, sleeper):
    xut.add_test(TEST0, run_timeout=_WAIT, run=[_sleep()], save=True)
    driver = xut.driver()

    def _interrupt() -> None:
        deadline = monotonic() + _WAIT
        while not any(i.is_running for i in sleeper.instances) and monotonic() < deadline:
            sleep(0.01)
        driver._stop_runners()

    thread = Thread(target=_interrupt, daemon=True)
    thread.start()
    res = _res(_run(xut))
    thread.join(_WAIT)
    assert res.status == _STOPPED
    assert not res.main_res.timed_out
    assert not _watchdog_threads()


def test_stop_when_a_step_ignores_the_soft_stop(xut: XeetUnittest, sleeper):
    xut.add_test(TEST0, run_timeout=_LIMIT, run=[_sleep(mode="hard", grace=0.2)], save=True)
    res = _res(_run(xut))
    assert res.status == _TIMED_OUT
    assert sleeper.instances[0].calls == [False, True]


def test_timeouts_dont_affect_other_tests(xut: XeetUnittest, sleeper):
    xut.add_test(TEST0, run_timeout=_LIMIT, run=[_sleep()])
    xut.add_test(TEST1, run_timeout=5 * _LIMIT, run=[_sleep(2 * _LIMIT)], save=True)
    run_res = _run(xut, jobs=2)
    assert _res(run_res, TEST0).status == _TIMED_OUT
    assert _res(run_res, TEST1).status == PASSED_TEST_STTS


def test_timeouts_are_for_every_iteration_and_permutation(xut: XeetUnittest, sleeper):
    xut.add_matrix("m", ["a", "b"])
    xut.add_test(TEST0, run_timeout=_LIMIT, run=[_sleep()], save=True)
    run_res = _run(xut, iterations=2)
    for iteration in range(2):
        for mtrx in range(2):
            res = run_res.iter_results[iteration].mtrx_results[mtrx].results[TEST0]
            assert res.status == _TIMED_OUT
    assert not _watchdog_threads()


def _timeout_of(xut: XeetUnittest, phase: str, name: str = TEST0) -> float | None:
    test = xut.get_test(name)
    test.setup(setup_steps=True)
    assert not test.error, test.error
    return {"pre_run": test.pre_phase, "run": test.main_phase, "post_run": test.post_phase
            }[phase].timeout


def test_limits_default_to_none_except_post_run(xut: XeetUnittest):
    xut.add_test(TEST0, run=[DUMMY_OK_STEP_DESC], save=True)
    assert _timeout_of(xut, "pre_run") is None
    assert _timeout_of(xut, "run") is None
    #  So that a cleanup that hangs can't hang the run
    assert _timeout_of(xut, "post_run") == 300


def test_limits_from_the_test_and_its_bases(xut: XeetUnittest):
    xut.add_test("base", abstract=True, run_timeout=10, pre_run_timeout=20, post_run_timeout=None,
                 run=[DUMMY_OK_STEP_DESC])
    xut.add_test(TEST0, base="base")
    xut.add_test(TEST1, base="base", run_timeout=11)
    xut.add_test(TEST2, base=TEST1, post_run_timeout=30, save=True)
    assert [_timeout_of(xut, p, TEST0) for p in ("pre_run", "run", "post_run")] == [20, 10, None]
    assert [_timeout_of(xut, p, TEST1) for p in ("pre_run", "run", "post_run")] == [20, 11, None]
    assert [_timeout_of(xut, p, TEST2) for p in ("pre_run", "run", "post_run")] == [20, 11, 30]


def test_limits_from_the_settings(xut: XeetUnittest):
    xut.add_setting("xeet", {"default_pre_run_timeout": 1, "default_run_timeout": 2,
                             "default_post_run_timeout": 3})
    xut.add_test(TEST0, run=[DUMMY_OK_STEP_DESC])
    xut.add_test(TEST1, run_timeout=9, post_run_timeout=None, run=[DUMMY_OK_STEP_DESC], save=True)
    assert [_timeout_of(xut, p, TEST0) for p in ("pre_run", "run", "post_run")] == [1, 2, 3]
    #  What a test sets is what counts, also a null
    assert [_timeout_of(xut, p, TEST1) for p in ("pre_run", "run", "post_run")] == [1, 9, None]

    #  A null default is no limit, also of the post-run phase
    xut.add_setting("xeet", {"default_post_run_timeout": None}, save=True)
    assert _timeout_of(xut, "post_run", TEST0) is None


def test_default_limit_is_kept(xut: XeetUnittest, sleeper):
    xut.add_setting("xeet", {"default_run_timeout": _LIMIT})
    xut.add_test(TEST0, run=[_sleep()], save=True)
    assert _res(_run(xut)).status == _TIMED_OUT


def test_limits_with_variables(xut: XeetUnittest):
    xut.add_var("limit", "2.5")
    xut.add_var("num", 7)
    xut.add_test(TEST0, pre_run_timeout="{limit}", run_timeout="$ref://num",
                 post_run_timeout="{num}",
                 run=[gen_dummy_step_desc(timeout="{limit}", dummy_val0="x")], save=True)
    assert [_timeout_of(xut, p) for p in ("pre_run", "run", "post_run")] == [2.5, 7, 7]
    assert xut.get_test(TEST0).main_phase.steps[0].timeout == 2.5  # type: ignore


@pytest.mark.parametrize("field", ["pre_run_timeout", "run_timeout", "post_run_timeout"])
@pytest.mark.parametrize("value, error", [
    pytest.param("{no_such_var}", "no_such_var", id="unknown_variable"),
    pytest.param("{word}", "Invalid", id="not_a_number"),
    pytest.param("{zero}", "above 0", id="zero"),
    pytest.param("{negative}", "above 0", id="negative"),
    pytest.param("{inf}", "above 0", id="infinite"),
])
def test_invalid_limit_variables(xut: XeetUnittest, field: str, value: str, error: str):
    for name, var in (("word", "soon"), ("zero", "0"), ("negative", "-1"), ("inf", "inf")):
        xut.add_var(name, var)
    xut.add_test(TEST0, run=[DUMMY_OK_STEP_DESC], save=True, **{field: value})
    res = xut.run_test(TEST0)
    assert res.status == _INIT_ERR
    assert field in res.status_reason or "no_such_var" in res.status_reason
    assert error in res.status_reason


def test_invalid_step_limit_variable(xut: XeetUnittest):
    xut.add_test(TEST0, run=[gen_dummy_step_desc(timeout="{no_such_var}")], save=True)
    res = xut.run_test(TEST0)
    assert res.status == _INIT_ERR
    assert "no_such_var" in res.status_reason


@pytest.mark.parametrize("value", ["soon", 0, -3, "", [1]])
def test_invalid_limits_are_refused(xut: XeetUnittest, value):
    xut.add_test(TEST0, run=[DUMMY_OK_STEP_DESC], run_timeout=value, reset=True)
    xut.add_test(TEST1, run=[gen_dummy_step_desc(timeout=value)], save=True)
    for name in (TEST0, TEST1):
        res = xut.run_test(name)
        assert res.status == _INIT_ERR, name
        assert "timeout" in res.status_reason, name


def test_fixture_step_limit(xut: XeetUnittest, sleeper):
    xut.add_fixture("f0", setup=[_sleep(timeout=_LIMIT)], teardown=[DUMMY_OK_STEP_DESC])
    xut.add_test(TEST0, fixtures=["f0"], run=[DUMMY_OK_STEP_DESC], save=True)
    run_res = _run(xut, iterations=2)
    for iteration in range(2):
        mtrx_res = run_res.iter_results[iteration].mtrx_results[0]
        assert mtrx_res.results[TEST0].status == _FIXTURE_ERR
        fixture_res = mtrx_res.fixture_result("f0")
        assert fixture_res is not None
        assert fixture_res.setup_failed
        #  Also in the next iteration, where the step wasn't stopped by the one before
        assert fixture_res.setup_res.steps_results[0].timed_out


def test_step_limit_stops_the_process_gracefully(xut: XeetUnittest, tmp_path: Path):
    marker, pid_file = tmp_path / "marker", tmp_path / "pid"
    cmd = (f"trap 'echo term > {marker}; exit 0' TERM; sleep 300 & echo $! > {pid_file}; wait")
    xut.add_test(TEST0, run=[gen_exec_step_desc(cmd=cmd, use_shell=True, timeout=0.5,
                                                stop_process_wait=30)], save=True)
    start = monotonic()
    res = xut.run_test(TEST0)
    assert res.status == _TIMED_OUT
    #  The command was asked to stop, before anything else
    assert marker.read_text() == "term\n"
    assert monotonic() - start < _WAIT
    assert res.main_res.steps_results[0].rc is not None


def test_exec_step_limit(xut: XeetUnittest):
    xut.add_test(TEST0, run=[gen_exec_step_desc(cmd=gen_sleep_cmd(30), timeout=_LIMIT)],
                 save=True)
    start = monotonic()
    res = xut.run_test(TEST0)
    assert monotonic() - start < _WAIT
    assert res.status == _TIMED_OUT
    assert res.status_reason == f"Run step #0 timed out after {_LIMIT:g}s"


#  Watchdog
class _FakeTarget:
    def __init__(self) -> None:
        self.name = "fake"
        self.stops = 0

    def stop(self) -> None:
        self.stops += 1

    def running_steps(self) -> list[Step]:
        return []


def test_watchdog_that_runs_out():
    target: StopTarget = _FakeTarget()
    expired: list[bool] = []
    watchdog = Watchdog(0.05, target, lambda: expired.append(True))
    watchdog.start()
    sleep(0.3)
    assert watchdog.expired
    assert watchdog.cancel()
    assert target.stops == 1  # type: ignore
    assert expired == [True]
    assert not _watchdog_threads()


def test_cancelled_watchdog_doesnt_stop_anything():
    target = _FakeTarget()
    watchdog = Watchdog(0.2, target)
    watchdog.start()
    assert not watchdog.cancel()
    sleep(0.4)
    assert not watchdog.expired
    assert target.stops == 0
    assert not _watchdog_threads()


def test_watchdog_with_a_huge_limit():
    #  A limit that a wait can't take is still a limit, and doesn't kill the thread
    watchdog = Watchdog(1e30, _FakeTarget())
    watchdog.start()
    assert not watchdog.cancel()


def test_timeout_in_the_report(xut: XeetUnittest, sleeper, tmp_path: Path):
    xut.add_test(TEST0, run_timeout=_LIMIT, run=[_sleep()])
    xut.add_test(TEST1, pre_run_timeout=_LIMIT, pre_run=[_sleep()], run=[DUMMY_OK_STEP_DESC],
                 save=True)
    path = str(tmp_path / "report.xml")
    xut.driver().rti.add_run_reporter(JunitReporter(path=path))
    _run(xut)
    suite = ET.parse(path).getroot().find("testsuite")
    assert suite is not None

    failure = suite.find(f"testcase[@name='{TEST0}']/failure")
    assert failure is not None
    assert failure.get("type") == "Timed out"
    assert "Run phase timed out" in failure.get("message", "")
    error = suite.find(f"testcase[@name='{TEST1}']/error")
    assert error is not None
    assert error.get("type") == "Pre-test timed out"


def test_show_timeouts(xut: XeetUnittest, capsys: pytest.CaptureFixture,
                       monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("xeet.pr._muted", False)
    xut.add_test("base", abstract=True, run_timeout=20, post_run_timeout=None,
                 run=[DUMMY_OK_STEP_DESC])
    xut.add_test(TEST0, base="base", pre_run_timeout="{limit}", save=True)
    xut.add_var("limit", 4)
    xut.save()
    show_test_info(xut.file_path, TestsCriteria(names={TEST0}), setup=False, full_details=False)
    out = capsys.readouterr().out
    assert "Pre-run timeout" in out and "{limit}" in out
    assert "Run timeout" in out and "20s" in out
    assert "Post-run timeout" in out and "no limit" in out

    #  Only what a test sets is shown
    xut.add_test(TEST0, run=[DUMMY_OK_STEP_DESC], reset=True, save=True)
    show_test_info(xut.file_path, TestsCriteria(names={TEST0}), setup=False, full_details=False)
    assert "timeout" not in capsys.readouterr().out.lower()
