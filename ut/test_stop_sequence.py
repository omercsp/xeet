from ut import *
from ut.ut_dummy_defs import *
from ut import ut_exec_defs
from ut.ut_exec_defs import gen_exec_step_desc
from xeet.common import in_windows
from xeet.core.api import XeetRunSettings
from xeet.core.driver import _XeetDriver
from xeet.core.events import EventReporter
from xeet.core.result import TestStatus, TestPrimaryStatus, TestSecondaryStatus, RunResult
from xeet.core.step import Step, StepModel
from xeet.steps import _XSTEP_CLASSES
from threading import Condition, Event, Thread
from time import monotonic, sleep
import logging
import threading
import os


#  Safety timeout for everything that waits, so that a bug fails a test instead of hanging it
_WAIT = 10
_STOPPED = TestStatus(TestPrimaryStatus.NotRun, TestSecondaryStatus.Stopped)
_ABORTED = TestStatus(TestPrimaryStatus.NotRun, TestSecondaryStatus.Aborted)
_F0 = "f0"
_interrupt_threads: list[Thread] = []


class _ProbeModel(StepModel):
    #  How the step reacts to being stopped:
    #    soft - ends on a soft stop
    #    hard - ignores a soft stop, ends on a hard one
    #    soft_raises - the soft stop raises, a hard stop ends it
    #    hard_raises - ignores a soft stop, and the hard stop raises, so it never ends by itself
    #    interrupt - like 'hard', but interrupts the run from inside the step first, as a signal
    #                handler does on the thread that runs the step
    #    raise_after_end - ends on a soft stop, then fails it, as if what it ran is gone
    mode: str = "soft"
    grace: float = 3


#  A step that runs until it is stopped, and records how it was asked to
class _Probe(Step):
    instances: list["_Probe"] = []
    started = Condition()
    started_count = 0
    driver = None  # type: ignore

    @staticmethod
    def model_class() -> type[StepModel]:
        return _ProbeModel

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.probe_model: _ProbeModel = kwargs["model"]
        self.release = Event()
        self.calls: list[bool] = []
        _Probe.instances.append(self)

    @property
    def stop_grace(self) -> float:
        return self.probe_model.grace

    def _run(self, _) -> bool:  # type: ignore
        mode = self.probe_model.mode
        with _Probe.started:
            _Probe.started_count += 1
            _Probe.started.notify_all()
        if mode == "interrupt":
            _Probe.driver._stop_runners()
        return self.release.wait(_WAIT) and not self.stop_requested

    def _stop(self, hard_stop: bool) -> None:
        self.calls.append(hard_stop)
        mode = self.probe_model.mode
        if mode == "soft" and not hard_stop:
            self.release.set()
        elif mode in ("hard", "interrupt") and hard_stop:
            self.release.set()
        elif mode == "soft_raises":
            if not hard_stop:
                raise RuntimeError("plugin soft stop bug")
            self.release.set()
        elif mode == "hard_raises" and hard_stop:
            raise RuntimeError("plugin hard stop bug")
        elif mode == "raise_after_end":
            self.release.set()
            deadline = monotonic() + _WAIT
            while self.is_running and monotonic() < deadline:
                sleep(0.01)
            raise RuntimeError("plugin stop bug, after the step ended")


@pytest.fixture
def probe(monkeypatch):
    _Probe.instances = []
    _Probe.started_count = 0
    monkeypatch.setitem(_XSTEP_CLASSES, "probe", _Probe)
    yield _Probe
    for instance in _Probe.instances:
        instance.release.set()
    _interrupt_threads.clear()


def _probe_desc(mode: str = "soft", grace: float = 3) -> dict:
    return {"type": "probe", "mode": mode, "grace": grace}


#  Interrupts the run (as the SIGINT handler does) once count probes are running. Returns the thread
#  and a list that gets the time of the interrupt.
def _interrupt_when_started(xut: XeetUnittest, count: int) -> tuple[Thread, list[float]]:
    times: list[float] = []
    driver = xut.driver()

    def _go() -> None:
        with _Probe.started:
            _Probe.started.wait_for(lambda: _Probe.started_count >= count, _WAIT)
        times.append(monotonic())
        driver._stop_runners()

    thread = Thread(target=_go, daemon=True)
    thread.start()
    _interrupt_threads.append(thread)
    return thread, times


