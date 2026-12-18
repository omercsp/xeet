from ut import *
from ut.ut_dummy_defs import *
from ut import ut_exec_defs
from ut.ut_exec_defs import gen_sleep_cmd, gen_exec_step_desc
from xeet import XeetException
from xeet.cli import show_test_info
from xeet.core import TestsCriteria
from xeet.core.api import XeetRunSettings
from xeet.core.driver import _RunAbort, _TestsPool
from xeet.core.events import EventReporter
from xeet.core.result import (RunResult, TestResult, TestPrimaryStatus, TestSecondaryStatus,
                              TestStatus)
from xeet.core.test import Dependency, Requirement, Test
from xeet.reporters import JunitReporter
from pathlib import Path
from dataclasses import fields
from threading import Thread, Timer
import xml.etree.ElementTree as ET


_WAIT = 10
_SKIPPED = TestStatus(TestPrimaryStatus.Skipped)
_DEP_FAILED = TestStatus(TestPrimaryStatus.NotRun, TestSecondaryStatus.DependencyFailed)
_INIT_ERR = TestStatus(TestPrimaryStatus.NotRun, TestSecondaryStatus.InitErr)
_ABORTED = TestStatus(TestPrimaryStatus.NotRun, TestSecondaryStatus.Aborted)
_EXPECTED_FAIL = TestStatus(TestPrimaryStatus.Passed, TestSecondaryStatus.ExpectedFail)
A, B, C, D = "a", "b", "c", "d"
F0 = "f0"


def _add(xut: XeetUnittest, name: str, depends_on: list | None = None, fail: bool = False,
         **kwargs) -> None:
    desc = DUMMY_FAILING_STEP_DESC if fail else DUMMY_OK_STEP_DESC
    if depends_on is not None:
        kwargs["depends_on"] = depends_on
    xut.add_test(name, run=[desc], **kwargs)


_CRITERIA_FIELDS = {f.name for f in fields(TestsCriteria)}


#  Runs the tests that the criteria in the arguments select, and with the other arguments as the
#  settings of the run
def _run(xut: XeetUnittest, deps: bool = True, **kwargs) -> RunResult:
    criteria = TestsCriteria(matrix_tests=False,
                             **{k: v for k, v in kwargs.items() if k in _CRITERIA_FIELDS})
    settings = {k: v for k, v in kwargs.items() if k not in _CRITERIA_FIELDS}
    return xut.driver().run(XeetRunSettings(criteria=criteria, deps=deps, **settings))


def _results(run_res: RunResult, iteration: int = 0, mtrx: int = 0) -> dict[str, TestResult]:
    return run_res.iter_results[iteration].mtrx_results[mtrx].results


def _statuses(run_res: RunResult, iteration: int = 0, mtrx: int = 0) -> dict[str, TestStatus]:
    return {name: res.status for name, res in _results(run_res, iteration, mtrx).items()}


#  Records when the tests start and end, which is what an order is made of
class _Order(EventReporter):
    def __init__(self) -> None:
        super().__init__()
        self.events: list[tuple[str, str]] = []

    def on_test_start(self, test: Test) -> None:
        self.events.append(("start", test.name))

    def on_test_end(self, test_res: TestResult) -> None:
        self.events.append(("end", test_res.test.name))

    def assert_after(self, first: str, second: str) -> None:
        assert self.events.index(("end", first)) < self.events.index(("start", second)), \
            f"{second} started before {first} ended: {self.events}"


def _order(xut: XeetUnittest) -> _Order:
    ret = _Order()
    xut.driver().rti.add_run_reporter(ret)
    return ret


def _diamond(xut: XeetUnittest) -> None:
    _add(xut, D, [B, C])
    _add(xut, C, [A])
    _add(xut, B, [A])
    _add(xut, A)
    xut.save()


