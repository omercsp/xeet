from ut import *
from ut.ut_dummy_defs import *
from xeet.core.api import XeetRunSettings
from xeet.core import TestsCriteria
from xeet.core.driver import _RunAbort, _TestsPool, _TestRunner
from xeet.core.events import EventReporter
from xeet.core.result import MtrxResult, RunResult, TestResult, TestPrimaryStatus, \
    TestSecondaryStatus, TestStatus
from xeet.core.step import Step
from xeet.core.test import Test
from xeet import XeetException
from threading import Event, Thread, main_thread
from time import monotonic, sleep
from typing import Callable
import signal


_WAIT_TIMEOUT = 5
_ABORTED = TestStatus(TestPrimaryStatus.NotRun, TestSecondaryStatus.Aborted)


class _AbortReporter(EventReporter):
    def __init__(self) -> None:
        super().__init__()
        self.abort_func: Callable | None = None
        self.abort_on_end = ""
        self.iterations_started = 0
        self.mtrx_started = 0
        self.mtrx_ended = 0
        self.run_ended = 0
        self.on_start: dict[str, Callable] = {}
        self.tests_started: list[str] = []

    def on_run_end(self) -> None:
        self.run_ended += 1

    def on_iteration_start(self) -> None:
        self.iterations_started += 1

    def on_matrix_start(self) -> None:
        self.mtrx_started += 1

    def on_matrix_end(self) -> None:
        self.mtrx_ended += 1

    def on_test_start(self, test: Test) -> None:
        self.tests_started.append(test.name)
        func = self.on_start.get(test.name)
        if func:
            func()

    def on_test_end(self, test_res: TestResult) -> None:
        assert self.abort_func is not None
        if test_res.test.name == self.abort_on_end:
            self.abort_func("Test abort")


def _add_tests(xut: XeetUnittest, count: int) -> list[str]:
    names = [f"test{i}" for i in range(count)]
    for name in names:
        xut.add_test(name, run=[DUMMY_OK_STEP_DESC])
    xut.save()
    return names


#  Adds a test that makes a runner raise an exception, as abstract tests can't be run
def _add_tests_with_runner_error(xut: XeetUnittest) -> None:
    _add_tests(xut, 1)
    xut.add_test("abstract_test", abstract=True, run=[DUMMY_OK_STEP_DESC], save=True)


def _runner_error_settings() -> XeetRunSettings:
    return XeetRunSettings(criteria=TestsCriteria(abstract_tests=True))


def _reporter(xut: XeetUnittest) -> _AbortReporter:
    driver = xut.driver()
    reporter = _AbortReporter()
    reporter.abort_func = driver._stop_runners
    driver.rti.add_run_reporter(reporter)
    return reporter


def _results(run_res: RunResult, iteration: int = 0, mtrx: int = 0) -> dict[str, TestResult]:
    return run_res.iter_results[iteration].mtrx_results[mtrx].results


def _ran(results: dict[str, TestResult]) -> list[str]:
    return [name for name, res in results.items() if res.status != _ABORTED]


def _aborted(results: dict[str, TestResult]) -> list[str]:
    return sorted(name for name, res in results.items() if res.status == _ABORTED)


def test_run_abort():
    abort = _RunAbort()
    assert not abort.is_set()
    assert abort.set("first")
    assert abort.is_set()
    assert not abort.set("second")
    assert abort.reason == "first"


def test_abort_stops_tests_handout(xut: XeetUnittest):
    names = _add_tests(xut, 3)
    reporter = _reporter(xut)
    reporter.abort_on_end = names[0]

    run_res = xut.driver().run(XeetRunSettings())
    assert _ran(_results(run_res)) == [names[0]]
    assert xut.driver().abort.reason

    #  An abort doesn't leak into the next run
    reporter.abort_on_end = ""
    run_res = xut.driver().run(XeetRunSettings())
    assert sorted(_results(run_res).keys()) == names
    assert not _aborted(_results(run_res))
    assert not run_res.abort_reason


def test_abort_stops_iterations(xut: XeetUnittest):
    names = _add_tests(xut, 2)
    reporter = _reporter(xut)
    reporter.abort_on_end = names[0]

    run_res = xut.driver().run(XeetRunSettings(iterations=3))
    assert _ran(_results(run_res, 0)) == [names[0]]
    assert reporter.iterations_started == 1
    for i in (1, 2):
        assert _ran(_results(run_res, i)) == []


