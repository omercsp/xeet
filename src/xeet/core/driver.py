from . import RuntimeInfo, XeetSettings, TestsCriteria, XeetRunSettings
from .result import (IterationResult, TestResult, TestPrimaryStatus, TestSecondaryStatus, RunResult,
                     MtrxResult, TestStatus, FixtureResult, time_result)
from .conf import xeet_conf
from .event_logger import EventLogger
from .test import TestModel, Test, Dependency, Requirement
from .condition import Conditions, ConditionsVerdict
from .fixture import Fixture, FIXTURES_SETTINGS_KEY
from .stopper import StopSequence, StopTarget
from .matrix import Matrix
from xeet.log import logging_enabled
from xeet.common import pydantic_errmsg
from pydantic import ValidationError
from .events import EventNotifier
from xeet import XeetException
from xeet.log import log_info, log_error
from dataclasses import dataclass, replace
from threading import Thread, Event, Condition, RLock, Timer
from signal import signal, SIGINT, SIGTERM
from functools import cache, cached_property
from typing import Any, Callable
from random import shuffle
import logging
import traceback


_INIT_ERR_STTS = TestStatus(TestPrimaryStatus.NotRun, TestSecondaryStatus.InitErr)
_FIXTURE_ERR_STTS = TestStatus(TestPrimaryStatus.NotRun, TestSecondaryStatus.FixtureErr)
_ABORTED_STTS = TestStatus(TestPrimaryStatus.NotRun, TestSecondaryStatus.Aborted)
_TEST_ERR_STTS = TestStatus(TestPrimaryStatus.NotRun, TestSecondaryStatus.TestErr)
_DEPENDENCY_ERR_STTS = TestStatus(TestPrimaryStatus.NotRun, TestSecondaryStatus.DependencyFailed)
_SKIPPED_STTS = TestStatus(TestPrimaryStatus.Skipped)


#  A test that failed, or that couldn't run for a reason of its own, as opposed to one that was
#  skipped, stopped or aborted, or that didn't run because of another test, which is the cause
def _failed(test_res: TestResult) -> bool:
    status = test_res.status
    if status.primary == TestPrimaryStatus.Failed:
        return True
    return status.primary == TestPrimaryStatus.NotRun and \
        status.secondary not in (TestSecondaryStatus.Stopped, TestSecondaryStatus.Aborted,
                                 TestSecondaryStatus.DependencyFailed)


#  What the tests that a test depends on say about it, when they said that it doesn't run
@dataclass
class _DependencyVerdict:
    status: TestStatus
    reason: str


#  A run wide abort request, shared by the driver, the tests pool and the runners. The first
#  request wins, and its reason is kept. The lock is reentrant since set() can be called from a
#  signal handler, which may interrupt another set() call on the main thread.
class _RunAbort:
    def __init__(self) -> None:
        self._event = Event()
        self._lock = RLock()
        self.reason = ""

    #  Returns True only for the call that actually requested the abort
    def set(self, reason: str) -> bool:
        with self._lock:
            if self._event.is_set():
                return False
            self.reason = reason
            self._event.set()
            return True

    def is_set(self) -> bool:
        return self._event.is_set()