@pytest.mark.parametrize("jobs", [1, 3])
@pytest.mark.parametrize("randomize", [False, True])
def test_order_of_a_diamond(xut: XeetUnittest, jobs: int, randomize: bool):
    _diamond(xut)
    order = _order(xut)
    #  The tests are declared against their order, and shuffled
    for _ in range(10 if randomize else 1):
        order.events.clear()
        run_res = _run(xut, jobs=jobs, randomize=randomize)
        assert set(_statuses(run_res).values()) == {PASSED_TEST_STTS}
        for first, second in ((A, B), (A, C), (B, D), (C, D)):
            order.assert_after(first, second)


def test_dependents_wait_while_others_run(xut: XeetUnittest):
    xut.add_test(A, run=[gen_exec_step_desc(cmd=gen_sleep_cmd(0.5))])
    _add(xut, B, [A])
    _add(xut, C, save=True)
    order = _order(xut)
    _run(xut, jobs=3)
    order.assert_after(A, B)
    #  The test that depends on nothing doesn't wait for the one that takes long
    assert order.events.index(("end", C)) < order.events.index(("end", A))


def test_failed_dependency(xut: XeetUnittest):
    _add(xut, A, fail=True)
    _add(xut, B, [A])
    _add(xut, C, [B])
    _add(xut, D, save=True)
    run_res = _run(xut, jobs=2)
    assert _statuses(run_res) == {A: FAILED_TEST_STTS, B: _DEP_FAILED, C: _DEP_FAILED,
                                  D: PASSED_TEST_STTS}
    results = _results(run_res)
    assert results[B].status_reason == "dependency 'a' didn't pass (Failed)"
    assert results[B].error_summary() == results[B].status_reason
    assert results[C].status_reason == "dependency 'b' didn't pass (Dependency failed)"
    #  The test that didn't run isn't run
    assert not results[B].main_res.steps_results
    assert run_res.failed_tests and run_res.not_run_tests


def test_passed_and_completed(xut: XeetUnittest):
    _add(xut, A, fail=True)
    _add(xut, B, [A])
    _add(xut, C, [{"test": A, "require": "completed"}])
    _add(xut, D, [{"test": A, "require": "passed"}], save=True)
    order = _order(xut)
    run_res = _run(xut, jobs=3)
    assert _statuses(run_res) == {A: FAILED_TEST_STTS, B: _DEP_FAILED, C: PASSED_TEST_STTS,
                                  D: _DEP_FAILED}
    #  A requirement that doesn't need a pass is still about the order
    order.assert_after(A, C)


@pytest.mark.parametrize("kind", ["init_error", "pre_run", "fixture", "incomplete"])
def test_dependency_that_didnt_run(xut: XeetUnittest, kind: str):
    if kind == "init_error":
        xut.add_test(A, run=[{"type": "no_such_step_type"}])
    elif kind == "pre_run":
        xut.add_test(A, pre_run=[DUMMY_FAILING_STEP_DESC], run=[DUMMY_OK_STEP_DESC])
    elif kind == "fixture":
        xut.add_fixture(F0, setup=[DUMMY_FAILING_STEP_DESC])
        _add(xut, A, fixtures=[F0])
    else:
        xut.add_test(A, run=[DUMMY_INCOMPLETED_STEP_DESC])
    _add(xut, B, [A], save=True)
    run_res = _run(xut)
    assert _results(run_res)[B].status == _DEP_FAILED
    assert "dependency 'a' didn't pass" in _results(run_res)[B].status_reason
    assert _results(run_res)[A].status.primary == TestPrimaryStatus.NotRun


def test_expected_failure_is_a_pass(xut: XeetUnittest):
    _add(xut, A, fail=True, expected_failure=True)
    _add(xut, B, [A], save=True)
    run_res = _run(xut)
    assert _statuses(run_res) == {A: _EXPECTED_FAIL, B: PASSED_TEST_STTS}


