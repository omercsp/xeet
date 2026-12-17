import logging
from . import system_var_name, RuntimeInfo
from .result import StepResult, time_result
from .watchdog import StepTarget, Watchdog
from xeet.common import XeetVars, XeetException, XeetTimeout, timeout_value, yes_no_str
from pydantic import BaseModel, ConfigDict, Field
from typing import Any, Protocol, TYPE_CHECKING
from threading import Lock, Event
import traceback
import os

if TYPE_CHECKING:
    from .test import Phase


class StepModel(BaseModel):
    model_config = ConfigDict(extra='forbid')
    base: str = ""
    step_type: str = Field("", validation_alias="type")
    name: str = ""
    #  Seconds the step may run, before it's stopped. See Watchdog.
    timeout: XeetTimeout | None = None
    parent: "StepModel | None" = Field(None, exclude=True)

    def set_parent(self, parent: "StepModel") -> None:
        self.parent = parent
        parent_field_keys = parent.user_keys()
        self_keys = self.user_keys(include_parent=False)
        for attr in parent_field_keys:
            if attr not in self_keys and hasattr(parent, attr):
                setattr(self, attr, getattr(parent, attr))

    def user_keys(self, include_parent: bool = True) -> set[str]:
        ret = set(self.model_dump(exclude_unset=True).keys())
        if self.parent and include_parent:
            ret = ret.union(self.parent.user_keys(include_parent=True))
        return ret


#  The entity that owns and runs steps (e.g. a test). Steps, phases and event reporters may
#  only rely on the members listed here, as the owner isn't necessarily a test.
class StepOwner(Protocol):
    name: str
    rti: RuntimeInfo
    stop_requested: bool

    @property
    def debug_mode(self) -> bool:
        ...

    def notify(self, *args, **kwargs) -> None:
        ...

    def warn(self, *args, **kwargs) -> None:
        ...


class XeetStepException(XeetException):
    ...


class XeetStepInitException(XeetStepException):
    ...


