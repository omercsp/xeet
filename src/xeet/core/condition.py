from . import RuntimeInfo
from .result import PhaseResult, TestPrimaryStatus, TestSecondaryStatus, TestStatus
from .step import Step, XeetStepInitException
from .test import Phase, Test
from xeet.common import XeetException, XeetVars
from xeet.steps import gen_step_model
from xeet.steps.exec_step import ExecStep, ExecStepModel, ExecStepResult
from dataclasses import dataclass
from typing import Any
import logging


#  The conditions of a test (its 'run_if' list) are commands, whose return codes tell whether the
#  test should run: 0 if it should, 1 if it should be skipped. Any other result, such as another
#  return code or a command that couldn't run, means the condition couldn't be checked, and the
#  test isn't run. The conditions are checked in order, until one doesn't hold.
#
#  A condition is an exec step, with a 'reason' to tell why the test was skipped. Nothing else
#  than its return code is checked.
REASON_KEY = "reason"
#  The exec step fields that judge the return code or the output of a command
REJECTED_FIELDS = ("allowed_rc", "not_run_rcs", "expected_stdout", "expected_stderr",
                   "expected_stdout_file", "expected_stderr_file")
_MET_RC = 0
_UNMET_RC = 1

_SKIPPED_STTS = TestStatus(TestPrimaryStatus.Skipped)
_INIT_ERR_STTS = TestStatus(TestPrimaryStatus.NotRun, TestSecondaryStatus.InitErr)
_TEST_ERR_STTS = TestStatus(TestPrimaryStatus.NotRun, TestSecondaryStatus.TestErr)


#  How a condition descriptor looks. Conditions are validated as exec steps, after taking the
#  reason out of the descriptor. This model is for the schema of the configuration.
class ConditionModel(ExecStepModel):
    reason: str = ""


#  The return code is judged by the conditions, and the step accepts any
class _ConditionStep(ExecStep):
    def _verify_rc(self, res: ExecStepResult) -> bool:
        res.rc_ok = True
        return True

    def _details_keys(self, full: bool) -> set[str]:
        return super()._details_keys(full) - set(REJECTED_FIELDS)


@dataclass
class ConditionsVerdict:
    status: TestStatus  # Undefined if all the conditions hold
    reason: str
    phase_res: PhaseResult

    #  Whether the test may run
    @property
    def met(self) -> bool:
        return self.status.primary == TestPrimaryStatus.Undefined