@pytest.mark.parametrize("how", ["skip", "conditions"])
def test_skipped_dependency(xut: XeetUnittest, how: str):
    if how == "skip":
        _add(xut, A, skip=True)
    else:
        _add(xut, A, run_if=[{"cmd": ut_exec_defs.FALSE_CMD, "reason": "wrong lane"}])
    _add(xut, B, [A])
    _add(xut, C, [B])
    _add(xut, D, [{"test": A, "require": "completed"}], save=True)
    run_res = _run(xut)
    assert _statuses(run_res) == {A: _SKIPPED, B: _SKIPPED, C: _SKIPPED, D: PASSED_TEST_STTS}
    results = _results(run_res)
    assert results[B].status_reason == "dependency 'a' was skipped"
    assert results[C].status_reason == "dependency 'b' was skipped"
    #  A test that is skipped is no failure, and no test that didn't run
    assert not run_res.failed_tests and not run_res.not_run_tests


def test_failed_dependency_beats_skipped_one(xut: XeetUnittest):
    _add(xut, A, skip=True)
    _add(xut, B, fail=True)
    _add(xut, C, [A, B], save=True)
    run_res = _run(xut)
    assert _statuses(run_res)[C] == _DEP_FAILED


@pytest.mark.parametrize("desc, error", [
    pytest.param({"depends_on": ["nobody"]}, "Dependency 'nobody' not found", id="unknown"),
    pytest.param({"depends_on": ["abs"]}, "Dependency 'abs' is abstract", id="abstract"),
    pytest.param({"depends_on": ["t0"]}, "Test 't0' depends on itself", id="self"),
    pytest.param({"depends_on": ["mtx"]}, "Dependency 'mtx' has no permutations", id="no_perms"),
    pytest.param({"depends_on": ["t1", "t1"]}, "must be unique", id="duplicates"),
    pytest.param({"depends_on": ["bad name"]}, "depends_on", id="bad_name"),
    pytest.param({"depends_on": [{"test": "t1", "require": "later"}]}, "require", id="bad_require"),
    pytest.param({"depends_on": [{"test": "t1", "why": "x"}]}, "why", id="unknown_field"),
])
def test_invalid_dependencies(xut: XeetUnittest, desc: dict, error: str):
    _add(xut, "abs", abstract=True)
    _add(xut, "mtx", matrix={"x": []})
    _add(xut, "t1")
    _add(xut, "t0", **desc)
    _add(xut, "after", ["t0"], save=True)
    run_res = _run(xut)
    results = _results(run_res)
    assert results["t0"].status == _INIT_ERR
    assert error in results["t0"].status_reason
    #  Only the test that has them is invalid. What depends on it just doesn't run.
    assert results["t1"].status == PASSED_TEST_STTS
    assert results["after"].status == _DEP_FAILED


def test_dependency_cycles(xut: XeetUnittest):
    _add(xut, A, [B])
    _add(xut, B, [C])
    _add(xut, C, [A])
    _add(xut, D, [A])
    _add(xut, "p", ["q"])
    _add(xut, "q", ["p"])
    _add(xut, "fine", save=True)
    results = _results(_run(xut, jobs=2))
    for name in (A, B, C):
        assert results[name].status == _INIT_ERR
        assert results[name].status_reason == "Dependency cycle: a -> b -> c -> a"
    for name in ("p", "q"):
        assert results[name].status_reason == "Dependency cycle: p -> q -> p"
    assert results[D].status == _DEP_FAILED
    assert results["fine"].status == PASSED_TEST_STTS


def test_dependency_through_inheritance(xut: XeetUnittest):
    xut.add_test("base", abstract=True, depends_on=[A], run=[DUMMY_OK_STEP_DESC])
    _add(xut, A)
    xut.add_test(B, base="base")
    xut.add_test(C, base="base", depends_on=[])
    xut.add_test(D, base="base", depends_on=[{"test": B, "require": "completed"}], save=True)
    order = _order(xut)
    run_res = _run(xut, jobs=3)
    assert set(_statuses(run_res).values()) == {PASSED_TEST_STTS}
    order.assert_after(A, B)
    #  A test replaces what it inherits, and an empty list clears it
    order.assert_after(B, D)
    assert xut.get_test(C).model.dependency_list() == []
    assert [d.test for d in xut.get_test(D).model.dependency_list()] == [B]

    #  A test that inherits a dependency on itself
    xut.add_test("base", abstract=True, depends_on=[B], run=[DUMMY_OK_STEP_DESC], reset=True)
    xut.add_test(B, base="base", save=True)
    assert "depends on itself" in _results(_run(xut))[B].status_reason


