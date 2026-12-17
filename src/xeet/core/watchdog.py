from .stopper import StopSequence, StopTarget
from typing import Callable, TYPE_CHECKING
from threading import Event, Lock, Thread, TIMEOUT_MAX

if TYPE_CHECKING:
    from .step import Step


#  Adapts a step to a stop target, to stop it alone
class StepTarget:
    def __init__(self, step: "Step") -> None:
        self.step = step
        self.name = step.print_name()

    def stop(self) -> None:
        self.step.stop()

    def running_steps(self) -> list["Step"]:
        return [self.step] if self.step.is_running else []


#  Stops its target if it is still running when the time limit is up, in the two phases that every
#  stop has (see StopSequence). It's how a limit is kept for a phase, or for a step.
#
#  Whoever started the watchdog must end it with cancel(), also if the limit was up, once the
#  target is idle. It waits for the stop that is in progress, which only ends when the target does,
#  so that nothing is left to stop whatever runs next.
class Watchdog:
    def __init__(self, limit: float, target: StopTarget, on_expiry: Callable[[], None] | None = None
                 ) -> None:
        self.limit = limit
        self.target = target
        self.on_expiry = on_expiry
        self.expired = False
        self._cancelled = False
        self._ended = Event()
        self._lock = Lock()
        self._thread = Thread(target=self._watch, name="xeet-watchdog", daemon=True)

    def start(self) -> None:
        self._thread.start()

    #  Returns whether the limit was up. The limit being up is decided under the lock, so a limit
    #  that ends just as the watchdog is cancelled, is either kept in full, or not at all.
    def cancel(self) -> bool:
        with self._lock:
            self._cancelled = True
            self._ended.set()
        self._thread.join()
        return self.expired

    def _watch(self) -> None:
        if self._ended.wait(min(self.limit, TIMEOUT_MAX)):
            return
        with self._lock:
            if self._cancelled:
                return
            self.expired = True
        if self.on_expiry:
            self.on_expiry()
        StopSequence([self.target]).finish()