class _TestsPool:
    def __init__(self, tests: list[Test], threads: int, abort: _RunAbort) -> None:
        self._base_tests = tests
        self.names = {test.name for test in tests}
        #  Whether the dependencies on tests that aren't in the run are ignored. Otherwise a test
        #  that has to pass can't run without them.
        self.ignore_missing_deps = False
        self.threads = threads
        self._tests: list[Test] = []
        self.condition = Condition()
        self.abort = abort
        self.reset(randomize=False)
        self.runner_id_str = ""
        self.info: Callable = log_info
        #  Tests that can't run because a fixture they require failed, mapped to the reason
        self.blocked: dict[str, str] = {}
        #  What the conditions of the tests that have some said, for the current matrix permutation
        self.conditions: dict[str, ConditionsVerdict] = {}
        #  Called by the runners with every test that failed
        self.on_failure: Callable[[Test], None] | None = None

    #  No more tests are handed out after the run, or the matrix permutation, was aborted
    @property
    def aborted(self) -> bool:
        return self.abort.is_set() or self.prmttn_abort.is_set()

    #  Whether the conditions of the test decided that it doesn't run
    def conditions_unmet(self, name: str) -> bool:
        verdict = self.conditions.get(name)
        return verdict is not None and not verdict.met

    #  What the tests that the test depends on said, if it's that it doesn't run
    def dependency_verdict(self, name: str) -> _DependencyVerdict | None:
        return self.dep_verdicts.get(name)

    #  Whether the test is known not to run, and takes no resources
    def _wont_run(self, test: Test) -> bool:
        return bool(test.error or test.name in self.blocked or self.conditions_unmet(test.name) or
                    test.name in self.dep_verdicts)

    #  Whether the test can be handed out, as the tests it depends on ended. If they say that it
    #  doesn't run, the verdict is kept for the runner.
    def _dependencies_ended(self, test: Test) -> bool:
        if test.name in self.dep_verdicts:
            return True
        if not test.dependencies or test.model.skip or self._wont_run(test):
            return True
        if any(dep.target in self.names and dep.target not in self.finished
               for dep in test.dependencies):
            return False

        failed = excluded = skipped = ""
        for dep in test.dependencies:
            if dep.require == Requirement.Completed:
                continue
            if dep.target not in self.names:
                if not self.ignore_missing_deps and not excluded:
                    excluded = dep.target
                continue
            status = self.finished[dep.target]
            if status.primary == TestPrimaryStatus.Passed:
                continue
            if status.primary == TestPrimaryStatus.Skipped:
                skipped = skipped or dep.target
            elif not failed:
                failed = f"dependency '{dep.target}' didn't pass ({status})"
        if failed or excluded:
            reason = failed or f"dependency '{excluded}' is excluded"
            self.dep_verdicts[test.name] = _DependencyVerdict(_DEPENDENCY_ERR_STTS, reason)
        elif skipped:
            self.dep_verdicts[test.name] = _DependencyVerdict(
                _SKIPPED_STTS, f"dependency '{skipped}' was skipped")
        return True

    #  Called when nothing can start, and nothing is running to change that: whatever waits for
    #  tests that never ended, never will. Returns whether there was such a test.
    def _give_up_on_dependencies(self) -> bool:
        stuck = [test for test in self._tests if not self._dependencies_ended(test)]
        for test in stuck:
            self.info(f"giving up on '{test.name}', its dependencies can't end")
            self.dep_verdicts[test.name] = _DependencyVerdict(
                _DEPENDENCY_ERR_STTS, "its dependencies can never be satisfied")
        return bool(stuck)

    #  Wakes up runners waiting for a test. Must be called after the abort was set.
    def stop(self) -> None:
        with self.condition:
            self.condition.notify_all()

    def next_test(self, info: Callable) -> Test | None:
        self.info = info
        with self.condition:
            while True:
                if self.aborted:
                    return None
                test, busy = self._next_test()
                if busy:
                    if self.running == 0 and self._give_up_on_dependencies():
                        continue
                    self.info(f"no obtainable tests, waiting")
                    self.condition.wait()
                    self.info(f"woke up")
                    continue
                return test

    #  returns a tuple of test and a boolean indicating if there are no tests to run
    #  in case there are tests but they are busy, the return value is (None, True),
    #  meaning not current test is available but there are tests to run
    def _next_test(self) -> tuple[Test | None, bool]:
        if len(self._tests) == 0:
            return None, False
        for i, test in enumerate(self._tests):
            self.info(f"Trying to get test '{test.name}'")
            if not self._dependencies_ended(test):
                self.info(f"'{test.name}' waits for the tests it depends on")
                continue
            try:
                #  if test.error is set, it means that the test is not runnable
                #  and should be skipped. No need to check for resources.
                if not self._wont_run(test) and not test.obtain_resources():
                    self.info(f"resources not available for '{test.name}'")
                    continue
                if i > 0:
                    busy_tests = self._tests[0:i]
                    remaining = self._tests[i + 1:]
                    if len(remaining) < self.threads:
                        self._tests = remaining + busy_tests
                    else:
                        self._tests = remaining[0:self.threads] + busy_tests + \
                            remaining[self.threads:]
                else:
                    self._tests.pop(0)
                self.info(f"got '{test.name}'")
                self.running += 1
                return test, False
            except XeetException as e:
                self.info(f"Error occurred getting test '{test.name}': {e}")
                test.error = str(e)
                self._tests.pop(i)
                self.running += 1
                return test, False  # return the test with error, will become a runtime error
        return None, True

    def release_test(self, test: Test) -> None:
        with self.condition:
            test.release_resources()
            self.condition.notify_all()

    #  Called by the runner, once for every test that was handed out, however it ended. The tests
    #  that depend on it are handed out only after that.
    def test_ended(self, name: str, status: TestStatus) -> None:
        with self.condition:
            self.finished[name] = status
            self.running -= 1
            self.condition.notify_all()

    def reset(self, randomize: bool) -> None:
        self.prmttn_abort = _RunAbort()
        #  How the tests that were handed out ended, and how many of them are still running
        self.finished: dict[str, TestStatus] = {}
        self.running = 0
        self.dep_verdicts: dict[str, _DependencyVerdict] = {}
        self._tests = self._base_tests.copy()
        if randomize:
            shuffle(self._tests)