#  Collects the error messages steps report
class _ErrorCollector(EventReporter):
    def __init__(self) -> None:
        super().__init__()
        self.errors: list[tuple[str, str]] = []

    def on_step_message(self, step: Step, *args, severity: int = logging.INFO, **_) -> None:
        if severity >= logging.ERROR:
            self.errors.append((step.owner.name, " ".join(str(a) for a in args)))


def _collect_errors(xut: XeetUnittest) -> _ErrorCollector:
    collector = _ErrorCollector()
    xut.driver().rti.add_run_reporter(collector)
    return collector


def _run(xut: XeetUnittest, **kwargs) -> RunResult:
    thread_errors: list[threading.ExceptHookArgs] = []
    orig_excepthook = threading.excepthook
    threading.excepthook = thread_errors.append
    try:
        run_res = xut.driver().run(XeetRunSettings(**kwargs))
        #  The run may end while the thread that interrupts it is still asking steps to stop, as
        #  opposed to a signal handler, which the run can't end before
        for thread in _interrupt_threads:
            thread.join(_WAIT)
            assert not thread.is_alive()
    finally:
        threading.excepthook = orig_excepthook
    #  No thread, e.g. the one stopping the steps, died on an exception
    assert not thread_errors
    #  The stop sequence of the run must have ended with it
    assert not any(t.is_alive() for t in xut.driver().stoppers)
    return run_res


def _status(run_res: RunResult, name: str = TEST0) -> TestStatus:
    return run_res.test_result(name, 0, 0).status


def test_soft_stop_is_enough(xut: XeetUnittest, probe):
    xut.add_test(TEST0, run=[_probe_desc("soft")], post_run=[DUMMY_OK_STEP_DESC], save=True)
    thread, times = _interrupt_when_started(xut, 1)
    run_res = _run(xut)
    assert _status(run_res) == _STOPPED
    assert probe.instances[0].calls == [False]
    #  No waiting for the grace period when the step stops
    assert monotonic() - times[0] < 1.5


def test_hard_stop_after_grace(xut: XeetUnittest, probe):
    xut.add_test(TEST0, run=[_probe_desc("hard", grace=0.5)], save=True)
    thread, times = _interrupt_when_started(xut, 1)
    run_res = _run(xut)
    elapsed = monotonic() - times[0]
    assert _status(run_res) == _STOPPED
    assert probe.instances[0].calls == [False, True]
    assert 0.45 <= elapsed < 2


def test_stop_grace_periods_overlap(xut: XeetUnittest, probe):
    count = 3
    for i in range(count):
        xut.add_test(f"test{i}", run=[_probe_desc("hard", grace=0.5)])
    xut.save()
    thread, times = _interrupt_when_started(xut, count)
    run_res = _run(xut, jobs=count)
    elapsed = monotonic() - times[0]
    for i in range(count):
        assert _status(run_res, f"test{i}") == _STOPPED
    assert [p.calls for p in probe.instances] == [[False, True]] * count
    #  One after the other, it would take count * grace
    assert 0.45 <= elapsed < 1.2


def test_stop_requested_as_the_run_ends(xut: XeetUnittest, probe, monkeypatch):
    #  The run waits for a stop sequence that another thread, e.g. the deadline's, has just created,
    #  even if the thread didn't start yet. Slow the start of these threads down, to be sure.
    orig_start = threading.Thread.start

    def _slow_start(self) -> None:
        if self.name == "xeet-stopper":
            sleep(0.3)
        orig_start(self)

    monkeypatch.setattr(threading.Thread, "start", _slow_start)
    xut.add_test(TEST0, run=[_probe_desc("soft")], save=True)
    thread, times = _interrupt_when_started(xut, 1)
    run_res = _run(xut)
    assert _status(run_res) == _STOPPED
    assert [t.name for t in xut.driver().stoppers] == ["xeet-stopper"]


def test_idle_steps_are_not_forced(xut: XeetUnittest, probe):
    xut.add_test(TEST0, run=[_probe_desc("hard", grace=0.3), _probe_desc("soft")], save=True)
    thread, _ = _interrupt_when_started(xut, 1)
    _run(xut)
    running, idle = probe.instances
    assert running.calls == [False, True]
    #  The step that didn't start was asked to stop (so it won't start), but never forced
    assert idle.calls == [False]