def test_abort_stops_matrix_permutations(xut: XeetUnittest):
    names = _add_tests(xut, 2)
    xut.add_matrix("mtrx", [1, 2, 3], save=True)
    reporter = _reporter(xut)
    reporter.abort_on_end = names[0]

    run_res = xut.driver().run(XeetRunSettings())
    assert _ran(_results(run_res)) == [names[0]]
    for i in (1, 2):
        assert _ran(_results(run_res, 0, i)) == []
    assert reporter.mtrx_started == 1
    assert reporter.mtrx_ended == 1


def test_abort_with_threads(xut: XeetUnittest):
    names = _add_tests(xut, 6)
    reporter = _reporter(xut)

    #  Both runners hold a test when the abort is requested, and no runner can go on to its next
    #  test before the abort is requested.
    second_started = Event()
    aborted = Event()

    def _first_start() -> None:
        assert second_started.wait(_WAIT_TIMEOUT)
        assert reporter.abort_func is not None
        reporter.abort_func("Test abort")
        aborted.set()

    def _second_start() -> None:
        second_started.set()
        assert aborted.wait(_WAIT_TIMEOUT)

    reporter.on_start = {names[0]: _first_start, names[1]: _second_start}
    run_res = xut.driver().run(XeetRunSettings(jobs=2))
    assert sorted(_ran(_results(run_res))) == names[:2]
    assert _aborted(_results(run_res)) == names[2:]


def test_abort_after_test_handout(xut: XeetUnittest):
    names = _add_tests(xut, 2)
    driver = xut.driver()
    abort = _RunAbort()
    pool = _TestsPool(driver.fetch_tests(TestsCriteria()), 1, abort)
    started: list[str] = []
    reporter = _AbortReporter()
    reporter.on_start = {name: lambda n=name: started.append(n) for name in names}
    driver.rti.add_run_reporter(reporter)

    #  The abort is requested right after the first test was handed out to the runner
    next_test = pool.next_test

    def _next_test(info: Callable) -> Test | None:
        test = next_test(info)
        abort.set("Test abort")
        return test

    pool.next_test = _next_test  # type: ignore
    mtrx_res = MtrxResult({}, 0)
    _TestRunner(0, pool, driver.rti.notifier, mtrx_res).run()
    assert started == []
    assert mtrx_res.is_empty()


class _BusyTest:
    def __init__(self, name: str) -> None:
        self.name = name
        self.error = ""
        self.dependencies: list = []

    def obtain_resources(self) -> bool:
        return False


def test_abort_wakes_waiting_runner():
    abort = _RunAbort()
    pool = _TestsPool([_BusyTest("busy")], 1, abort)  # type: ignore
    waiting = Event()
    ret: list[Test | None] = []

    def _info(msg: str, *_, **__) -> None:
        if "waiting" in msg:
            waiting.set()

    #  A daemon thread, so a lost wake-up fails the test instead of hanging the test process
    thread = Thread(target=lambda: ret.append(pool.next_test(_info)), daemon=True)
    thread.start()
    assert waiting.wait(_WAIT_TIMEOUT)
    abort.set("Test abort")
    pool.stop()
    thread.join(_WAIT_TIMEOUT)
    assert not thread.is_alive()
    assert ret == [None]


class _EndFailReporter(EventReporter):
    def on_run_end(self) -> None:
        raise RuntimeError("Reporter failure")


def test_run_end_event(xut: XeetUnittest):
    _add_tests(xut, 2)
    reporter = _reporter(xut)
    xut.driver().run(XeetRunSettings())
    assert reporter.run_ended == 1


def test_run_end_event_on_runner_error(xut: XeetUnittest):
    _add_tests_with_runner_error(xut)
    reporter = _reporter(xut)
    with pytest.raises(XeetException, match="abstract"):
        xut.driver().run(_runner_error_settings())
    assert reporter.run_ended == 1


def test_reporter_failure_on_run_end(xut: XeetUnittest):
    _add_tests(xut, 1)
    xut.driver().rti.add_run_reporter(_EndFailReporter())
    with pytest.raises(RuntimeError, match="Reporter failure"):
        xut.driver().run(XeetRunSettings())

    #  A reporter failure doesn't hide the error that ended the run
    xut.add_test("abstract_test", abstract=True, run=[DUMMY_OK_STEP_DESC], save=True)
    reporter = _reporter(xut)
    xut.driver().rti.add_run_reporter(_EndFailReporter())
    with pytest.raises(XeetException, match="abstract"):
        xut.driver().run(_runner_error_settings())
    assert reporter.run_ended == 1


