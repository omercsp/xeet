from ut import *
from ut.ut_dummy_defs import *
from ut.ut_exec_defs import gen_exec_step_desc, RAND_RC_CMD
from xeet.core.api import XeetRunSettings
from xeet.core.result import RunResult, TestResult, TestPrimaryStatus, TestSecondaryStatus, \
    TestStatus


_ABORTED = TestStatus(TestPrimaryStatus.NotRun, TestSecondaryStatus.Aborted)
_FAIL_FAST_REASON = "Stopped on the first failure, test '{}'"
_ABORT_ON_FAILURE_REASON = "Test '{}' failed, and is set to abort on failure"


def _run(xut: XeetUnittest, **kwargs) -> RunResult:
    return xut.driver().run(XeetRunSettings(**kwargs))


def _results(run_res: RunResult, iteration: int = 0, mtrx: int = 0) -> dict[str, TestResult]:
    return run_res.iter_results[iteration].mtrx_results[mtrx].results


def _statuses(run_res: RunResult, iteration: int = 0, mtrx: int = 0) -> dict[str, TestStatus]:
    return {name: res.status for name, res in _results(run_res, iteration, mtrx).items()}


def _add_tests(xut: XeetUnittest) -> None:
    xut.add_test(TEST0, run=[DUMMY_OK_STEP_DESC], reset=True)
    xut.add_test(TEST1, run=[DUMMY_FAILING_STEP_DESC])
    xut.add_test(TEST2, run=[DUMMY_OK_STEP_DESC], save=True)


def test_fail_fast_stops_after_the_first_failure(xut: XeetUnittest):
    _add_tests(xut)
    run_res = _run(xut, fail_fast=True)
    assert _statuses(run_res) == {TEST0: PASSED_TEST_STTS, TEST1: FAILED_TEST_STTS,
                                  TEST2: _ABORTED}
    reason = _FAIL_FAST_REASON.format(TEST1)
    assert run_res.abort_reason == reason
    assert _results(run_res)[TEST2].status_reason == reason


def test_no_fail_fast_by_default(xut: XeetUnittest):
    _add_tests(xut)
    run_res = _run(xut)
    assert _statuses(run_res) == {TEST0: PASSED_TEST_STTS, TEST1: FAILED_TEST_STTS,
                                  TEST2: PASSED_TEST_STTS}
    assert not run_res.abort_reason

    #  The setting is of a run
    assert _run(xut, fail_fast=True).abort_reason
    assert not _run(xut).abort_reason


@pytest.mark.parametrize("desc, stops", [
    pytest.param({"run": [DUMMY_FAILING_STEP_DESC]}, True, id="failed"),
    pytest.param({"pre_run": [DUMMY_FAILING_STEP_DESC], "run": [DUMMY_OK_STEP_DESC]}, True,
                 id="pre_run_error"),
    pytest.param({"run": [{"type": "no_such_step_type"}]}, True, id="init_error"),
    pytest.param({"run": [DUMMY_OK_STEP_DESC], "expected_failure": True}, True,
                 id="unexpected_pass"),
    pytest.param({}, True, id="no_steps"),
    pytest.param({"run": [DUMMY_OK_STEP_DESC]}, False, id="passed"),
    pytest.param({"run": [DUMMY_OK_STEP_DESC], "skip": True}, False, id="skipped"),
    pytest.param({"run": [DUMMY_FAILING_STEP_DESC], "expected_failure": True}, False,
                 id="expected_failure"),
])
def test_fail_fast_failures(xut: XeetUnittest, desc: dict, stops: bool):
    xut.add_test(TEST0, reset=True, **desc)
    xut.add_test(TEST1, run=[DUMMY_OK_STEP_DESC], save=True)
    run_res = _run(xut, fail_fast=True)
    assert (_statuses(run_res)[TEST1] == _ABORTED) == stops


def test_fail_fast_stops_permutations_and_iterations(xut: XeetUnittest):
    xut.add_matrix("m", ["a", "b"], reset=True)
    xut.add_test(TEST0, run=[DUMMY_FAILING_STEP_DESC])
    xut.add_test(TEST1, run=[DUMMY_OK_STEP_DESC], save=True)
    run_res = _run(xut, fail_fast=True, iterations=2)
    assert _statuses(run_res) == {TEST0: FAILED_TEST_STTS, TEST1: _ABORTED}
    for iteration, mtrx in ((0, 1), (1, 0), (1, 1)):
        assert set(_statuses(run_res, iteration, mtrx).values()) == {_ABORTED}


def test_abort_on_failure_aborts_the_matrix_permutation(xut: XeetUnittest):
    xut.add_matrix("m", ["a", "b"], reset=True)
    xut.add_test(TEST0, abort_on_failure=True, run=[DUMMY_FAILING_STEP_DESC])
    xut.add_test(TEST1, run=[DUMMY_OK_STEP_DESC])
    xut.add_test(TEST2, run=[DUMMY_OK_STEP_DESC], save=True)
    run_res = _run(xut)
    reason = _ABORT_ON_FAILURE_REASON.format(TEST0)
    #  Each permutation runs its own test, which aborts it
    for mtrx in (0, 1):
        assert _statuses(run_res, 0, mtrx) == {TEST0: FAILED_TEST_STTS, TEST1: _ABORTED,
                                               TEST2: _ABORTED}
        assert run_res.iter_results[0].mtrx_results[mtrx].abort_reason == reason
        assert _results(run_res, 0, mtrx)[TEST1].status_reason == reason
    #  The run itself isn't aborted
    assert not run_res.abort_reason