def test_failed_soft_stop_is_forced_at_once(xut: XeetUnittest, probe):
    xut.add_test(TEST0, run=[_probe_desc("soft_raises", grace=30)], save=True)
    collector = _collect_errors(xut)
    thread, times = _interrupt_when_started(xut, 1)
    run_res = _run(xut)
    assert _status(run_res) == _STOPPED
    assert probe.instances[0].calls == [False, True]
    assert probe.instances[0].soft_stop_failed
    assert monotonic() - times[0] < 5
    #  The step was still running, so failing to stop it is an error
    assert [owner for owner, _ in collector.errors] == [TEST0]
    assert "plugin soft stop bug" in collector.errors[0][1]


def test_failure_to_stop_a_step_that_just_ended(xut: XeetUnittest, probe):
    xut.add_test(TEST0, run=[_probe_desc("raise_after_end", grace=30)], save=True)
    collector = _collect_errors(xut)
    thread, _ = _interrupt_when_started(xut, 1)
    run_res = _run(xut)
    assert _status(run_res) == _STOPPED
    #  The step ended, so no reason to wait for it, force it, or complain
    assert probe.instances[0].calls == [False]
    assert not probe.instances[0].soft_stop_failed
    assert not collector.errors


def test_failure_to_stop_an_idle_step_is_an_error(xut: XeetUnittest, probe):
    #  A step that didn't start, and fails to be stopped, breaks the contract of stopping
    xut.add_test(TEST0, run=[_probe_desc("hard", grace=0.3), _probe_desc("soft_raises")], save=True)
    collector = _collect_errors(xut)
    thread, _ = _interrupt_when_started(xut, 1)
    _run(xut)
    assert probe.instances[1].calls == [False]
    assert len(collector.errors) == 1
    assert "plugin soft stop bug" in collector.errors[0][1]


def test_failed_hard_stop(xut: XeetUnittest, probe):
    xut.add_test(TEST0, run=[_probe_desc("hard_raises", grace=0.2)], save=True)
    thread, _ = _interrupt_when_started(xut, 1)

    def _let_go() -> None:
        deadline = monotonic() + _WAIT
        while (not probe.instances or len(probe.instances[0].calls) < 2) and monotonic() < deadline:
            sleep(0.02)
        probe.instances[0].release.set()

    releaser = Thread(target=_let_go, daemon=True)
    releaser.start()
    run_res = _run(xut)
    releaser.join(_WAIT)
    assert probe.instances[0].calls == [False, True]
    assert _status(run_res) == _STOPPED


def test_stop_of_a_fixture_step_on_the_main_thread(xut: XeetUnittest, probe):
    #  The interrupt arrives on the thread that runs the fixture's step, which therefore can't wait
    #  for it to end
    xut.add_fixture(_F0, setup=[_probe_desc("interrupt", grace=0.4)], teardown=[DUMMY_OK_STEP_DESC])
    xut.add_test(TEST0, fixtures=[_F0], run=[DUMMY_OK_STEP_DESC], save=True)
    probe.driver = xut.driver()
    start = monotonic()
    run_res = _run(xut)
    #  Waiting for the step on its own thread, would take the whole time of waiting for it to end
    assert 0.35 <= monotonic() - start < 1.5
    assert probe.instances[0].calls == [False, True]
    assert _status(run_res).secondary == TestSecondaryStatus.Aborted
    fixture_res = run_res.iter_results[0].mtrx_results[0].fixture_result(_F0)
    assert fixture_res is not None
    #  The interrupted fixture is still torn down
    assert fixture_res.teardown_res.steps_results


@pytest.mark.skipif(in_windows(), reason="Signals behave differently on Windows")
@pytest.mark.parametrize("ignore_term", [False, True])
def test_exec_step_stop(xut: XeetUnittest, ignore_term: bool):
    pid_file = os.path.join(xeet_ut_dir_name(), f"sigterm_{ignore_term}.pid")
    if os.path.exists(pid_file):
        os.remove(pid_file)
    args = [pid_file, "30"] + (["ignore"] if ignore_term else [])
    cmd = ut_exec_defs.tests_utils_command("sigterm.py", *args)
    step = gen_exec_step_desc(cmd=cmd, stop_process_wait=0.7)
    xut.add_test(TEST0, run=[step], save=True)
    driver = xut.driver()
    times: list[float] = []

    def _go() -> None:
        deadline = monotonic() + _WAIT
        while not (os.path.exists(pid_file) and os.path.getsize(pid_file)) \
                and monotonic() < deadline:
            sleep(0.02)
        times.append(monotonic())
        driver._stop_runners()

    thread = Thread(target=_go, daemon=True)
    thread.start()
    run_res = _run(xut)
    elapsed = monotonic() - times[0]
    assert _status(run_res) == _STOPPED
    with open(pid_file) as f:
        pid = int(f.read())
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
    if ignore_term:
        #  Only the hard stop ends it, after the grace period
        assert 0.65 <= elapsed < 3
    else:
        #  The soft stop (SIGTERM) ends it without waiting for the grace period
        assert elapsed < 0.65