def test_selection_pulls_dependencies_in(xut: XeetUnittest):
    _diamond(xut)
    _add(xut, "other", save=True)
    order = _order(xut)
    run_res = _run(xut, names=[D], jobs=2)
    assert set(_statuses(run_res)) == {A, B, C, D}
    assert set(_statuses(run_res).values()) == {PASSED_TEST_STTS}
    order.assert_after(B, D)
    #  What nothing needs isn't run, and a test that is run is run once
    assert "other" not in _statuses(run_res)
    assert order.events.count(("start", A)) == 1


def test_selection_by_group_pulls_dependencies_in(xut: XeetUnittest):
    _add(xut, A, groups=["setup"])
    _add(xut, B, [A], groups=["jobs"])
    _add(xut, C, groups=["jobs"])
    _add(xut, D, groups=["other"], save=True)
    assert set(_statuses(_run(xut, include_groups=["jobs"]))) == {A, B, C}


@pytest.mark.parametrize("excluding", [
    pytest.param({"exclude_names": {A}}, id="by_name"),
    pytest.param({"fuzzy_exclude_names": {"a"}}, id="fuzzy"),
    pytest.param({"exclude_groups": {"setup"}}, id="by_group"),
    pytest.param({"require_groups": {"jobs"}}, id="required_group"),
])
def test_excluded_dependency(xut: XeetUnittest, excluding: dict):
    _add(xut, A, groups=["setup"])
    _add(xut, B, [A], groups=["jobs"])
    _add(xut, C, [{"test": A, "require": "completed"}], groups=["jobs"], save=True)
    #  The test that is excluded isn't run, and what has to pass after it, doesn't
    run_res = _run(xut, names=[B, C], **excluding)
    statuses = _statuses(run_res)
    assert A not in statuses
    assert statuses[B] == _DEP_FAILED
    assert _results(run_res)[B].status_reason == "dependency 'a' is excluded"
    #  And what only has to come after it, has nothing to wait for
    assert statuses[C] == PASSED_TEST_STTS


def test_run_without_dependencies(xut: XeetUnittest):
    _add(xut, A, fail=True)
    _add(xut, B, [A])
    _add(xut, C, [B], save=True)
    #  What isn't run is ignored
    run_res = _run(xut, deps=False, names=[C])
    assert _statuses(run_res) == {C: PASSED_TEST_STTS}
    #  What is run is not
    order = _order(xut)
    run_res = _run(xut, deps=False, names=[A, B, C], jobs=3)
    assert _statuses(run_res) == {A: FAILED_TEST_STTS, B: _DEP_FAILED, C: _DEP_FAILED}
    order.assert_after(A, B)
    order.assert_after(B, C)


def test_dependencies_bring_their_fixtures(xut: XeetUnittest):
    xut.add_fixture(F0, setup=[DUMMY_OK_STEP_DESC])
    _add(xut, A, fixtures=[F0])
    _add(xut, B, [A], save=True)
    run_res = _run(xut, names=[B])
    assert run_res.iter_results[0].mtrx_results[0].fixture_result(F0) is not None
    assert not run_res.iter_results[0].mtrx_results[0].fixture_result(F0).skipped  # type: ignore


def test_tests_that_wont_run_take_no_resources(xut: XeetUnittest):
    xut.add_resource("pool", "r0", "value")
    #  More resources than there are is an error, when they are requested
    _add(xut, A, fail=True)
    _add(xut, B, [A], resources=[{"pool": "pool", "count": 2}], save=True)
    assert _statuses(_run(xut))[B] == _DEP_FAILED


def test_dependents_wait_for_resources_too(xut: XeetUnittest):
    xut.add_resource("pool", "r0", "value")
    resources = [{"pool": "pool"}]
    _add(xut, B, [A], resources=resources)
    _add(xut, A, resources=resources)
    _add(xut, C, resources=resources, save=True)
    order = _order(xut)
    #  The test that waits is first, and the only runner can't wait for it
    for jobs in (1, 2):
        order.events.clear()
        assert set(_statuses(_run(xut, jobs=jobs)).values()) == {PASSED_TEST_STTS}
        order.assert_after(A, B)