class Step:
    @staticmethod
    def model_class() -> type[StepModel]:
        return StepModel

    @staticmethod
    def result_class() -> type[StepResult]:
        return StepResult

    def __init__(self, model: StepModel, owner: StepOwner, phase: "Phase", step_index) -> None:
        self.model = model
        self.owner = owner
        self.phase = phase
        self.step_index = step_index
        self.xvars: XeetVars = None  # type: ignore
        self.output_dir = ""
        self.timeout: float | None = None  # The resolved limit, set by setup()
        self.step_run_lock = Lock()
        self.stop_requested = False
        self.soft_stop_failed = False  # Set if the step's soft stop raised an exception
        self._idle = Event()  # Set whenever the step isn't running
        self._idle.set()

    @property
    def rti(self) -> RuntimeInfo:
        return self.owner.rti

    def setup(self, xvars: XeetVars, base_dir: str):
        self.xvars = xvars
        self.output_dir = os.path.join(base_dir, f"{self.phase.short_name}{self.step_index}")
        self.xvars.set_vars({
            system_var_name("STEP_OUT_DIR"): self.output_dir,
            system_var_name("STEP_INDEX"): self.step_index,
        })
        self.timeout = timeout_value(self.xvars, self.model.timeout, "timeout")

    @property
    def was_setup(self) -> bool:
        return self.xvars is not None

    def notify(self, *args, **kwargs) -> None:
        self.rti.notifier.on_step_message(self, *args, **kwargs)

    def warn(self, *args, **kwargs) -> None:
        self.rti.notifier.on_step_message(self, *args, severity=logging.WARN, **kwargs)

    def error(self, *args, **kwargs) -> None:
        self.rti.notifier.on_step_message(self, *args, severity=logging.ERROR, **kwargs)

    def debug(self, *args, **kwargs) -> None:
        self.rti.notifier.on_step_message(self, *args, dbg_pr=True, **kwargs)

    def output(self, *args, **kwargs) -> None:
        self.rti.notifier.on_step_output(self, *args, **kwargs)

    #  The step's code may be a plugin, which xeet can't trust: an unexpected exception ends the
    #  step as incomplete, instead of killing the runner thread.
    @time_result
    def run(self) -> StepResult:
        res = self.result_class()(step=self, output_dir=self.output_dir)
        #  The owner may have been stopped before the step started, even before its steps were
        #  built, in which case the step itself was never asked to stop. The check and marking
        #  the step as running are atomic with stop(), so a step is either refused or stopped.
        with self.step_run_lock:
            if self.stop_requested or (self.phase.stoppable and self.owner.stop_requested):
                res.errmsg = "Stop requested before starting the step"
                return res
            self._idle.clear()
        watchdog = self._start_watchdog()
        try:
            os.makedirs(self.output_dir, exist_ok=True)
            res.completed = self._run(res)
        except Exception as e:
            res.completed = False
            res.errmsg = f"Unexpected error - {type(e).__name__}: {e}"
            self.error(f"{res.errmsg}\n{traceback.format_exc()}")
        finally:
            #  The watchdog waits for a stop that is in progress, which ends when the step does
            self._idle.set()
            expired = watchdog.cancel() if watchdog else False
        #  A step that completed before the limit's stop reached it wasn't stopped for it
        if watchdog and expired and not res.completed:
            res.timeout_period = watchdog.limit
            res.errmsg = f"Timeout expired after {watchdog.limit:g}s"
        return res

    def _start_watchdog(self) -> Watchdog | None:
        if not self.timeout:
            return None
        limit = self.timeout
        watchdog = Watchdog(limit, StepTarget(self), lambda: self.warn(
            f"Time limit of {limit:g}s is up, stopping the step"))
        watchdog.start()
        return watchdog

    @property
    def is_running(self) -> bool:
        return not self._idle.is_set()

    def print_name(self) -> str:
        if self.model.name:
            return f"{self.model.step_type} ('{self.model.name}')"
        return self.model.step_type

    def summary(self) -> str:
        return self.print_name()

    @property
    def debug_mode(self) -> bool:
        return self.owner.debug_mode

    def _run(self, _: StepResult) -> bool:
        raise NotImplementedError

    #  Asks the step to stop (hard_stop=False), or forces it to (hard_stop=True). Never raises, as
    #  the step's code can't be trusted. A soft stop that raised is recorded, so xeet won't wait
    #  for a step that failed to even try to stop.
    def stop(self, hard_stop: bool = False) -> None:
        with self.step_run_lock:
            self.stop_requested = True
            was_running = self.is_running
            try:
                self._stop(hard_stop)
            except Exception as e:
                #  A step that ended while it was being stopped may well fail to stop, as whatever
                #  it ran is gone. That's no error. A step that wasn't running to begin with,
                #  though, must not fail to be stopped.
                if was_running and not self.is_running:
                    self.notify(f"Ignoring a failure to stop a step that has just ended - "
                                f"{type(e).__name__}: {e}")
                    return
                if not hard_stop:
                    self.soft_stop_failed = True
                self.error(f"Error {'forcing' if hard_stop else 'requesting'} stop - "
                           f"{type(e).__name__}: {e}")

    #  Steps are reused by every matrix permutation and iteration, and a stop of one doesn't apply
    #  to the next
    def reset_stop(self) -> None:
        self.stop_requested = False
        self.soft_stop_failed = False

    #  Derived classes that run something that can take long override this. Called from a thread
    #  other than the one running the step, at any time (also when the step isn't running, which
    #  must be a no-op). Both calls must return promptly, and not wait for the step to end, which
    #  xeet does. A soft stop (hard_stop=False) asks the step to stop gracefully. If the step is
    #  still running after stop_grace, xeet calls again with hard_stop=True, which must force it.
    #  A hard stop may come without a prior soft one.
    def _stop(self, hard_stop: bool) -> None:
        ...

    #  How long (seconds) a step may take to stop after a soft stop, before it's forced to
    @property
    def stop_grace(self) -> float:
        return 3.0

    _DFLT_KEYS = ["name", "step_type", "base"]

    #  Internal model fields, never reported as step details. Filtered here rather
    #  than in _details_keys() so derived classes can't reintroduce them.
    _INTERNAL_KEYS = {"model_config", "parent"}

    def details(self, full: bool, printable: bool) -> dict[str, Any]:
        keys = self._details_keys(full=full) - self._INTERNAL_KEYS

        ret = dict()
        order = self._DFLT_KEYS + self._field_details_order()
        #  Sort the leftovers, otherwise set iteration makes the output order
        #  vary between runs (str hashing is randomized per process)
        order = order + sorted(keys - set(order))
        for key in order:
            if key not in keys:
                continue
            key_name = self._printable_field_name(key) if printable else key
            ret[key_name] = self._detail_value(key=key, printable=printable, setup=self.was_setup)
        return ret

    #  Return a valid output path for the step.
    def _output_file(self, name: str) -> str:
        if not name:
            raise XeetStepException("Empty output file name")
        if os.path.isabs(name):
            raise XeetStepException(f"Output file '{name}' must be relative")
        return os.path.join(self.output_dir, name)

    def _details_keys(self, full: bool) -> set[str]:
        if full:
            return set(StepModel.model_fields.keys())
        return self.model.user_keys()

    #  Sets the order of the fields in the printable details list. Fields that
    #  shoudl be printed but not on the list, will be printed after the fields
    #  in this list in arbitrary order.
    def _field_details_order(self) -> list[str]:
        return []

    def _detail_value(self, key: str, printable: bool, **_) -> Any:
        try:
            value = getattr(self.model, key)
        except AttributeError:
            return "<Not set>"
        return self._printable_value(value) if printable else value

    _EMPTY = "<empty>"

    def _printable_value(self, value: Any) -> Any:
        if isinstance(value, bool):
            return yes_no_str(value)
        if isinstance(value, (list, tuple)):
            if not value:
                return self._EMPTY
            return ", ".join([str(x) for x in value])
        if isinstance(value, str) and not value:
            return f"'' {self._EMPTY}"
        if isinstance(value, dict) and not value:
            return self._EMPTY
        return str(value)

    #  Converts the field name to a printable string. Derived classes can override
    #  this method to provide custom formatting
    def _printable_field_name(self, name: str) -> str:
        if not name:
            return name
        ret = name.replace("_", " ")
        ret = ret[0].upper() + ret[1:]
        return ret