#  The conditions of a test. They run before the fixtures are set up, so a test that won't run
#  doesn't take its fixtures up, and they can't use what the fixtures create. They don't run as a
#  part of the test, so this object, and not the test, owns their steps, and can be stopped as a
#  fixture can. The steps run in the variables scope of the test, except for the variables of the
#  resources it obtains.
class Conditions:
    def __init__(self, test: Test) -> None:
        self.test = test
        self.name = test.name
        self.rti: RuntimeInfo = test.rti
        self.error = ""
        self.stop_requested = False
        self.phase = Phase(name="condition", owner=self, short_name="cnd", stop_on_err=True)
        self.steps: list[ExecStep] = []
        self.reasons: list[str] = []  # As written in the configuration
        self.reason_texts: list[str] = []  # With variables resolved, once the step is set up

        for index, desc in enumerate(test.model.condition_list()):
            try:
                self._add_step(index, desc)
            except XeetStepInitException as e:
                self.error = f"error initializing condition {index}: {e}"
                return

    def _add_step(self, index: int, desc: Any) -> None:
        if not isinstance(desc, dict):
            raise XeetStepInitException("Invalid condition descriptor")
        reason = desc.get(REASON_KEY, "")
        if not isinstance(reason, str):
            raise XeetStepInitException(f"'{REASON_KEY}' must be a string")

        #  Building a model adds the type to the descriptor, so don't touch the test's one
        step_desc = {k: v for k, v in desc.items() if k != REASON_KEY}
        step_desc.setdefault("type", "exec")
        model = gen_step_model(self, step_desc)
        if not isinstance(model, ExecStepModel):
            raise XeetStepInitException(
                f"A condition must be an exec step, not '{model.step_type}'")
        rejected = [k for k in REJECTED_FIELDS if k in model.user_keys()]
        if rejected:
            raise XeetStepInitException(
                f"A condition is judged by its return code alone, so it can't set "
                f"{', '.join(rejected)}")
        step = _ConditionStep(model=model, owner=self, phase=self.phase, step_index=index)
        self.steps.append(step)
        self.phase.steps.append(step)
        self.reasons.append(reason)
        self.reason_texts.append(reason)

    @property
    def debug_mode(self) -> bool:
        return self.rti.debug_mode

    #  Sets the output directory and the variables of the test, which change between matrix
    #  permutations and iterations. Also resets the stop requests, which must happen before the
    #  conditions are published to whoever may stop them.
    def prepare(self) -> None:
        self.reset_stop()
        self.test.setup(setup_steps=False)

    #  Resolves the variables of a condition. Raises XeetException on failure.
    def setup_step(self, index: int) -> None:
        step_xvars = XeetVars(parent=self.test.xvars)
        self.steps[index].setup(xvars=step_xvars, base_dir=self.test.output_dir)
        self.reason_texts[index] = str(step_xvars.expand(self.reasons[index]))

    #  Checks the conditions, in order. A condition is set up right before it runs, so one that
    #  can't be set up matters only if the conditions before it hold.
    def evaluate(self) -> ConditionsVerdict:
        phase_res = PhaseResult(name="Condition", phase=self.phase)
        if self.error:
            return self._verdict(_INIT_ERR_STTS, self.error, phase_res)
        self.notify(f"checking the conditions of '{self.name}'")
        notifier = self.rti.notifier
        notifier.on_phase_start(self.phase)
        phase_res.set_start_time()
        status, reason = TestStatus(), ""
        try:
            for index in range(len(self.steps)):
                status, reason = self._check(index, phase_res)
                if status.primary != TestPrimaryStatus.Undefined:
                    break
        finally:
            phase_res.set_end_time()
        notifier.on_phase_end(phase_res)
        return self._verdict(status, reason, phase_res)

    #  The step's own messages tell the return code and the end of its run, and the phase says
    #  that it completed, so what the conditions concluded has to be said here.
    def _verdict(self, status: TestStatus, reason: str, phase_res: PhaseResult
                 ) -> ConditionsVerdict:
        verdict = ConditionsVerdict(status, reason, phase_res)
        if verdict.met:
            self.notify(f"the conditions hold ({len(self.steps)})")
        elif status.primary == TestPrimaryStatus.Skipped:
            self.notify(f"the test is skipped - {reason}")
        else:
            self.warn(f"the test is not run ({status}) - {reason}")
        return verdict

    #  Returns an undefined status if the condition holds
    def _check(self, index: int, phase_res: PhaseResult) -> tuple[TestStatus, str]:
        step = self.steps[index]
        try:
            self.setup_step(index)
        except XeetException as e:
            return _INIT_ERR_STTS, f"error setting up condition #{index} - {e}"

        notifier = self.rti.notifier
        notifier.on_step_start(step)
        res = step.run()
        notifier.on_step_end(res)
        phase_res.append_step_result(res)
        assert isinstance(res, ExecStepResult)
        title = f"condition #{index} ('{step.cmd}')"
        if not res.completed:
            return _TEST_ERR_STTS, f"{title} didn't complete: {res.errmsg}"
        if res.rc == _MET_RC:
            self.notify(f"{title} holds")
            return TestStatus(), ""
        if res.rc == _UNMET_RC:
            self.notify(f"{title} doesn't hold")
            return _SKIPPED_STTS, self.reason_texts[index] or f"{title} doesn't hold"
        return _TEST_ERR_STTS, (f"{title} returned {res.rc}, but only {_MET_RC} (holds) and "
                                f"{_UNMET_RC} (doesn't hold) are valid{step.output_tails(res)}")

    #  Stops the running condition, or the next one to run, as a fixture does
    def stop(self) -> None:
        self.stop_requested = True
        self.phase.stop()

    def running_steps(self) -> list[Step]:
        return self.phase.running_steps()

    def reset_stop(self) -> None:
        self.stop_requested = False
        for step in self.steps:
            step.reset_stop()

    def notify(self, *args, **kwargs) -> None:
        self.rti.notifier.on_test_message(self.test, *args, **kwargs)

    def warn(self, *args, **kwargs) -> None:
        self.rti.notifier.on_test_message(self.test, *args, severity=logging.WARN, **kwargs)