def _live_timers() -> list[threading.Timer]:
    return [t for t in threading.enumerate() if isinstance(t, threading.Timer)]


def test_deadline_stops_the_run(xut: XeetUnittest, probe):
    xut.add_test(TEST0, run=[_probe_desc("soft")], post_run=[DUMMY_OK_STEP_DESC])
    xut.add_test(TEST1, run=[DUMMY_OK_STEP_DESC], save=True)
    start = monotonic()
    run_res = _run(xut, deadline=0.3)
    elapsed = monotonic() - start
    #  The running test is stopped as by an interrupt, and the one that didn't start is aborted
    assert _status(run_res, TEST0) == _STOPPED
    assert _status(run_res, TEST1) == _ABORTED
    assert run_res.abort_reason == "Deadline of 0.3 seconds reached"
    assert probe.instances[0].calls == [False]
    assert 0.3 <= elapsed < 2
    assert not _live_timers()


def test_deadline_not_reached(xut: XeetUnittest, probe):
    xut.add_test(TEST0, run=[DUMMY_OK_STEP_DESC], save=True)
    run_res = _run(xut, deadline=60)
    assert _status(run_res) == PASSED_TEST_STTS
    assert not run_res.abort_reason
    #  The timer doesn't outlive the run, or it could abort a later one
    assert not _live_timers()


def test_deadline_tears_down_fixtures(xut: XeetUnittest, probe):
    xut.add_fixture(_F0, setup=[DUMMY_OK_STEP_DESC], teardown=[DUMMY_OK_STEP_DESC])
    xut.add_test(TEST0, run=[_probe_desc("soft")], fixtures=[_F0], save=True)
    run_res = _run(xut, deadline=0.3)
    assert _status(run_res) == _STOPPED
    fixture_res = run_res.iter_results[0].mtrx_results[0].fixture_result(_F0)
    assert fixture_res is not None
    assert len(fixture_res.teardown_res.steps_results) == 1
    assert fixture_res.teardown_res.completed and not fixture_res.teardown_res.failed


def test_deadline_during_fixture_setup(xut: XeetUnittest, probe):
    xut.add_fixture(_F0, setup=[_probe_desc("soft")], teardown=[DUMMY_OK_STEP_DESC])
    xut.add_test(TEST0, run=[DUMMY_OK_STEP_DESC], fixtures=[_F0], save=True)
    run_res = _run(xut, deadline=0.3)
    #  The setup is stopped, the fixture torn down, and the test never starts
    assert _status(run_res) == _ABORTED
    assert run_res.abort_reason == "Deadline of 0.3 seconds reached"
    assert probe.instances[0].calls == [False]
    fixture_res = run_res.iter_results[0].mtrx_results[0].fixture_result(_F0)
    assert fixture_res is not None
    assert fixture_res.setup_status != TestPrimaryStatus.Passed
    assert fixture_res.teardown_res.steps_results


def test_deadline_callback_ends_with_the_run(xut: XeetUnittest, probe, monkeypatch):
    xut.add_test(TEST0, run=[_probe_desc("soft")], save=True)
    started, done = Event(), Event()
    abort_request = _XeetDriver._request_abort

    #  The deadline fires while the test runs, but its callback is slow to end
    def _slow_request(self, reason: str) -> bool:
        started.set()
        sleep(0.3)
        try:
            return abort_request(self, reason)
        finally:
            done.set()

    monkeypatch.setattr(_XeetDriver, "_request_abort", _slow_request)

    #  The test ends on its own, while the callback is still running
    def _release() -> None:
        with _Probe.started:
            _Probe.started.wait_for(lambda: _Probe.started_count >= 1, _WAIT)
        started.wait(_WAIT)
        probe.instances[0].release.set()

    thread = Thread(target=_release, daemon=True)
    thread.start()
    _interrupt_threads.append(thread)
    _run(xut, deadline=0.05)
    #  A callback that outlives the run could abort the next one
    assert done.is_set()