def test_abort_on_failure_aborts_only_the_failed_permutation(xut: XeetUnittest):
    xut.add_matrix("rc", [1, 0], reset=True)
    xut.add_test(TEST0, abort_on_failure=True,
                 run=[gen_exec_step_desc(cmd=f"{RAND_RC_CMD} {{rc}}")])
    xut.add_test(TEST1, run=[DUMMY_OK_STEP_DESC], save=True)
    run_res = _run(xut)
    assert _statuses(run_res, 0, 0) == {TEST0: FAILED_TEST_STTS, TEST1: _ABORTED}
    #  Nothing of the abort leaks into the next permutation, in which the test passes
    assert _statuses(run_res, 0, 1) == {TEST0: PASSED_TEST_STTS, TEST1: PASSED_TEST_STTS}
    assert not run_res.iter_results[0].mtrx_results[1].abort_reason


def test_abort_on_failure_of_each_iteration(xut: XeetUnittest):
    xut.add_test(TEST0, abort_on_failure=True, run=[DUMMY_FAILING_STEP_DESC], reset=True)
    xut.add_test(TEST1, run=[DUMMY_OK_STEP_DESC], save=True)
    run_res = _run(xut, iterations=2)
    for iteration in (0, 1):
        assert _statuses(run_res, iteration) == {TEST0: FAILED_TEST_STTS, TEST1: _ABORTED}
    assert not run_res.abort_reason


def test_abort_on_failure_is_inherited(xut: XeetUnittest):
    xut.add_test("base_test", abstract=True, abort_on_failure=True, run=[DUMMY_OK_STEP_DESC],
                 reset=True)
    xut.add_test(TEST0, base="base_test", run=[DUMMY_FAILING_STEP_DESC])
    xut.add_test(TEST1, run=[DUMMY_OK_STEP_DESC], save=True)
    assert xut.get_test(TEST0).model.aborts_on_failure()
    assert not xut.get_test(TEST1).model.aborts_on_failure()
    run_res = _run(xut)
    assert _statuses(run_res) == {TEST0: FAILED_TEST_STTS, TEST1: _ABORTED}

    #  A test can say otherwise
    xut.add_test("base_test", abstract=True, abort_on_failure=True, run=[DUMMY_OK_STEP_DESC],
                 reset=True)
    xut.add_test(TEST0, base="base_test", abort_on_failure=False, run=[DUMMY_FAILING_STEP_DESC])
    xut.add_test(TEST1, run=[DUMMY_OK_STEP_DESC], save=True)
    assert not xut.get_test(TEST0).model.aborts_on_failure()
    run_res = _run(xut)
    assert _statuses(run_res) == {TEST0: FAILED_TEST_STTS, TEST1: PASSED_TEST_STTS}


def test_abort_on_failure_only_when_the_test_fails(xut: XeetUnittest):
    xut.add_test(TEST0, abort_on_failure=True, run=[DUMMY_OK_STEP_DESC], reset=True)
    xut.add_test(TEST1, run=[DUMMY_OK_STEP_DESC], save=True)
    run_res = _run(xut)
    assert _statuses(run_res) == {TEST0: PASSED_TEST_STTS, TEST1: PASSED_TEST_STTS}


def test_fail_fast_wins_over_abort_on_failure(xut: XeetUnittest):
    xut.add_matrix("m", ["a", "b"], reset=True)
    xut.add_test(TEST0, abort_on_failure=True, run=[DUMMY_FAILING_STEP_DESC])
    xut.add_test(TEST1, run=[DUMMY_OK_STEP_DESC], save=True)
    run_res = _run(xut, fail_fast=True)
    assert run_res.abort_reason == _FAIL_FAST_REASON.format(TEST0)
    #  The matrix permutation isn't aborted on its own, the whole run is
    assert not run_res.iter_results[0].mtrx_results[0].abort_reason
    assert set(_statuses(run_res, 0, 1).values()) == {_ABORTED}


def test_stop_of_a_test_does_not_apply_to_its_next_run(xut: XeetUnittest):
    xut.add_test(TEST0, run=[DUMMY_OK_STEP_DESC], reset=True, save=True)
    test = xut.get_test(TEST0)
    test.stop()
    test.main_phase.steps[0].soft_stop_failed = True
    #  Tests and their steps are reused by every matrix permutation and iteration, so a stop in
    #  one of them mustn't stop the test when it runs again
    run_res = _run(xut)
    assert _statuses(run_res) == {TEST0: PASSED_TEST_STTS}
    assert not test.main_phase.steps[0].soft_stop_failed


def test_abort_does_not_stop_the_test_that_caused_it(xut: XeetUnittest):
    xut.add_test(TEST0, abort_on_failure=True, run=[DUMMY_FAILING_STEP_DESC], reset=True)
    xut.add_test(TEST1, run=[DUMMY_OK_STEP_DESC], save=True)
    _run(xut)
    #  It has ended, so there is nothing to stop
    assert not xut.get_test(TEST0).stop_requested