class _TestRunner(Thread):
    def __init__(self, index: int, pool: _TestsPool, notifier: EventNotifier,
                 mtrx_result: MtrxResult) -> None:
        super().__init__()
        self.pool = pool
        self.notifier = notifier
        self.mtrx_res = mtrx_result
        self.runner_id = index
        self.error: XeetException | None = None
        self.test: Test | None = None

    def info(self, *args, **kwargs) -> None:
        self.notifier.on_run_message(f"runner#{self.runner_id}:", *args, **kwargs)

    def run(self) -> None:
        while True:
            if self.pool.aborted:
                self.info(f"stopping")
                break
            test = self.pool.next_test(self.info)
            if test is None:
                self.info("No more tests, goodbye")
                break
            #  A stop of the test in an earlier matrix permutation doesn't apply to this one
            test.reset_stop()
            self.test = test
            #  An abort requested after the test was handed out may have missed it, as it
            #  wasn't yet assigned to the runner.
            if self.pool.aborted:
                self.info(f"aborted before starting test '{self.test.name}'")
                self.pool.release_test(self.test)
                self.pool.test_ended(self.test.name, _ABORTED_STTS)
                break
            self.notifier.on_test_start(test=self.test)
            try:
                test_res = self._run_test()
            except XeetException as e:
                self.info(f"Error occurred during test '{self.test.name}': {e}")
                self.error = e
                #  The tests that depend on this one must not wait for it, as it has no result
                self.pool.test_ended(self.test.name, _TEST_ERR_STTS)
                #  _TestRunner.stop_all()
                break
            except Exception as e:
                #  A bug, e.g. in a step plugin. Don't let it kill the runner and lose the test.
                reason = f"Unexpected error - {type(e).__name__}: {e}"
                self.info(f"Error occurred during test '{self.test.name}': {reason}")
                log_error(f"Test '{self.test.name}' - {reason}\n{traceback.format_exc()}", pr=None)
                test_res = TestResult(test=self.test, status=_TEST_ERR_STTS, status_reason=reason)
            finally:
                self.pool.release_test(self.test)

            self.mtrx_res.add_test_result(self.test.name, test_res)
            self.notifier.on_test_end(test_res)
            #  The runner has no test now, for a stop to target
            test, self.test = self.test, None
            try:
                if _failed(test_res) and self.pool.on_failure:
                    self.pool.on_failure(test)
            finally:
                #  Last, so that a run that a failure aborts doesn't start the tests that depend on
                #  this one
                self.pool.test_ended(test.name, test_res.status)

    def _run_test(self) -> TestResult:
        assert self.test is not None
        res = self._test_result()
        verdict = self.pool.conditions.get(self.test.name)
        if verdict:
            res.cond_res = verdict.phase_res
        return res

    def _test_result(self) -> TestResult:
        assert self.test is not None
        self.test.build_steps()
        if self.test.error:
            return TestResult(test=self.test, status=_INIT_ERR_STTS, status_reason=self.test.error)
        verdict = self.pool.conditions.get(self.test.name)
        if verdict and not verdict.met:
            return TestResult(test=self.test, status=verdict.status, status_reason=verdict.reason)
        blocked_reason = self.pool.blocked.get(self.test.name)
        if blocked_reason:
            return TestResult(test=self.test, status=_FIXTURE_ERR_STTS,
                              status_reason=blocked_reason)
        dep_verdict = self.pool.dependency_verdict(self.test.name)
        if dep_verdict:
            return TestResult(test=self.test, status=dep_verdict.status,
                              status_reason=dep_verdict.reason)

        return self.test.run()