def test_sigint_handler_restored(xut: XeetUnittest):
    _add_tests_with_runner_error(xut)

    def _handler(*_, **__) -> None:
        ...

    orig_handler = signal.signal(signal.SIGINT, _handler)
    try:
        xut.driver().run(XeetRunSettings())
        assert signal.getsignal(signal.SIGINT) is _handler
        with pytest.raises(XeetException):
            xut.driver().run(_runner_error_settings())
        assert signal.getsignal(signal.SIGINT) is _handler
    finally:
        signal.signal(signal.SIGINT, orig_handler)


def test_sigterm_handler_restored(xut: XeetUnittest):
    _add_tests_with_runner_error(xut)

    def _handler(*_, **__) -> None:
        ...

    orig_handler = signal.signal(signal.SIGTERM, _handler)
    try:
        xut.driver().run(XeetRunSettings())
        assert signal.getsignal(signal.SIGTERM) is _handler
        with pytest.raises(XeetException):
            xut.driver().run(_runner_error_settings())
        assert signal.getsignal(signal.SIGTERM) is _handler
    finally:
        signal.signal(signal.SIGTERM, orig_handler)


@pytest.mark.skipif(not hasattr(signal, "pthread_kill"), reason="Needs pthread_kill")
def test_sigterm_aborts_run(xut: XeetUnittest):
    names = _add_tests(xut, 3)
    reporter = _reporter(xut)
    unhandled: list[int] = []
    main_ident = main_thread().ident
    assert main_ident is not None

    #  Takes the signal if the run doesn't handle it, instead of letting it end the test process
    def _sentinel(signum, _) -> None:
        unhandled.append(signum)

    #  Signals the main thread, which waits for the runners, like the kernel does for a signal sent
    #  to the process. The runner waits for the handler, so the abort is set when the test goes on.
    def _terminate() -> None:
        signal.pthread_kill(main_ident, signal.SIGTERM)
        deadline = monotonic() + _WAIT_TIMEOUT
        while not xut.driver().abort.is_set() and monotonic() < deadline:
            sleep(0.01)

    reporter.on_start[names[0]] = _terminate
    orig_handler = signal.signal(signal.SIGTERM, _sentinel)
    try:
        run_res = xut.driver().run(XeetRunSettings())
        assert signal.getsignal(signal.SIGTERM) is _sentinel
    finally:
        signal.signal(signal.SIGTERM, orig_handler)

    assert not unhandled
    assert run_res.abort_reason == "Terminated by SIGTERM"
    results = _results(run_res)
    assert _ran(results) == [names[0]]
    assert _aborted(results) == names[1:]


class _StepStopReporter(EventReporter):
    def __init__(self, stop_func: Callable, phase_name: str) -> None:
        super().__init__()
        self.stop_func = stop_func
        self.phase_name = phase_name

    def on_step_start(self, step: Step) -> None:
        if step.phase.name == self.phase_name:
            self.stop_func()


def _add_stoppable_test(xut: XeetUnittest, **kwargs) -> None:
    xut.add_test(TEST0, run=[DUMMY_OK_STEP_DESC, DUMMY_OK_STEP_DESC],
                 post_run=[DUMMY_OK_STEP_DESC], save=True, **kwargs)


def _check_stopped_test(res: TestResult) -> None:
    assert res.status.primary == TestPrimaryStatus.NotRun
    assert res.status.secondary == TestSecondaryStatus.Stopped
    assert not res.main_res.completed
    assert len(res.main_res.steps_results) == 1  # The test doesn't go on after a stopped step

    #  A stop doesn't apply to the post phase, as it is a cleanup
    assert len(res.post_run_res.steps_results) == 1
    assert res.post_run_res.completed
    assert not res.post_run_res.failed


def test_stop_before_steps_built(xut: XeetUnittest):
    _add_stoppable_test(xut)
    reporter = _reporter(xut)
    reporter.on_start[TEST0] = xut.driver()._stop_runners

    #  The test is stopped after it was handed out, and before its steps were built
    run_res = xut.driver().run(XeetRunSettings())
    _check_stopped_test(_results(run_res)[TEST0])


