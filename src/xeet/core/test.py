from .resource import Resource
from .import RuntimeInfo, system_var_name, is_system_var_name
from .result import (TestResult, TestPrimaryStatus, TestSecondaryStatus, PhaseResult, TestStatus,
                     time_result)
from .step import Step, StepOwner, XeetStepInitException
from .watchdog import Watchdog
from xeet.common import (XeetException, XeetVars, XeetToken, XeetVarsModel, XeetTimeout,
                         timeout_value)
from xeet.steps import get_xstep_class, gen_step_model
from xeet.core.matrix import Matrix, MatrixModel
from typing import Annotated, Any, Callable
from functools import cached_property
from pydantic import Field, ConfigDict, AliasChoices, model_validator, BaseModel
from enum import Enum
from dataclasses import dataclass, field
import logging
import os


_EMPTY_STR = ""
_TEST_NANE_PATTERN = r"^[a-zA-Z0-9_-]*$"
#  Seconds the post-run phase may run, unless the test or the settings say otherwise, so that a
#  cleanup that hangs can't hang the run
_DFLT_POST_RUN_TIMEOUT = 300


class StepsInheritType(str, Enum):
    Prepend = "prepend"
    Append = "append"
    Replace = "replace"


class Requirement(str, Enum):
    Passed = "passed"  # The other test has to pass for the test to run
    Completed = "completed"  # The test runs after the other one ended, however it ended


#  The name of a test that another test depends on. A test with a matrix stands for all of its
#  permutations, and a permutation is named by its test and its index.
_DependencyName = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]+(:[0-9]+)?$")]


class DependencyModel(BaseModel):
    model_config = ConfigDict(extra='forbid')
    test: _DependencyName
    require: Requirement = Requirement.Passed


#  A dependency of a test, resolved to a test that can run
@dataclass
class Dependency:
    target: str
    require: Requirement


class _ResouceRequiremnt(BaseModel):
    model_config = ConfigDict(extra='forbid')
    pool: XeetToken
    count: int = Field(1, ge=1)
    names: list[XeetToken] = Field(default_factory=list)
    as_var: str = _EMPTY_STR

    @model_validator(mode='after')
    def post_validate(self) -> "_ResouceRequiremnt":
        if "names" in self.model_fields_set and "count" in self.model_fields_set:
            raise ValueError("Resource requirement can't have both 'names' and 'count'")
        if len(set([n for n in self.names])) != len(self.names):
            raise ValueError("Resource names must be unique")

        return self