def test_what_didnt_run_is_no_failure(xut: XeetUnittest):
    _add(xut, A, fail=True)
    _add(xut, B, [A], abort_on_failure=True)
    _add(xut, C, save=True)
    #  A test that didn't run for a dependency didn't fail, so it can't abort the others
    run_res = _run(xut)
    assert _statuses(run_res) == {A: FAILED_TEST_STTS, B: _DEP_FAILED, C: PASSED_TEST_STTS}
    assert not run_res.iter_results[0].mtrx_results[0].abort_reason


def test_failure_stops_the_run_before_its_dependents(xut: XeetUnittest):
    _add(xut, A, fail=True)
    _add(xut, B, [A])
    _add(xut, C, save=True)
    run_res = _run(xut, fail_fast=True)
    assert _statuses(run_res)[A] == FAILED_TEST_STTS
    assert _statuses(run_res)[B] == _ABORTED
    assert "'a'" in run_res.abort_reason


def test_test_level_matrix(xut: XeetUnittest):
    xut.add_test("m", matrix={"v": ["0", "1", "0"]}, run=[gen_exec_step_desc(
        cmd=ut_exec_defs.tests_utils_command("rc.py", "{v}"))])
    _add(xut, A, ["m"])
    _add(xut, B, ["m:1"])
    _add(xut, C, [{"test": "m:0", "require": "completed"}])
    xut.add_test(D, matrix={"w": ["x", "y"]}, depends_on=[B], run=[DUMMY_OK_STEP_DESC],
                 save=True)
    order = _order(xut)
    run_res = _run(xut, jobs=3)
    statuses = _statuses(run_res)
    assert statuses["m:0"] == PASSED_TEST_STTS
    assert statuses["m:1"] == FAILED_TEST_STTS
    assert statuses["m:2"] == PASSED_TEST_STTS
    #  All the permutations have to pass for a test that depends on the matrix test, and one
    #  of them, for a test that depends on that one
    assert statuses[A] == _DEP_FAILED
    assert _results(run_res)[A].status_reason == "dependency 'm:1' didn't pass (Failed)"
    assert statuses[B] == _DEP_FAILED
    assert statuses[C] == PASSED_TEST_STTS
    #  And the permutations of a matrix test depend on what it does
    assert statuses["d:0"] == statuses["d:1"] == _DEP_FAILED
    for name in ("m:0", "m:1", "m:2"):
        order.assert_after(name, A)


def test_dependencies_of_matrix_permutations(xut: XeetUnittest):
    xut.add_test("m", matrix={"v": ["0", "1"]}, run=[DUMMY_OK_STEP_DESC])
    _add(xut, A, ["m"])
    _add(xut, B, ["m:0"], save=True)
    order = _order(xut)
    run_res = _run(xut, jobs=2, names=[B])
    #  A permutation that is named is the only one that is added to the run
    assert set(_statuses(run_res)) == {"m:0", B}
    order.assert_after("m:0", B)


def test_global_matrix_and_iterations(xut: XeetUnittest):
    xut.add_matrix("m", ["0", "1"])
    xut.add_test(A, run=[gen_exec_step_desc(cmd=ut_exec_defs.tests_utils_command("rc.py", "{m}"))])
    _add(xut, B, [A], save=True)
    run_res = _run(xut, iterations=2, jobs=2)
    for iteration in range(2):
        #  The test that fails in a permutation doesn't hold back the other one
        assert _statuses(run_res, iteration, 0) == {A: PASSED_TEST_STTS, B: PASSED_TEST_STTS}
        assert _statuses(run_res, iteration, 1) == {A: FAILED_TEST_STTS, B: _DEP_FAILED}


