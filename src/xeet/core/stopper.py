from typing import Protocol, TYPE_CHECKING
from time import monotonic, sleep

if TYPE_CHECKING:
    from .step import Step


#  Whatever owns steps that can be stopped: a test, a fixture, a phase, or a step
class StopTarget(Protocol):
    name: str

    #  Requests a stop, without waiting for anything
    def stop(self) -> None:
        ...

    def running_steps(self) -> list["Step"]:
        ...


_DFLT_GRACE = 3.0
_POLL_INTERVAL = 0.05
#  How long to wait for a step to end after it was forced to stop, before giving up on it
_FORCED_STOP_WAIT = 2.0


#  Stops the steps that are running in a group of tests and fixtures, in two phases. First all of
#  them are asked to stop (a soft stop). Then, the ones still running when their grace period ends,
#  are forced to (a hard stop). The grace periods overlap, so stopping many steps takes as long as
#  stopping the slowest one, not the sum of them.
#
#  Creating the sequence does the first phase. It only sets flags and asks the steps to stop, so it
#  never waits, and is safe to do in a signal handler. finish() does the waiting and the second
#  phase. It can't be called by the thread that runs one of the steps (e.g. a signal handler, in
#  case of a fixture's step on the main thread), as that step can't end while the thread waits.
class StopSequence:
    def __init__(self, targets: list[StopTarget]) -> None:
        self._start = monotonic()
        for target in targets:
            target.stop()
        self.pending: list[Step] = [step for target in targets for step in target.running_steps()]

    def finish(self) -> None:
        forced: list[Step] = []
        pending = self.pending
        while pending:
            now = monotonic()
            waiting = []
            for step in pending:
                if not step.is_running:
                    continue
                if step.soft_stop_failed:
                    step.warn("Stop request failed, forcing the step to stop")
                elif now < self._start + self._grace(step):
                    waiting.append(step)
                    continue
                else:
                    step.warn("Step is still running after its stop grace period, "
                              "forcing it to stop")
                step.stop(hard_stop=True)
                forced.append(step)
            pending = waiting
            if pending:
                sleep(_POLL_INTERVAL)

        deadline = monotonic() + _FORCED_STOP_WAIT
        for step in forced:
            while step.is_running and monotonic() < deadline:
                sleep(_POLL_INTERVAL)
            if step.is_running:
                step.error("Step is still running after it was forced to stop")

    #  The step's code can't be trusted
    @staticmethod
    def _grace(step: "Step") -> float:
        try:
            return float(step.stop_grace)
        except Exception:
            return _DFLT_GRACE
