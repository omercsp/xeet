from ut import *
from ut.ut_exec_defs import gen_exec_step_desc
from xeet.core.api import XeetRunSettings
from xeet.core.driver import _XeetDriver
from xeet.core.result import RunResult, TestPrimaryStatus, TestSecondaryStatus, TestStatus
from pathlib import Path
from threading import Thread
from time import monotonic, sleep
import os
import signal


_WAIT = 10
_STOPPED = TestStatus(TestPrimaryStatus.NotRun, TestSecondaryStatus.Stopped)
#  The commands run with a shell. A child is started in the background, and its pid is written to
#  a file, in a way that the file is complete once it exists.
_START_CHILD = "sleep 300 & echo $! > {pid}.tmp; mv {pid}.tmp {pid}"


def _read_pid(path: Path) -> int:
    deadline = monotonic() + _WAIT
    while not path.exists():
        assert monotonic() < deadline, f"{path} wasn't written"
        sleep(0.01)
    return int(path.read_text())


#  A process that ended but wasn't collected yet (a zombie) is gone, as far as we care
def _alive(pid: int) -> bool:
    try:
        with open(f"/proc/{pid}/stat") as f:
            stat = f.read()
    except FileNotFoundError:
        return False
    return stat.rsplit(")", 1)[1].split()[0] != "Z"


def _interrupt_when_written(driver: _XeetDriver, path: Path) -> Thread:
    def _interrupt() -> None:
        _read_pid(path)
        driver._stop_runners()

    thread = Thread(target=_interrupt, daemon=True)
    thread.start()
    return thread


#  Runs the tests, interrupted as Ctrl-C does once the pid file is written. Returns the results,
#  and the time the run took.
def _run_interrupted(xut: XeetUnittest, pid_file: Path) -> tuple[RunResult, float]:
    thread = _interrupt_when_written(xut.driver(), pid_file)
    start = monotonic()
    run_res = xut.driver().run(XeetRunSettings())
    thread.join(_WAIT)
    return run_res, monotonic() - start


def _step(pid_file: Path, cmd: str = "", **kwargs) -> dict:
    cmd = cmd or f"{_START_CHILD}; wait"
    return gen_exec_step_desc(cmd=cmd.format(pid=pid_file), use_shell=True, **kwargs)


def test_timeout_ends_the_children(xut: XeetUnittest, tmp_path: Path):
    pid_file = tmp_path / "pid"
    xut.add_test(TEST0, run=[_step(pid_file, timeout=1)], save=True)
    res = xut.run_test(TEST0)
    assert not res.main_res.completed
    assert not _alive(_read_pid(pid_file))


def test_stop_ends_the_children(xut: XeetUnittest, tmp_path: Path):
    pid_file = tmp_path / "pid"
    xut.add_test(TEST0, run=[_step(pid_file)], save=True)
    run_res, _ = _run_interrupted(xut, pid_file)
    assert run_res.test_result(TEST0, 0, 0).status == _STOPPED
    assert not _alive(_read_pid(pid_file))


def test_stop_asks_the_group_to_end_first(xut: XeetUnittest, tmp_path: Path):
    pid_file, marker = tmp_path / "pid", tmp_path / "marker"
    cmd = f"trap 'echo term > {marker}; exit 0' TERM; {_START_CHILD}; wait"
    xut.add_test(TEST0, run=[_step(pid_file, cmd, stop_process_wait=30)], save=True)
    run_res, elapsed = _run_interrupted(xut, pid_file)
    #  The command was terminated, not killed, and the long grace period wasn't waited for
    assert run_res.test_result(TEST0, 0, 0).status == _STOPPED
    assert marker.read_text() == "term\n"
    assert not _alive(_read_pid(pid_file))
    assert elapsed < _WAIT


def test_children_that_ignore_the_stop_are_killed(xut: XeetUnittest, tmp_path: Path):
    pid_file = tmp_path / "pid"
    #  The command ends on SIGTERM, and its child doesn't
    cmd = ("trap 'exit 0' TERM; (trap '' TERM; exec sleep 300) & "
           "echo $! > {pid}.tmp; mv {pid}.tmp {pid}; wait")
    xut.add_test(TEST0, run=[_step(pid_file, cmd, stop_process_wait=0.5)], save=True)
    run_res, elapsed = _run_interrupted(xut, pid_file)
    assert run_res.test_result(TEST0, 0, 0).status == _STOPPED
    assert not _alive(_read_pid(pid_file))
    assert elapsed < _WAIT


def test_children_of_a_finished_step_are_left_alone(xut: XeetUnittest, tmp_path: Path):
    #  Only a stopped step takes its group down, as a fixture may start a daemon that outlives it
    pid_file = tmp_path / "pid"
    xut.add_test(TEST0, run=[_step(pid_file, _START_CHILD)], save=True)
    res = xut.run_test(TEST0)
    pid = _read_pid(pid_file)
    try:
        assert res.status == PASSED_TEST_STTS
        assert _alive(pid)
    finally:
        os.kill(pid, signal.SIGKILL)