class TestModel(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str = Field(pattern=_TEST_NANE_PATTERN, min_length=1)
    base: str = Field("", pattern=_TEST_NANE_PATTERN, min_length=1)
    abstract: bool = False
    short_desc: str = Field(_EMPTY_STR, max_length=75)
    long_desc: str = _EMPTY_STR
    groups: list[XeetToken] = Field(default_factory=list)
    pre_run: list[Any] = Field(default_factory=list)
    run: list[Any] = Field(default_factory=list)
    post_run: list[Any] = Field(default_factory=list)
    expected_failure: bool = False
    #  If the test fails, the tests of the matrix permutation that didn't start are not run
    abort_on_failure: bool = False
    skip: bool = False
    skip_reason: str = _EMPTY_STR
    var_map: XeetVarsModel = Field(default_factory=XeetVarsModel,
                                   validation_alias=AliasChoices("var_map", "variables", "vars"))
    matrix: MatrixModel = Field(default_factory=dict)

    #  Resource requirements
    resources: list[_ResouceRequiremnt] = Field(default_factory=list)

    #  Names of the fixtures the test requires (defined under 'settings.fixtures')
    fixtures: list[XeetToken] = Field(default_factory=list)

    #  Conditions for the test to run, each a command. See core/condition.py
    run_if: list[Any] = Field(default_factory=list)

    #  Seconds each phase may run, before it is stopped. See core/watchdog.py. Inherited. A null
    #  value is no limit, and differs from no value, where the default applies.
    pre_run_timeout: XeetTimeout | None = None
    run_timeout: XeetTimeout | None = None
    post_run_timeout: XeetTimeout | None = None

    #  The tests that this one depends on. A name alone is a dependency that has to pass.
    depends_on: list[_DependencyName | DependencyModel] = Field(default_factory=list)

    # Inheritance behavior
    inherit_variables: bool = True
    inherit_matrix: bool = True
    pre_run_inheritance: StepsInheritType = StepsInheritType.Replace
    run_inheritance: StepsInheritType = StepsInheritType.Replace
    post_run_inheritance: StepsInheritType = StepsInheritType.Replace

    # Internals
    parent: "TestModel | None" = Field(None, exclude=True)
    error: str = Field(_EMPTY_STR, exclude=True)
    prmttn: XeetVarsModel = Field(default_factory=XeetVarsModel, exclude=True)
    __test__ = False

    @model_validator(mode='after')
    def post_validate(self) -> "TestModel":
        if self.abstract and self.groups:
            raise ValueError("Abstract tests can't have groups")

        user_vars = self.var_map.keys()
        for var in user_vars:
            if is_system_var_name(var):
                raise ValueError(f"Invalid user variable name '{var}'.")

        intersection = set(user_vars).intersection(set(self.matrix.keys()))
        if intersection:
            raise ValueError(f"User variables {intersection} are also used in matrix. "
                             "This is not allowed, as it may lead to unexpected results.")

        if len(set(self.fixtures)) != len(self.fixtures):
            raise ValueError("Fixture names must be unique")

        dependencies = [d if isinstance(d, str) else d.test for d in self.depends_on]
        if len(set(dependencies)) != len(dependencies):
            raise ValueError("Dependency names must be unique")

        groups = []
        for g in self.groups:
            g = g.strip()
            if not g:
                continue
            groups.append(g)
        self.groups = groups
        return self

    def set_parent(self, parent: "TestModel") -> None:
        self.parent = parent
        if parent.error:
            self.error = f"Error in parent '{parent.name}': {parent.error}"
            return
        if self.inherit_matrix and parent.matrix:
            self.matrix = {**parent.matrix, **self.matrix}
        if self.inherit_matrix or self.inherit_variables:
            intersection = set(self.variables().keys()).intersection(set(self.matrix.keys()))
            if intersection:
                self.error = (
                    f"After inheriting '{parent.name}', the following tokens are used for "
                    f"both variables and matrix: {intersection}. This is not allowed, as "
                    "it may lead to unexpected results."
                )

    def variables(self) -> XeetVarsModel:
        if self.inherit_variables and self.parent:
            parent_vars = self.parent.variables()
            return XeetVarsModel(**{**parent_vars, **self.var_map})
        return self.var_map

    def _step_list(self, steps_key: str) -> list:
        self_steps = getattr(self, steps_key)
        inherit_method = getattr(self, f"{steps_key}_inheritance")
        if not self.parent or (inherit_method == StepsInheritType.Replace and steps_key in
                               self.model_fields_set):
            return self_steps

        if inherit_method == StepsInheritType.Append:
            ret = self.parent._step_list(steps_key) + self_steps
        else:
            ret = self_steps + self.parent._step_list(steps_key)
        return ret

    def pre_run_steps(self) -> list[Any]:
        return self._step_list("pre_run")

    def run_steps(self) -> list[Any]:
        return self._step_list("run")

    def post_run_steps(self) -> list[Any]:
        return self._step_list("post_run")

    #  Not every field shouild use this. Some fields are not to be inherited.
    def _inherited_value(self, name: str) -> Any:
        if name not in self.model_fields_set and self.parent:
            return self.parent._inherited_value(name)
        return getattr(self, name)

    def resource_list(self) -> list[_ResouceRequiremnt]:
        return self._inherited_value("resources")

    def fixture_list(self) -> list[str]:
        return self._inherited_value("fixtures")

    def condition_list(self) -> list[Any]:
        return self._inherited_value("run_if")

    def dependency_list(self) -> list[DependencyModel]:
        return [DependencyModel(test=d) if isinstance(d, str) else d
                for d in self._inherited_value("depends_on")]

    #  Returns whether the test, or a test it inherits from, sets the field, and its value
    def timeout_setting(self, name: str) -> tuple[bool, Any]:
        if name in self.model_fields_set:
            return True, getattr(self, name)
        if self.parent:
            return self.parent.timeout_setting(name)
        return False, None

    def aborts_on_failure(self) -> bool:
        return self._inherited_value("abort_on_failure")

    def matrix_permutations(self) -> list["TestModel"]:
        models = []
        if not self.matrix:
            return models
        matrix = Matrix(self.matrix)
        for i, prmttn in enumerate(matrix.permutations()):
            desc = self.model_dump()
            desc["name"] = f"{self.name}:{i}"
            desc["matrix"] = dict()
            test = TestModel(**desc)
            test.prmttn = prmttn
            models.append(test)
        return models


@dataclass
class Phase:
    name: str
    owner: StepOwner
    short_name: str
    stop_on_err: bool
    steps: list[Step] = field(default_factory=list)
    on_fail_status: TestPrimaryStatus = TestPrimaryStatus.Undefined
    on_run_err_status: TestPrimaryStatus = TestPrimaryStatus.Undefined
    #  Whether a stop request of the owner applies to the phase's steps
    stoppable: bool = True
    #  Seconds the phase may run, before it is stopped. None is no limit.
    timeout: float | None = None

    #  Returns the started watchdog that keeps the limit of the phase, if it has one. It must be
    #  cancelled once the phase is done, see Watchdog.
    def start_watchdog(self) -> Watchdog | None:
        if not self.timeout:
            return None
        limit = self.timeout
        watchdog = Watchdog(limit, self, lambda: self.owner.warn(
            f"Time limit of {limit:g}s of the {self.name} phase is up, stopping it"))
        watchdog.start()
        return watchdog

    def stop(self):
        for step in self.steps:
            step.stop()

    def running_steps(self) -> list[Step]:
        return [step for step in self.steps if step.is_running]


class Test:
    __test__ = False

    def __init__(self, model: TestModel, rti: RuntimeInfo, index: int = -1) -> None:
        self.model = model
        self.rti = rti
        self.name: str = model.name
        self.pre_phase = Phase(name="pre", owner=self, short_name="pre", stop_on_err=True)
        self.main_phase = Phase(name="main", owner=self, short_name="stp", stop_on_err=True)
        self.post_phase = Phase(name="post", owner=self, short_name="pst", stop_on_err=False,
                                stoppable=False)
        self.index = index
        self.obtained_resources: list[Resource] = []
        self.obtained_vars: list[str] = []
        self.prmmtn_tests: list[Test] = list()
        #  What the test depends on, as tests that can run. Resolved once all the tests are known.
        self.dependencies: list[Dependency] = []

        self.base = self.model.base
        self.error = model.error
        self.steps_built = False
        self.output_dir = _EMPTY_STR
        self.stop_requested = False
        self.prmttn_values: dict[str, Any] = dict()
        self.mtrx_base_name = self.name
        self.permutation_index = -1

        parts = self.name.split(":")
        if len(parts) == 2:
            try:
                self.mtrx_base_name = parts[0]
                self.permutation_index = int(parts[1])
                if self.permutation_index < 0:
                    raise ValueError()
            except ValueError:
                self.error = f"Invalid permutation name '{self.name}'"
                return

        try:
            variables = {**model.variables(), **model.prmttn}
            self.xvars = XeetVars(variables, rti.xvars)
        except XeetException as e:
            self.error = str(e)
            return
        self.xvars.set_vars({
            system_var_name("TEST_NAME"): self.name,
            system_var_name("TEST_BASE_NAME"): self.mtrx_base_name,
        })

    @cached_property
    def is_permutation(self) -> bool:
        return self.permutation_index >= 0

    #  Steps are built on demand, not on test creation. Building a step resolves its
    #  'base' reference and validates its model, which is wasted work for tests that
    #  won't run. Callers that need the steps, or need step initialization errors to
    #  show up in self.error, must call this first. It's idempotent.
    def build_steps(self) -> None:
        if self.steps_built:
            return
        self.steps_built = True
        if self.error:
            self.notify(f"skipping phase initialization due to error - {self.error}", dbg_pr=True)
            return

        phase_steps = ((self.pre_phase, self.model.pre_run_steps()),
                       (self.main_phase, self.model.run_steps()),
                       (self.post_phase, self.model.post_run_steps()))
        for phase, steps in phase_steps:
            self._init_phase_steps(phase, steps)
            if self.error:
                return

    def _init_phase_steps(self, phase: Phase, steps: list[dict]) -> None:
        for index, step_desc in enumerate(steps):
            try:
                self.notify(f"initializing {phase.name} step {index}")
                step_model = gen_step_model(self, step_desc)
                step_class = get_xstep_class(step_model.step_type)
                if step_class is None:  # Shouldn't happen
                    raise XeetStepInitException(f"Unknown step type '{step_model.step_type}'")
                step = step_class(model=step_model, owner=self, phase=phase, step_index=index)
                phase.steps.append(step)
            except XeetStepInitException as e:
                self.error = f"error initializing {phase.name} step {index}: {e}"

    @property
    def debug_mode(self) -> bool:
        return self.rti.debug_mode

    def set_matrix_prmttn(self, index: int, prmttn: dict, count: int | None = None) -> None:
        self.permutation_index = index
        self.model.prmttn = prmttn
        self.xvars.set_vars(prmttn)
        if count is None:
            count = Matrix(self.model.matrix).prmttns_count if self.model.matrix else 1
        self.xvars.set_vars({
            system_var_name("MATRIX_INDEX"): index,
            system_var_name("MATRIX_COUNT"): count,
            system_var_name("MATRIX_PERMUTATION"): prmttn,
        })

    def setup(self, setup_steps: bool) -> None:
        if self.error:
            self.notify(f"skipping setup due to error - {self.error}", dbg_pr=True)
            return
        if self.model.matrix and not self.model.prmttn:
            matrix = Matrix(self.model.matrix)
            if matrix.prmttns_count:
                self.set_matrix_prmttn(0, matrix.permutations_list()[0], matrix.prmttns_count)
        self.notify("setting up", dbg_pr=False)
        self.output_dir = f"{self.rti.output_dir}/{self.name}"

        self.xvars.set_vars({system_var_name("TEST_OUT_DIR"): self.output_dir})
        if not setup_steps:
            return
        self.setup_steps()

    #  Resolves each step's variables and output paths. Unlike build_steps() this runs
    #  once per iteration, since the output directory changes between iterations.
    def setup_steps(self) -> None:
        if self.error:
            self.notify(f"skipping step initialization due to error - {self.error}", dbg_pr=True)
            return

        step_xvars = XeetVars(parent=self.xvars)
        try:
            self.pre_phase.timeout = self._phase_timeout("pre_run", None)
            self.main_phase.timeout = self._phase_timeout("run", None)
            self.post_phase.timeout = self._phase_timeout("post_run", _DFLT_POST_RUN_TIMEOUT)
            for phase in (self.pre_phase, self.main_phase, self.post_phase):
                for step in phase.steps:
                    step.setup(xvars=step_xvars, base_dir=self.output_dir)
                    step_xvars.reset()
        except XeetException as e:
            self.error = str(e)
            self.notify(f"error setting up test - {e}", dbg_pr=True)

    #  The limit of a phase: what the test, or a test it inherits from, says, or else what the
    #  settings say, or else the built-in one. A null is no limit.
    def _phase_timeout(self, phase_name: str, builtin: float | None) -> float | None:
        name = f"{phase_name}_timeout"
        is_set, value = self.model.timeout_setting(name)
        if is_set:
            return timeout_value(self.xvars, value, name)
        name = f"default_{name}"
        value, found = self.rti.config_ref(f"settings.xeet.{name}")
        if found:
            return timeout_value(self.xvars, value, name)
        return builtin

    def release_resources(self) -> None:
        for r in self.obtained_resources:
            r.release()
        self.obtained_resources.clear()
        if self.obtained_vars:
            self.xvars.pop_vars(self.obtained_vars)
            self.obtained_vars.clear()

    def obtain_resources(self) -> bool:
        try:
            for req in self.model.resource_list():
                self.notify(f"obtaining resource '{req.pool}'")
                if req.names:
                    names = [n for n in req.names]
                    obtained = self.rti.obtain_resource_list(req.pool, names)
                else:
                    obtained = self.rti.obtain_resource_list(req.pool, req.count)

                if not obtained:
                    self.notify(f"resource '{req.pool}' not available")
                    self.release_resources()
                    return False

                self.obtained_resources.extend(obtained)
                if req.as_var:
                    if self.xvars.has_var(req.as_var):
                        raise XeetException(f"Variable '{req.as_var}' already exists."
                                            " Can't assign resource to it")
                    if req.names:
                        var_value = {r.name: r.value for r in obtained}
                    else:
                        if req.count == 1:
                            var_value = obtained[0].value
                        else:
                            var_value = [r.value for r in obtained]
                    self.xvars.set_vars({req.as_var: var_value})
                    self.obtained_vars.append(req.as_var)
        except XeetException as e:
            self.error = f"Error obtaining resources - {e}"
            self.notify(self.error)
            self.release_resources()
            # We return true, as thes test doesn't have any resources at this point
            # it is marekd as with error, but we want other tests to run.
        return True

    def _mkdir_output_dir(self) -> None:
        self.notify(f"setting up output directory '{self.output_dir}'")
        try:
            os.makedirs(self.output_dir, exist_ok=True)
        except OSError as e:
            raise XeetException(f"Error creating output directory - {e.strerror}")

    _PhaseFunc = Callable[[TestResult], PhaseResult]

    @time_result
    def run(self) -> TestResult:
        if self.model.abstract:
            raise XeetException("Can't run abstract tasks")
        if self.model.matrix:
            raise XeetException("Can't run tests with matrix")

        res = TestResult(test=self)
        if self.error:
            res.status = TestStatus(TestPrimaryStatus.NotRun, TestSecondaryStatus.InitErr)
            res.status_reason = self.error
            return res
        if self.model.skip:
            self.notify("marked to be skipped", dbg_pr=True)
            res.status = TestStatus(TestPrimaryStatus.Skipped)
            res.status_reason = self.model.skip_reason
            return res

        self.setup(setup_steps=True)
        if self.error:
            res.status = TestStatus(TestPrimaryStatus.NotRun, TestSecondaryStatus.InitErr)
            res.status_reason = self.error
            return res

        if not self.main_phase.steps:
            self.notify("no command for test, will not run", dbg_pr=True)
            res.status = TestStatus(TestPrimaryStatus.NotRun)
            res.status_reason = "No command"
            return res

        self.notify("starting run", dbg_pr=False)
        self._mkdir_output_dir()

        self._exec_phase(self.pre_phase, res, res.pre_run_res, self._pre_phase_exec, True)
        self._exec_phase(self.main_phase, res, res.main_res, self._main_phase_exec, True)
        self._exec_phase(self.post_phase, res, res.post_run_res, self._post_phase_exec, False)
        return res

    def _exec_phase(self, phase: Phase, test_res: TestResult, phase_res: PhaseResult,
                    phase_func: _PhaseFunc, skip_on_err: bool) -> PhaseResult:
        if test_res.status.primary != TestPrimaryStatus.Undefined and skip_on_err:
            self.notify(f"skipping {phase.name} phase, test status={test_res.status}",
                        dbg_pr=False)
            return phase_res
        if not phase.steps:
            self.notify(f"skipping {phase.name} phase; no steps", dbg_pr=False)
            return phase_res
        self.rti.notifier.on_phase_start(phase)
        phase_func(test_res)
        self.rti.notifier.on_phase_end(phase_res)
        return phase_res

    @time_result
    def _pre_phase_exec(self, res: TestResult) -> PhaseResult:
        if not self.pre_phase.steps:
            return res.pre_run_res
        self._run_phase(self.pre_phase, res.pre_run_res)
        if not res.pre_run_res.completed or res.pre_run_res.failed:
            res.status.primary = TestPrimaryStatus.NotRun
            if self.stop_requested:
                res.status.secondary = TestSecondaryStatus.Stopped
            else:
                timed_out = res.pre_run_res.timed_out
                res.status.secondary = TestSecondaryStatus.PreTestTimeout if timed_out else \
                    TestSecondaryStatus.PreTestErr
                res.status_reason = res.pre_run_res.error_summary()
        return res.pre_run_res

    @time_result
    def _main_phase_exec(self, res: TestResult) -> PhaseResult:
        if res.status.primary != TestPrimaryStatus.Undefined:
            return res.main_res
        self._run_phase(self.main_phase, res.main_res)
        #  A test that exceeded its limit failed, unless it was stopped for another reason
        timed_out = res.main_res.timed_out and not self.stop_requested
        if not res.main_res.completed and not timed_out:
            res.status.primary = TestPrimaryStatus.NotRun
            if self.stop_requested:
                res.status.secondary = TestSecondaryStatus.Stopped
            else:
                res.status.secondary = TestSecondaryStatus.TestErr
            res.status_reason = res.main_res.error_summary()
            return res.main_res
        if res.main_res.failed or timed_out:
            if self.model.expected_failure:
                res.status.primary = TestPrimaryStatus.Passed
                res.status.secondary = TestSecondaryStatus.ExpectedFail
            else:
                res.status.primary = TestPrimaryStatus.Failed
                if timed_out:
                    res.status.secondary = TestSecondaryStatus.Timeout
                res.status_reason = res.main_res.error_summary()
            return res.main_res
        if self.model.expected_failure:
            res.status.primary = TestPrimaryStatus.Failed
            res.status.secondary = TestSecondaryStatus.UnexpectedPass
            return res.main_res
        res.status.primary = TestPrimaryStatus.Passed
        return res.main_res

    @time_result
    def _post_phase_exec(self, res: TestResult) -> PhaseResult:
        if not self.post_phase.steps:
            return res.post_run_res
        self._run_phase(self.post_phase, res.post_run_res)

        if res.post_run_res.completed and not res.post_run_res.failed:
            return res.post_run_res

        if not res.post_run_res.completed:
            res.post_run_status = TestPrimaryStatus.NotRun
        elif res.post_run_res.failed:
            res.post_run_status = TestPrimaryStatus.Failed
        return res.post_run_res

    def _run_phase(self, phase: Phase, res: PhaseResult) -> None:
        if not phase.steps:
            return
        notifier = self.rti.notifier

        watchdog = phase.start_watchdog()
        try:
            for step in phase.steps:
                notifier.on_step_start(step)
                step_res = step.run()
                notifier.on_step_end(step_res)
                res.append_step_result(step_res)
                if phase.stop_on_err and (step_res.failed or not step_res.completed):
                    break
        finally:
            #  A phase that completed before the limit's stop reached it wasn't stopped for it
            if watchdog and watchdog.cancel() and not res.completed:
                res.timeout_period = watchdog.limit

    #  A stop applies to the pre and main phases only. The post phase is a cleanup, and must run
    #  even if the test was stopped.
    def stop(self) -> None:
        self.stop_requested = True
        self.pre_phase.stop()
        self.main_phase.stop()

    #  Tests are reused by every matrix permutation and iteration, and a stop of one doesn't apply
    #  to the next
    def reset_stop(self) -> None:
        self.stop_requested = False
        for phase in (self.pre_phase, self.main_phase, self.post_phase):
            for step in phase.steps:
                step.reset_stop()

    def running_steps(self) -> list[Step]:
        return self.pre_phase.running_steps() + self.main_phase.running_steps()

    def notify(self, *args, **kwargs) -> None:
        self.rti.notifier.on_test_message(self, *args, **kwargs)

    def warn(self, *args, **kwargs) -> None:
        self.rti.notifier.on_test_message(self, *args, severity=logging.WARN, **kwargs)