#  Holds a test back until the probes of the matrix permutation are running, count of them in each
class _StartAfterProbes(EventReporter):
    def __init__(self, test_name: str, count: int = 1) -> None:
        super().__init__()
        self.test_name = test_name
        self.count = count
        self.permutations = 0

    def on_matrix_start(self) -> None:
        self.permutations += 1
        #  The probes of the previous permutation were released, and run again
        for instance in _Probe.instances:
            instance.release.clear()

    def on_test_start(self, test) -> None:
        if test.name != self.test_name:
            return
        with _Probe.started:
            _Probe.started.wait_for(
                lambda: _Probe.started_count >= self.count * self.permutations, _WAIT)


#  Runs func, on another thread, once the run was aborted
def _when_aborted(xut: XeetUnittest, func) -> None:
    driver = xut.driver()

    #  The run creates its abort request when it starts
    def _aborted() -> bool:
        return driver.abort is not None and driver.abort.is_set()

    def _go() -> None:
        deadline = monotonic() + _WAIT
        while not _aborted() and monotonic() < deadline:
            sleep(0.01)
        func()

    thread = Thread(target=_go, daemon=True)
    thread.start()
    _interrupt_threads.append(thread)


def _add_fail_fast_tests(xut: XeetUnittest, **failing_test_args) -> None:
    xut.add_test(TEST0, run=[_probe_desc("soft")])
    xut.add_test(TEST1, run=[DUMMY_FAILING_STEP_DESC], **failing_test_args)
    xut.add_test(TEST2, run=[DUMMY_OK_STEP_DESC], save=True)
    xut.driver().rti.add_run_reporter(_StartAfterProbes(TEST1))


def test_fail_fast_lets_running_tests_end(xut: XeetUnittest, probe):
    _add_fail_fast_tests(xut)
    _when_aborted(xut, lambda: probe.instances[0].release.set())
    run_res = _run(xut, jobs=2, fail_fast=True)
    #  The test in progress ended on its own, while no other test was started
    assert _status(run_res, TEST0) == PASSED_TEST_STTS
    assert _status(run_res, TEST1) == FAILED_TEST_STTS
    assert _status(run_res, TEST2) == _ABORTED
    assert probe.instances[0].calls == []


def test_interrupt_after_fail_fast_stops_running_tests(xut: XeetUnittest, probe):
    _add_fail_fast_tests(xut)
    driver = xut.driver()

    def _interrupt_twice() -> None:
        driver._stop_runners()
        driver._stop_runners()

    _when_aborted(xut, _interrupt_twice)
    run_res = _run(xut, jobs=2, fail_fast=True)
    #  The first interrupt stops the test that was left to end, and the next one doesn't again
    assert _status(run_res, TEST0) == _STOPPED
    assert _status(run_res, TEST2) == _ABORTED
    assert probe.instances[0].calls == [False]


def test_abort_on_failure_stops_running_tests(xut: XeetUnittest, probe):
    _add_fail_fast_tests(xut, abort_on_failure=True)
    run_res = _run(xut, jobs=2)
    assert _status(run_res, TEST0) == _STOPPED
    assert _status(run_res, TEST1) == FAILED_TEST_STTS
    assert _status(run_res, TEST2) == _ABORTED
    assert probe.instances[0].calls == [False]
    #  The matrix permutation was aborted, not the run
    assert not run_res.abort_reason
    assert run_res.iter_results[0].mtrx_results[0].abort_reason


def test_abort_on_failure_of_every_permutation_stops_running_tests(xut: XeetUnittest, probe):
    xut.add_matrix("m", ["a", "b"], reset=True)
    _add_fail_fast_tests(xut, abort_on_failure=True)
    run_res = _run(xut, jobs=2)
    #  The tests of a permutation are stopped in every one of them, also if they were stopped before
    for mtrx in (0, 1):
        results = run_res.iter_results[0].mtrx_results[mtrx].results
        assert results[TEST0].status == _STOPPED
        assert results[TEST1].status == FAILED_TEST_STTS
        assert results[TEST2].status == _ABORTED
    assert probe.instances[0].calls == [False, False]