def test_a_runner_that_fails_doesnt_hang_the_run(xut: XeetUnittest):
    _add(xut, A)
    _add(xut, B, [A])
    _add(xut, C, save=True)
    driver = xut.driver()
    order = _order(xut)

    def _fail() -> TestResult:
        raise XeetException("runner failure")

    driver.test_by_name[A].run = _fail  # type: ignore
    #  A run that hangs is aborted, which fails the test, instead of hanging it
    hang = Timer(_WAIT, lambda: driver._request_abort("hang"))
    hang.daemon = True
    hang.start()
    try:
        with pytest.raises(XeetException, match="runner failure"):
            _run(xut, jobs=2)
    finally:
        hang.cancel()
    assert driver.abort.reason != "hang", "the run was hanging"
    #  The test that has no result isn't waited for, and the tests after it are not run
    assert ("start", B) not in order.events or ("end", B) in order.events


class _FakeTest:
    def __init__(self, name: str, depends_on: list[str]) -> None:
        self.name = name
        self.error = ""
        self.dependencies = [Dependency(target, Requirement.Passed) for target in depends_on]
        self.model = type("_Model", (), {"skip": False})()

    def obtain_resources(self) -> bool:
        return True


def test_tests_that_wait_for_nothing_are_given_up_on():
    #  A dependency that no one is going to end, which no valid configuration has
    pool = _TestsPool([_FakeTest(A, [B]), _FakeTest(B, [A])], 1, _RunAbort())  # type: ignore
    ret: list[Test | None] = []
    thread = Thread(target=lambda: ret.append(pool.next_test(lambda *_, **__: None)), daemon=True)
    thread.start()
    thread.join(_WAIT)
    assert not thread.is_alive(), "the pool is waiting for nothing"
    test = ret[0]
    assert test is not None
    verdict = pool.dependency_verdict(test.name)
    assert verdict is not None
    assert verdict.status == _DEP_FAILED
    assert verdict.reason == "its dependencies can never be satisfied"
    assert pool.running == 1


def test_tests_that_wait_are_waited_for_while_others_run():
    pool = _TestsPool([_FakeTest(A, []), _FakeTest(B, [A])], 2, _RunAbort())  # type: ignore
    first = pool.next_test(lambda *_, **__: None)
    assert first is not None and first.name == A
    ret: list[Test | None] = []
    thread = Thread(target=lambda: ret.append(pool.next_test(lambda *_, **__: None)), daemon=True)
    thread.start()
    thread.join(0.3)
    #  While a test runs, what waits for it isn't given up on
    assert thread.is_alive()
    assert pool.dependency_verdict(B) is None
    pool.test_ended(A, PASSED_TEST_STTS)
    thread.join(_WAIT)
    assert not thread.is_alive()
    assert ret[0] is not None and ret[0].name == B
    assert pool.dependency_verdict(B) is None


def test_dependency_in_the_junit_report(xut: XeetUnittest, tmp_path: Path):
    _add(xut, A, fail=True)
    _add(xut, B, [A])
    _add(xut, C, skip=True)
    _add(xut, D, [C], save=True)
    path = str(tmp_path / "report.xml")
    xut.driver().rti.add_run_reporter(JunitReporter(path=path))
    _run(xut)
    suite = ET.parse(path).getroot().find("testsuite")
    assert suite is not None
    error = suite.find(f"testcase[@name='{B}']/error")
    assert error is not None
    assert error.get("type") == "Dependency failed"
    assert "dependency 'a' didn't pass" in error.get("message", "")
    skipped = suite.find(f"testcase[@name='{D}']/skipped")
    assert skipped is not None
    assert skipped.get("message") == "dependency 'c' was skipped"


def test_show_dependencies(xut: XeetUnittest, capsys: pytest.CaptureFixture,
                           monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("xeet.pr._muted", False)
    _add(xut, A)
    _add(xut, B, [A, {"test": "other", "require": "completed"}])
    _add(xut, "other", save=True)
    show_test_info(xut.file_path, TestsCriteria(names=[B]), setup=False, full_details=False)
    assert "Depends on:                      a, other (completed)" in capsys.readouterr().out
    show_test_info(xut.file_path, TestsCriteria(names=[A]), setup=False, full_details=False)
    assert "Depends on" not in capsys.readouterr().out