class _XeetDriver:
    def __init__(self, settings: XeetSettings) -> None:
        self.rti = RuntimeInfo()
        if logging_enabled():
            self.rti.add_run_reporter(EventLogger())
        for reporter in settings.reporters:
            self.rti.add_run_reporter(reporter)
        self.rti.notifier.on_init()

        self.conf = xeet_conf(settings.file_path, self.rti.xvars)
        self.rti.notifier.on_conf_load()
        self.rti.set_config_data(
            xeet_file_path=self.conf.file_path,
            defs_dict=self.conf.model.model_dump(by_alias=True),
            variables=self.conf.model.variables
        )

        for name, resources in self.conf.model.resources.items():
            self.rti.add_resource_pool(name, resources)

        self.tests: list[Test] = list()
        self.test_by_name: dict[str, Test] = dict()
        self.test_by_group: dict[str, list[Test]] = dict()
        self.matrix = Matrix(self.conf.model.matrix)
        self.rti.set_matrix(self.matrix)

        self.pool: _TestsPool = None  # type: ignore
        self.abort: _RunAbort = None  # type: ignore
        self.runners: list[_TestRunner] = []
        self.stoppers: list[Thread] = []  # Threads waiting for stopped steps to end
        #  Reentrant, as a signal handler can interrupt the thread that holds it
        self._stoppers_lock = RLock()
        self.selected_tests: list[Test] = []  # The tests of the current run
        self.fail_fast = False
        self._stop_lock = RLock()
        self._running_stopped = False  # Whether the tests in progress were asked to stop

        self.fixtures: dict[str, Fixture] = {}  # Fixtures built so far, by name
        self.run_fixtures: list[Fixture] = []  # Fixtures required by the run, in setup order
        self.fixture_users: dict[str, list[str]] = {}  # Fixture name -> names of requiring tests
        self.curr_fixture: Fixture | None = None
        self.in_teardowns = False
        self.skip_teardowns = False
        self.test_conditions: dict[str, Conditions] = {}  # Conditions built so far, by test name
        self.curr_conditions: Conditions | None = None

        self.unnamed_tests = 0
        index = 0
        for d in self.conf.descs():
            model = self._test_model(d)
            test = Test(model, self.rti, index)
            self._add_test(test)
            index += 1
            if not model.matrix or test.error:
                continue
            prmttn_models = model.matrix_permutations()
            if not prmttn_models:
                self.rti.notifier.on_run_message(
                    f"Test '{model.name}' has no permutations, skipping")
                continue
            for prmttn_model in prmttn_models:
                prmttn_test = Test(prmttn_model, self.rti, index)
                test.prmmtn_tests.append(prmttn_test)
                self._add_test(prmttn_test)
                index += 1
        self._resolve_dependencies()

    #  Finds the tests that the tests depend on, so that the tests are scheduled by them. A test
    #  with an invalid dependency, or in a dependency cycle, can't run. The tests that depend on
    #  such a test aren't invalid, they just don't run, as the test they depend on didn't pass.
    def _resolve_dependencies(self) -> None:
        for test in self.tests:
            if test.error or test.model.abstract or test.model.matrix:
                continue
            for dep in test.model.dependency_list():
                try:
                    targets = self._dependency_targets(test, dep.test)
                except XeetException as e:
                    test.error = str(e)
                    test.dependencies = []
                    break
                test.dependencies.extend(Dependency(target, dep.require) for target in targets)
        self._mark_dependency_cycles()

    #  Returns the names of the tests that a dependency on the named test stands for
    def _dependency_targets(self, test: Test, name: str) -> list[str]:
        target = self.test_by_name.get(name)
        if target is None:
            raise XeetException(f"Dependency '{name}' not found")
        if target.model.abstract:
            raise XeetException(f"Dependency '{name}' is abstract")
        names = [name]
        if target.model.matrix:
            #  A test with a matrix stands for its permutations, which are the tests that run
            if target.error:
                raise XeetException(f"Dependency '{name}' is invalid - {target.error}")
            if not target.prmmtn_tests:
                raise XeetException(f"Dependency '{name}' has no permutations")
            names = [prmttn_test.name for prmttn_test in target.prmmtn_tests]
        if test.name in names:
            raise XeetException(f"Test '{test.name}' depends on itself")
        return names

    #  Gives an error to the tests that are in a dependency cycle, naming it
    def _mark_dependency_cycles(self) -> None:
        graph = {test.name: [dep.target for dep in test.dependencies]
                 for test in self.tests if test.dependencies}
        done: set[str] = set()
        for root in graph:
            if root in done:
                continue
            path = [root]
            position = {root: 0}  # Where each test of the path is in it
            stack = [iter(graph[root])]
            while stack:
                target = next(stack[-1], None)
                if target is None:
                    stack.pop()
                    name = path.pop()
                    del position[name]
                    done.add(name)
                    continue
                if target in position:
                    self._fail_dependency_cycle(path[position[target]:] + [target])
                    continue
                if target in done or target not in graph:
                    continue
                position[target] = len(path)
                path.append(target)
                stack.append(iter(graph[target]))

    def _fail_dependency_cycle(self, cycle: list[str]) -> None:
        error = f"Dependency cycle: {' -> '.join(cycle)}"
        for name in cycle[:-1]:
            test = self.test_by_name[name]
            test.error = test.error or error

    def _add_test(self, test: Test) -> None:
        self.tests.append(test)
        self.test_by_name[test.name] = test
        for group in test.model.groups:
            if group not in self.test_by_group:
                self.test_by_group[group] = list()
            self.test_by_group[group].append(test)

    @cached_property
    def all_test_names(self) -> list[str]:
        return list(self.test_by_name.keys())

    @cached_property
    def all_groups(self) -> list[str]:
        return list(self.test_by_group.keys())

    def run(self, run_settings: XeetRunSettings) -> RunResult:
        run_res = RunResult(run_settings.iterations,  matrix_count=self.matrix.prmttns_count,
                            criteria=run_settings.criteria)
        self.rti.set_run_settings(run_settings)
        tests = self.fetch_tests(run_settings.criteria)
        if run_settings.deps:
            tests = self._with_dependencies(tests, run_settings.criteria)
        self.run_fixtures = self._required_fixtures(tests)
        self.curr_fixture = None
        self.curr_conditions = None
        self.in_teardowns = False
        self.skip_teardowns = False
        self.abort = _RunAbort()
        self.pool = _TestsPool(tests, run_settings.jobs, self.abort)
        self.pool.ignore_missing_deps = not run_settings.deps
        self.pool.on_failure = self._on_test_failure
        self.selected_tests = tests
        self.fail_fast = run_settings.fail_fast
        self._running_stopped = False
        self.threads = run_settings.jobs
        self.runners: list[_TestRunner] = []
        self.stoppers = []
        run_res.set_start_time()
        self.rti.notifier.on_run_start(run_res, tests, self.matrix, self.threads,
                                       [f.name for f in self.run_fixtures])
        prev_handler = signal(SIGINT, self._stop_runners)
        prev_term_handler = signal(SIGTERM, self._term_runners)
        deadline_timer = self._start_deadline_timer(run_settings.deadline)
        completed = False
        try:
            for iter_n in range(self.rti.iterations):
                if self.abort.is_set():
                    break
                self._run_iter(run_res.iter_results[iter_n], run_settings)
            completed = True
        finally:
            if deadline_timer:
                deadline_timer.cancel()
                deadline_timer.join()
            #  The stop sequences work on this run's tests, don't let them go on into another run
            self._join_stoppers()
            signal(SIGINT, prev_handler)
            signal(SIGTERM, prev_term_handler)
            if self.abort.is_set():
                self._add_aborted_results(run_res, tests, run_settings.criteria)
            run_res.set_end_time()
            try:
                self.rti.notifier.on_run_end()
            except Exception as e:
                #  Don't let a reporter failure hide the error that ended the run
                if completed:
                    raise
                log_error(f"error ending run - {e}")
        return run_res

    #  An aborted run leaves tests that never started, in the current matrix permutation and in
    #  the ones that weren't started. Report them as not run, so the results account for every
    #  selected test.
    def _add_aborted_results(self, run_res: RunResult, tests: list[Test], criteria: TestsCriteria
                             ) -> None:
        reason = self.abort.reason
        run_res.abort_reason = reason
        prmttns = [(i, p) for i, p in enumerate(self.matrix.permutations())
                   if self._prmttn_selected(i, criteria)]
        for iter_res in run_res.iter_results:
            started = {mtrx_res.mpi: mtrx_res for mtrx_res in iter_res.mtrx_results}
            for mtrx_i, prmttn in prmttns:
                mtrx_res = started.get(mtrx_i)
                if mtrx_res is None:
                    mtrx_res = iter_res.add_mtrx_res(prmttn, mtrx_i)
                for test in tests:
                    if test.name in mtrx_res.results:
                        continue
                    mtrx_res.add_test_result(
                        test.name, TestResult(test=test, status=_ABORTED_STTS,
                                              status_reason=reason))

    @staticmethod
    def _prmttn_selected(index: int, criteria: TestsCriteria) -> bool:
        if criteria.prmttn_idxs_inc and index not in criteria.prmttn_idxs_inc:
            return False
        return not (criteria.prmttn_idxs_exc and index in criteria.prmttn_idxs_exc)

    #  Returns a tuple of (is a permutation, parent test, permutation index)
    def _prmttn_info(self, name: str) -> tuple[bool, str, int]:
        parts = name.split(":")
        if len(parts) != 2:
            return False, name, -1
        try:
            prmttn_index = int(parts[1])
        except ValueError:
            return False, name, -1
        return True, parts[0], prmttn_index

    def fetch_tests(self, criteria: TestsCriteria) -> list[Test]:
        tests: dict[str, Test] = dict()  # Use dict to avoid duplicates. Dict also preserves order.
        explictly_added_permutation_tests = set()
        if not criteria.names and not criteria.fuzzy_names and not criteria.include_groups:
            tests = {test.name: test for test in self.tests}
        else:
            for name in criteria.names:
                is_prmmt_name, prmttn_base, prmttn_index = self._prmttn_info(name)
                if is_prmmt_name:
                    if prmttn_base not in self.test_by_name:
                        continue
                    mtrix_test = self.test_by_name[prmttn_base]
                    if not mtrix_test.prmmtn_tests or prmttn_index >= len(mtrix_test.prmmtn_tests):
                        continue
                    tests[name] = mtrix_test.prmmtn_tests[prmttn_index]
                    explictly_added_permutation_tests.add(name)
                elif name in self.test_by_name:
                    tests[name] = self.test_by_name[name]
            for fuzzy in criteria.fuzzy_names:
                for test in self.tests:
                    if fuzzy in test.name:
                        tests[test.name] = test
            for group in criteria.include_groups:
                tests.update({test.name: test for test in self.test_by_group.get(group, [])})

        if criteria.implicit_prmttn_tests:
            mtrx_tests = [test for test in tests.values()
                          if test.model.matrix and not test.model.abstract]
            for mtrx_test in mtrx_tests:
                for prmttn_test in mtrx_test.prmmtn_tests:
                    tests[prmttn_test.name] = tests.get(prmttn_test.name, prmttn_test)

        #  Handle exclusions
        for name in criteria.exclude_names:
            tests.pop(name, None)

        for fuzzy in criteria.fuzzy_exclude_names:
            for test_name in list(tests.keys()):
                if fuzzy in test_name:
                    tests.pop(test_name, None)

        for group in criteria.exclude_groups:
            for test in self.test_by_group.get(group, []):
                tests.pop(test.name, None)

        remove = set()
        for group in criteria.require_groups:
            for name, test in tests.items():
                if group not in test.model.groups:
                    remove.add(name)
        if not criteria.abstract_tests:
            for name, test in tests.items():
                if test.model.abstract:
                    remove.add(name)

        if not criteria.matrix_tests:
            for name, test in tests.items():
                #  A broken test has no permutations, so it stays, to report its error
                if test.model.matrix and not test.error:
                    remove.add(name)

        if not criteria.implicit_prmttn_tests:
            for name, test in tests.items():
                if test.is_permutation and name not in explictly_added_permutation_tests:
                    remove.add(name)

        for name in remove:
            tests.pop(name, None)
        ret = [test for test in tests.values()]
        ret.sort(key=lambda t: t.index)
        return ret

    #  Returns the tests, and the tests that they depend on, and so on, as long as the criteria
    #  don't exclude them. An excluded test that others depend on isn't run, and they know it.
    def _with_dependencies(self, tests: list[Test], criteria: TestsCriteria) -> list[Test]:
        everything = replace(criteria, names=[], fuzzy_names=[], include_groups=[])
        allowed = {test.name for test in self.fetch_tests(everything)}
        selected = {test.name: test for test in tests}
        todo = list(tests)
        while todo:
            for dep in todo.pop().dependencies:
                if dep.target in selected or dep.target not in allowed:
                    continue
                selected[dep.target] = self.test_by_name[dep.target]
                todo.append(selected[dep.target])
        if len(selected) == len(tests):
            return tests
        return sorted(selected.values(), key=lambda test: test.index)

    #  The groups of a test whose description is invalid, as far as they can be made out. They
    #  are how the test is selected, so it has to stay in them to be reported.
    @staticmethod
    def _group_names(groups: Any) -> list[str]:
        if isinstance(groups, str):
            groups = [groups]
        if not isinstance(groups, list):
            return []
        return [g.strip() for g in groups if isinstance(g, str) and g.strip()]

    #  The model of a test that can't be loaded from its description. The name it is reported by
    #  isn't necessarily a valid one, so it is set after the model is validated.
    def _invalid_test_model(self, name: str, error: str, groups: Any) -> TestModel:
        ret = TestModel(name="invalid", error=error)
        ret.name = name
        ret.groups = self._group_names(groups)
        return ret

    def _test_model(self, desc: dict, inherited: set[str] | None = None) -> TestModel:
        name = desc.get("name")
        if not isinstance(name, str) or not name:
            #  Each one needs a name of its own, as results are kept by name
            self.unnamed_tests += 1
            error = "Test has no name" if name in (None, "") else \
                f"Test name must be a string, not {name!r}"
            return self._invalid_test_model(f"<unnamed #{self.unnamed_tests}>", error,
                                            desc.get("groups"))

        if inherited is None:
            inherited = set()

        if name in self.test_by_name:
            return self.test_by_name[name].model

        try:
            ret = TestModel(**desc)
        except ValidationError as e:
            return self._invalid_test_model(name, pydantic_errmsg(e), desc.get("groups"))

        base_name = ret.base
        if not base_name:
            return ret
        #  A test with a bad base is kept as it is described, with its groups and matrix, so that
        #  the runs that select it report it
        if base_name in inherited:
            ret.error = f"Inheritance loop detected for '{base_name}'"
            return ret
        inherited.add(name)
        base_desc = self.conf.test_desc(base_name)
        if not base_desc:
            ret.error = f"No such base test '{base_name}'"
            return ret
        base_model = self._test_model(base_desc, inherited)
        if base_model.error:
            ret.error = f"Base test '{base_name}' error: {base_model.error}"
            return ret
        ret.set_parent(base_model)
        return ret

    @time_result
    def _run_iter(self, iter_res: IterationResult, run_settings: XeetRunSettings
                  ) -> IterationResult:
        self.rti.set_iteration(iter_res.iter_n)
        self.rti.notifier.on_iteration_start(iter_res)
        for mtrx_i, mtrx_prmmtn in enumerate(self.matrix.permutations()):
            if self.abort.is_set():
                break
            if not self._prmttn_selected(mtrx_i, run_settings.criteria):
                continue
            self.pool.reset(run_settings.randomize)
            self.rti.set_matrix_prmttn(mtrx_i, mtrx_prmmtn)
            mtrx_res = iter_res.add_mtrx_res(mtrx_prmmtn, mtrx_i)
            self.rti.notifier.on_matrix_start(mtrx_prmmtn, mtrx_res)

            mtrx_res.set_start_time()
            activated: list[tuple[Fixture, FixtureResult]] = []
            self._running_stopped = False
            try:
                self.runners = []
                self._check_conditions()
                self._setup_fixtures(mtrx_res, activated)
                self.runners = [_TestRunner(i, self.pool, self.rti.notifier, mtrx_res) for i in
                                range(self.threads)]
                for runner in self.runners:
                    runner.start()
                for runner in self.runners:
                    runner.join()
                if self.pool.prmttn_abort.is_set():
                    self._add_prmttn_aborted_results(mtrx_res)
            finally:
                self._teardown_fixtures(activated)
            mtrx_res.set_end_time()
            first_error = next((runner.error for runner in self.runners if runner.error), None)
            if first_error:
                self.rti.notifier.on_run_message(
                    f"Error occurred during iteration {iter_res.iter_n}: {first_error}")
                raise first_error
            self.rti.notifier.on_matrix_end()
        self.rti.notifier.on_iteration_end()
        return iter_res

    #  The first interrupt stops the tests and the fixture setup in progress, then the activated
    #  fixtures are torn down. Another interrupt during the teardowns skips the remaining ones.
    #  The SIGINT handler
    def _stop_runners(self, *_, **__) -> None:
        self._interrupt("Interrupted by user")

    #  The SIGTERM handler, e.g. of a CI system ending a run that took too long
    def _term_runners(self, *_, **__) -> None:
        self._interrupt("Terminated by SIGTERM")

    #  The first interrupt aborts the run, and stops the tests in progress. The next one skips the
    #  teardowns. If the run was aborted without stopping them, e.g. on the first failure, the
    #  first interrupt stops them.
    def _interrupt(self, reason: str) -> None:
        if self._request_abort(reason):
            return
        if not self._stop_running():
            self._skip_teardowns()

    #  Requests the run to abort. Returns False if it was already aborted.
    def _request_abort(self, reason: str, stop_running: bool = True) -> bool:
        if not self.abort.set(reason):
            return False
        self.pool.stop()
        if stop_running:
            self._stop_running()
        return True

    #  Requests the current matrix permutation to abort, stopping its tests in progress. Returns
    #  False if it was already aborted.
    def _request_prmttn_abort(self, reason: str) -> bool:
        if not self.pool.prmttn_abort.set(reason):
            return False
        self.pool.stop()
        self._stop_running()
        return True

    #  Asks the tests, the conditions and the fixture setup in progress to stop, once for a matrix
    #  permutation. Returns False if they were already asked to.
    def _stop_running(self) -> bool:
        with self._stop_lock:
            if self._running_stopped:
                return False
            self._running_stopped = True
        targets: list[StopTarget] = []
        for runner in self.runners:
            test = runner.test  # Cleared by the runner when the test ends
            if test:
                targets.append(test)
        if self.curr_fixture and not self.in_teardowns:
            targets.append(self.curr_fixture)
        conditions = self.curr_conditions
        if conditions:
            targets.append(conditions)
        self._stop_targets(targets)
        return True

    #  Called, on a runner's thread, for every test that failed. Tests in progress on the other
    #  threads are left to end when the run stops on the first failure, as they were started.
    def _on_test_failure(self, test: Test) -> None:
        if self.fail_fast:
            self._request_abort(f"Stopped on the first failure, test '{test.name}'",
                                stop_running=False)
            return
        if test.model.aborts_on_failure():
            self._request_prmttn_abort(f"Test '{test.name}' failed, and is set to abort on failure")

    #  The tests of an aborted matrix permutation that never started are reported as not run
    def _add_prmttn_aborted_results(self, mtrx_res: MtrxResult) -> None:
        reason = self.pool.prmttn_abort.reason
        mtrx_res.abort_reason = reason
        for test in self.selected_tests:
            if test.name not in mtrx_res.results:
                mtrx_res.add_test_result(
                    test.name, TestResult(test=test, status=_ABORTED_STTS, status_reason=reason))

    def _start_deadline_timer(self, deadline: float | None) -> Timer | None:
        if deadline is None:
            return None
        reason = f"Deadline of {deadline:g} seconds reached"
        timer = Timer(deadline, self._request_abort, args=[reason])
        timer.daemon = True
        timer.start()
        return timer

    def _skip_teardowns(self) -> None:
        if not self.in_teardowns or self.skip_teardowns:
            return
        self.skip_teardowns = True
        if self.curr_fixture:
            self._stop_targets([self.curr_fixture])

    #  Asks the targets to stop right away, and leaves waiting for them, and forcing the ones that
    #  don't stop, to another thread. The caller can be a signal handler on the very thread that
    #  runs a step (a fixture's), which can't end while the handler waits for it.
    def _stop_targets(self, targets: list[StopTarget]) -> None:
        if not targets:
            return
        self.rti.notifier.on_run_message(f"Stopping: {', '.join(t.name for t in targets)}")
        sequence = StopSequence(targets)
        if not sequence.pending:
            return
        stopper = Thread(target=sequence.finish, name="xeet-stopper", daemon=True)
        #  A stop can be requested from any thread, while the run ends. Start the thread before
        #  listing it, so that no one waits for a thread that didn't start, and do both under
        #  the lock, so that no one misses it.
        with self._stoppers_lock:
            stopper.start()
            self.stoppers.append(stopper)

    #  Waits for all the stop sequences, also for the ones requested while waiting
    def _join_stoppers(self) -> None:
        joined = 0
        while True:
            with self._stoppers_lock:
                if joined == len(self.stoppers):
                    return
                stopper = self.stoppers[joined]
            stopper.join()
            joined += 1

    @property
    def fixture_names(self) -> list[str]:
        return list(self.conf.model.settings.get(FIXTURES_SETTINGS_KEY, {}).keys())

    #  Returns the named fixture, or None if it isn't defined. Fixtures are built on first use, so
    #  errors in unused fixtures don't affect the run.
    def fixture(self, name: str) -> Fixture | None:
        if name in self.fixtures:
            return self.fixtures[name]
        descs = self.conf.model.settings.get(FIXTURES_SETTINGS_KEY, {})
        if name not in descs:
            return None
        fixture = Fixture(name, descs[name], self.rti)
        self.fixtures[name] = fixture
        return fixture

    #  Only tests that are going to run require their fixtures. Skipped tests don't.
    @staticmethod
    def _requires_fixtures(test: Test) -> bool:
        return not (test.error or test.model.skip)

    #  Returns the conditions of the test, built on first use
    def conditions(self, test: Test) -> Conditions:
        if test.name not in self.test_conditions:
            self.test_conditions[test.name] = Conditions(test)
        return self.test_conditions[test.name]

    #  Checks the conditions of the tests of the matrix permutation, one test at a time, before the
    #  fixtures are set up. A test that the conditions keep from running doesn't take its fixtures
    #  up, and can't be blocked by them.
    def _check_conditions(self) -> None:
        self.pool.conditions = {}
        for test in self.selected_tests:
            if not self._requires_fixtures(test) or test.model.abstract or test.model.matrix:
                continue
            if not test.model.condition_list():
                continue
            conditions = self.conditions(test)
            conditions.prepare()
            #  Published to the stop requests before the run is checked for an abort, so that an
            #  interrupt either stops the conditions, or is seen here.
            self.curr_conditions = conditions
            try:
                if self.abort.is_set():
                    return
                verdict = conditions.evaluate()
            finally:
                self.curr_conditions = None
            #  What an interrupted check said is of no use
            if self.abort.is_set():
                return
            self.pool.conditions[test.name] = verdict

    #  Returns the fixtures required by the given tests, in definition order. Raises an exception
    #  if a required fixture isn't defined or is invalid.
    def _required_fixtures(self, tests: list[Test]) -> list[Fixture]:
        self.fixture_users = {}
        for test in tests:
            if not self._requires_fixtures(test):
                continue
            for name in test.model.fixture_list():
                self.fixture_users.setdefault(name, []).append(test.name)

        defined = self.fixture_names
        undefined = [name for name in self.fixture_users if name not in defined]
        if undefined:
            details = ", ".join(f"'{name}' (required by {', '.join(self.fixture_users[name])})"
                                for name in undefined)
            raise XeetException(f"Undefined fixtures: {details}")

        ret = []
        for name in defined:
            if name not in self.fixture_users:
                continue
            fixture = self.fixture(name)
            assert fixture is not None
            if fixture.error:
                raise XeetException(f"Fixture '{name}' error: {fixture.error}")
            ret.append(fixture)
        return ret

    #  Sets up the fixtures required by the run, in order. A fixture is activated (its setup is
    #  attempted) only if some test that requires it can still run. A failed setup blocks the
    #  tests that require the fixture.
    def _setup_fixtures(self, mtrx_res: MtrxResult,
                        activated: list[tuple[Fixture, FixtureResult]]) -> None:
        self.pool.blocked = {}
        if not self.rti.fixtures_enabled:
            return
        notifier = self.rti.notifier
        for fixture in self.run_fixtures:
            fixture_res = FixtureResult(name=fixture.name)
            fixture_res.set_start_time()
            mtrx_res.add_fixture_result(fixture_res)
            users = [name for name in self.fixture_users[fixture.name]
                     if name not in self.pool.blocked and not self.pool.conditions_unmet(name)]
            if self.abort.is_set():
                fixture_res.skip_reason = "Run aborted"
            elif not users:
                fixture_res.skip_reason = "No runnable test requires it"
            if fixture_res.skipped:
                fixture_res.set_end_time()
                notifier.on_fixture_setup_end(fixture_res)
                continue

            activated.append((fixture, fixture_res))
            fixture.prepare()
            if not fixture.setup_phase.steps:
                continue
            self.curr_fixture = fixture
            notifier.on_fixture_setup_start(fixture)
            fixture.run_setup(fixture_res)
            self.curr_fixture = None
            notifier.on_fixture_setup_end(fixture_res)
            if not fixture_res.setup_failed:
                continue
            reason = f"Fixture '{fixture.name}' setup failed: {fixture_res.setup_error_summary()}"
            for name in users:
                self.pool.blocked[name] = reason

    #  Tears down the activated fixtures, in reverse activation order
    def _teardown_fixtures(self, activated: list[tuple[Fixture, FixtureResult]]) -> None:
        notifier = self.rti.notifier
        self.in_teardowns = True
        skipped = []
        try:
            for fixture, fixture_res in reversed(activated):
                if not fixture.teardown_phase.steps:
                    fixture_res.set_end_time()
                    continue
                if self.skip_teardowns:
                    fixture_res.teardown_skip_reason = "Skipped by user interrupt"
                    fixture_res.set_end_time()
                    skipped.append(fixture.name)
                    notifier.on_fixture_teardown_end(fixture_res)
                    continue
                fixture.reset_stop()  # The fixture's setup might have been stopped
                self.curr_fixture = fixture
                notifier.on_fixture_teardown_start(fixture)
                fixture.run_teardown(fixture_res)
                self.curr_fixture = None
                fixture_res.set_end_time()
                notifier.on_fixture_teardown_end(fixture_res)
        finally:
            self.in_teardowns = False
            self.curr_fixture = None
        if skipped:
            notifier.on_run_message(f"Skipped fixtures teardowns: {', '.join(skipped)}",
                                    severity=logging.WARN)


@cache
def xeet_driver(settings: XeetSettings) -> _XeetDriver:
    return _XeetDriver(settings)