def test_stop_before_step(xut: XeetUnittest):
    _add_stoppable_test(xut)
    xut.driver().rti.add_run_reporter(_StepStopReporter(xut.driver()._stop_runners, "main"))

    run_res = xut.driver().run(XeetRunSettings())
    _check_stopped_test(_results(run_res)[TEST0])


def test_stop_before_pre_step(xut: XeetUnittest):
    _add_stoppable_test(xut, pre_run=[DUMMY_OK_STEP_DESC])
    xut.driver().rti.add_run_reporter(_StepStopReporter(xut.driver()._stop_runners, "pre"))

    res = _results(xut.driver().run(XeetRunSettings()))[TEST0]
    assert res.status.primary == TestPrimaryStatus.NotRun
    assert res.status.secondary == TestSecondaryStatus.Stopped
    assert not res.main_res.steps_results
    assert len(res.post_run_res.steps_results) == 1
    assert res.post_run_res.completed


def test_aborted_results(xut: XeetUnittest):
    names = _add_tests(xut, 3)
    reporter = _reporter(xut)
    reporter.abort_on_end = names[0]

    run_res = xut.driver().run(XeetRunSettings())
    results = _results(run_res)
    assert sorted(results.keys()) == names
    assert results[names[0]].status.primary == TestPrimaryStatus.Passed
    for name in names[1:]:
        res = results[name]
        assert res.status.primary == TestPrimaryStatus.NotRun
        assert res.status.secondary == TestSecondaryStatus.Aborted
        assert res.status_reason == "Interrupted by user"
        assert res.error_summary() == "Interrupted by user"
        assert res.test.name == name
    assert run_res.abort_reason == "Interrupted by user"
    assert run_res.not_run_tests
    assert not run_res.failed_tests
    assert run_res.iter_results[0].mtrx_results[0].status_results_summary[_ABORTED] == names[1:]

    #  No test events for tests that didn't run
    assert reporter.tests_started == [names[0]]


def test_aborted_results_in_unstarted_scopes(xut: XeetUnittest):
    names = _add_tests(xut, 2)
    xut.add_matrix("mtrx", [1, 2, 3], save=True)
    reporter = _reporter(xut)
    reporter.abort_on_end = names[0]

    run_res = xut.driver().run(XeetRunSettings(iterations=2))
    assert [len(ir.mtrx_results) for ir in run_res.iter_results] == [3, 3]
    assert [m.mpi for m in run_res.iter_results[1].mtrx_results] == [0, 1, 2]
    assert _ran(_results(run_res, 0, 0)) == [names[0]]
    assert _aborted(_results(run_res, 0, 0)) == names[1:]
    for iteration, mtrx in [(0, 1), (0, 2), (1, 0), (1, 1), (1, 2)]:
        assert _ran(_results(run_res, iteration, mtrx)) == []
        assert _aborted(_results(run_res, iteration, mtrx)) == names
    assert reporter.iterations_started == 1
    assert reporter.mtrx_started == 1


def test_aborted_results_permutations_criteria(xut: XeetUnittest):
    names = _add_tests(xut, 2)
    xut.add_matrix("mtrx", [1, 2, 3], save=True)
    reporter = _reporter(xut)
    reporter.abort_on_end = names[0]

    criteria = TestsCriteria(prmttn_idxs_exc={1})
    run_res = xut.driver().run(XeetRunSettings(criteria=criteria))
    assert [m.mpi for m in run_res.iter_results[0].mtrx_results] == [0, 2]
    assert _aborted(_results(run_res, 0, 1)) == names

    criteria = TestsCriteria(prmttn_idxs_inc={2})
    run_res = xut.driver().run(XeetRunSettings(criteria=criteria))
    assert run_res.iter_results[0].mtrx_results[0].mpi == 2
    assert [m.mpi for m in run_res.iter_results[0].mtrx_results] == [2]


def test_no_aborted_results_without_abort(xut: XeetUnittest):
    names = _add_tests(xut, 2)
    xut.add_matrix("mtrx", [1, 2], save=True)
    run_res = xut.driver().run(XeetRunSettings(iterations=2))
    assert not run_res.abort_reason
    assert not run_res.not_run_tests
    for iter_res in run_res.iter_results:
        assert len(iter_res.mtrx_results) == 2
        for mtrx_res in iter_res.mtrx_results:
            assert sorted(mtrx_res.results.keys()) == names
            assert not _aborted(mtrx_res.results)
