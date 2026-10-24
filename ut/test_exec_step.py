from ut import *
from ut import ut_exec_defs
from ut.ut_exec_defs import *
from xeet.core import XeetSettings, TestsCriteria
from xeet.core.api import XeetRunSettings, run_tests
from xeet.steps.exec_step import ExecStepModel, _OutputBehavior, ExecStepResult
from xeet.core.result import TestStatus, TestPrimaryStatus, TestSecondaryStatus, TestResult
from pathlib import Path
import signal
import tempfile
import os
import json


def test_simple_exec(xut: XeetUnittest):
    true_cmd_desc = gen_exec_step_desc(cmd=TRUE_CMD)
    false_cmd_desc = gen_exec_step_desc(cmd=FALSE_CMD)
    bad_cmd_desc = gen_exec_step_desc(cmd=BAD_CMD)

    xut.add_test(TEST0, run=[true_cmd_desc], reset=True)
    xut.add_test(TEST1, run=[false_cmd_desc])
    xut.add_test(TEST2, run=[bad_cmd_desc], save=True)

    step_res = ExecStepResult(rc=0, rc_ok=True, completed=True)
    expected = gen_test_result(status=PASSED_TEST_STTS, main_results=[step_res])
    xut.run_compare_test(TEST0, expected)

    step_res = ExecStepResult(rc=1, rc_ok=False, completed=True, failed=True)
    expected = xut.gen_test_res(TEST1, status=FAILED_TEST_STTS, main_results=[step_res])
    xut.run_compare_test(TEST1, expected)

    step_res = ExecStepResult(rc=None, os_error=OSError(), completed=False)
    status = TestStatus(TestPrimaryStatus.NotRun, TestSecondaryStatus.TestErr)
    expected = gen_test_result(status=status, main_results=[step_res])
    xut.run_compare_test(TEST2, expected)


def test_var_expansions(xut: XeetUnittest):
    xut.add_var("number", 1, reset=True)
    xut.add_var("dict", {"key": "value"})

    step_desc = gen_exec_step_desc(cmd=ref_str("number"))
    xut.add_test(TEST0, run=[step_desc])

    step_desc = gen_exec_step_desc(cmd=TRUE_CMD, cwd=ref_str("number"))
    xut.add_test(TEST1, run=[step_desc])

    step_desc = gen_exec_step_desc(cmd=gen_showenv_cmd("key"), env=ref_str("number"),
                                   expected_stdout="value\n")
    xut.add_test(TEST2, run=[step_desc])

    step_desc = gen_exec_step_desc(cmd=gen_showenv_cmd("key"), env=ref_str("dict"),
                                   expected_stdout="value\n")
    xut.add_test(TEST3, run=[step_desc], save=True)

    init_err_status = TestStatus(TestPrimaryStatus.NotRun, TestSecondaryStatus.InitErr)

    # For fail on setup tests, and empty result, as the variable is not expanded and no result
    # is created for the step.
    # expected = TestResult(status=init_err_status, run_res=PhaseResult())
    run_res = xut.run_tests(names={TEST0, TEST1, TEST2})
    for test in [TEST0, TEST1, TEST2]:
        expected = xut.gen_test_res(test, status=init_err_status)
        res = run_res.test_result(test, 0, 0)
        assert_test_results_equal(res, expected)

    expected = xut.gen_test_res(TEST3, status=PASSED_TEST_STTS,
                                main_results=[GOOD_EXEC_STEP_RES])
    assert_test_results_equal(xut.run_test(TEST3), expected)


def test_allowed_rc(xut: XeetUnittest):
    rc_10_cmd = gen_rc_cmd(10)

    step_desc = gen_exec_step_desc(cmd=rc_10_cmd, allowed_rc=[10])
    xut.add_test(TEST0, run=[step_desc], reset=True)

    step_desc = gen_exec_step_desc(cmd=rc_10_cmd, allowed_rc=[10, 100])
    xut.add_test(TEST1, run=[step_desc])

    step_desc = gen_exec_step_desc(cmd=rc_10_cmd, allowed_rc=[11, 100])
    xut.add_test(TEST2, run=[step_desc])

    step_desc = gen_exec_step_desc(cmd=RAND_RC_CMD, allowed_rc="*")
    xut.add_test(TEST3, run=[step_desc], save=True)

    expected_step_res = ExecStepResult(rc=10, rc_ok=True, completed=True)
    expected = xut.gen_test_res(TEST0, status=PASSED_TEST_STTS,
                                main_results=[expected_step_res])
    assert_test_results_equal(xut.run_test(TEST0), expected)
    xut.update_test_res_test(expected, TEST1)
    assert_test_results_equal(xut.run_test(TEST1), expected)

    expected_step_res = ExecStepResult(rc=10, rc_ok=False, completed=True, failed=True)
    expected = xut.gen_test_res(TEST2, status=FAILED_TEST_STTS,
                                main_results=[expected_step_res])
    assert_test_results_equal(xut.run_test(TEST2), expected)

    expected = xut.gen_test_res(TEST3, status=PASSED_TEST_STTS,
                                main_results=[GOOD_EXEC_STEP_RES])
    for _ in range(5):
        assert_test_results_equal(xut.run_test(TEST3), expected)


_NOT_RUN_STTS = TestStatus(TestPrimaryStatus.NotRun, TestSecondaryStatus.TestErr)
_INIT_ERR_STTS = TestStatus(TestPrimaryStatus.NotRun, TestSecondaryStatus.InitErr)


def _run_rc_step(xut: XeetUnittest, cmd: str, **kwargs) -> TestResult:
    xut.add_test(TEST0, run=[gen_exec_step_desc(cmd=cmd, **kwargs)], reset=True, save=True)
    return xut.run_test(TEST0)


def test_not_run_rcs(xut: XeetUnittest):
    #  A return code of the list means that the step wasn't run, and not that it failed
    res = _run_rc_step(xut, gen_rc_cmd(2), not_run_rcs=[2, 3])
    assert res.status == _NOT_RUN_STTS
    step_res = res.main_res.steps_results[0]
    assert not step_res.completed and not step_res.failed
    assert step_res.rc == 2 and not step_res.rc_ok  # type: ignore
    assert "return code 2 is one of the not run return codes (2,3)" in step_res.errmsg

    #  The other return codes are as they were
    assert _run_rc_step(xut, gen_rc_cmd(1), not_run_rcs=[2]).status == FAILED_TEST_STTS
    assert _run_rc_step(xut, gen_rc_cmd(0), not_run_rcs=[2]).status == PASSED_TEST_STTS
    assert _run_rc_step(xut, gen_rc_cmd(10), allowed_rc=[10], not_run_rcs=[2]).status == \
        PASSED_TEST_STTS
    assert _run_rc_step(xut, gen_rc_cmd(2)).status == FAILED_TEST_STTS


def test_not_run_rcs_with_any_allowed_rc(xut: XeetUnittest):
    res = _run_rc_step(xut, gen_rc_cmd(3), allowed_rc="*", not_run_rcs=[3])
    assert res.status == _NOT_RUN_STTS
    assert _run_rc_step(xut, gen_rc_cmd(4), allowed_rc="*", not_run_rcs=[3]).status == \
        PASSED_TEST_STTS


def test_not_run_rcs_signal(xut: XeetUnittest):
    #  A command that was killed has a negative return code
    cmd = f'{ut_exec_defs.PYTHON_CMD} -c "import os, signal; os.kill(os.getpid(), signal.SIGKILL)"'
    assert _run_rc_step(xut, cmd).status == FAILED_TEST_STTS
    res = _run_rc_step(xut, cmd, not_run_rcs=[-9])
    assert res.status == _NOT_RUN_STTS
    assert "return code -9" in res.main_res.steps_results[0].errmsg


def test_not_run_rcs_output(xut: XeetUnittest):
    #  The tail of the output tells why, as it does for a return code that isn't allowed
    emit = ut_exec_defs.tests_utils_command("emit.py", "3", "out text".encode().hex(),
                                            "err text".encode().hex())
    res = _run_rc_step(xut, emit, not_run_rcs=[3])
    errmsg = res.main_res.steps_results[0].errmsg
    assert "output tail" in errmsg and "out text" in errmsg and "err text" in errmsg

    res = _run_rc_step(xut, emit, not_run_rcs=[3], output_behavior="split")
    errmsg = res.main_res.steps_results[0].errmsg
    assert "stdout tail" in errmsg and "out text" in errmsg
    assert "stderr tail" in errmsg and "err text" in errmsg

    res = _run_rc_step(xut, emit, allowed_rc=[0])
    assert "output tail" in res.main_res.steps_results[0].errmsg


def test_not_run_rcs_skips_the_output_verification(xut: XeetUnittest):
    res = _run_rc_step(xut, gen_rc_cmd(2), not_run_rcs=[2], expected_stdout="other\n")
    assert res.status == _NOT_RUN_STTS
    assert "differs" not in res.main_res.steps_results[0].errmsg


def test_not_run_rcs_and_allowed_rc_overlap(xut: XeetUnittest):
    res = _run_rc_step(xut, gen_rc_cmd(0), allowed_rc=[0, 1], not_run_rcs=[1, 2])
    assert res.status == _INIT_ERR_STTS
    assert "[1] can't be both allowed and not run" in res.status_reason


def test_not_run_rcs_of_a_checking_step(xut: XeetUnittest):
    #  A step that checks the output of the one before it, like grep and diff do: 0 means that the
    #  output is right, 1 that it isn't, and 2 that the checker itself failed
    def _run_with_checker(rc: int) -> TestResult:
        steps = [gen_exec_step_desc(cmd=gen_echo_cmd("output")),
                 gen_exec_step_desc(cmd=gen_rc_cmd(rc), not_run_rcs=[2])]
        xut.add_test(TEST0, run=steps, reset=True, save=True)
        return xut.run_test(TEST0)

    assert _run_with_checker(0).status == PASSED_TEST_STTS
    res = _run_with_checker(1)
    assert res.status == FAILED_TEST_STTS
    assert "return code 1 not in allowed return codes" in res.main_res.steps_results[1].errmsg
    res = _run_with_checker(2)
    assert res.status == _NOT_RUN_STTS
    assert len(res.main_res.steps_results) == 2


def test_not_run_rcs_details(xut: XeetUnittest):
    step_desc = gen_exec_step_desc(cmd=TRUE_CMD, not_run_rcs=[2, 3])
    xut.add_test(TEST0, run=[step_desc], reset=True, save=True)
    details = xut.get_test(TEST0).main_phase.steps[0].details(full=False, printable=True)
    assert details["Not run return codes"] == "2, 3"


def test_cwd(xut: XeetUnittest):
    cwd = tempfile.gettempdir()
    step_desc = gen_exec_step_desc(cmd=PWD_CMD, cwd=cwd, expected_stdout=f"{cwd}\n")
    xut.add_test(TEST0, run=[step_desc], reset=True, save=True)

    expected = xut.gen_test_res(TEST0, status=PASSED_TEST_STTS,
                                main_results=[GOOD_EXEC_STEP_RES])
    assert_test_results_equal(xut.run_test(TEST0), expected)


def test_timeout(xut: XeetUnittest):
    timeout = 0.5
    step_desc = gen_exec_step_desc(cmd=gen_sleep_cmd(1), timeout=timeout)  # 1 second sleep
    xut.add_test(TEST0, run=[step_desc], reset=True, save=True)

    #  The step is asked to stop first, so it ends by the signal, which its return code tells
    expected_step_res = ExecStepResult(completed=False, timeout_period=True, rc=-signal.SIGTERM)
    status = TestStatus(TestPrimaryStatus.Failed, TestSecondaryStatus.Timeout)
    expected = xut.gen_test_res(TEST0, status=status, main_results=[expected_step_res])
    res = xut.run_test(TEST0)
    assert_test_results_equal(res, expected)
    assert res.status_reason == f"Run step #0 timed out after {timeout:g}s"
    assert res.duration >= timeout
    assert res.main_res.duration >= timeout
    assert res.main_res.steps_results[0].duration >= timeout


def test_use_os_env_default(xut: XeetUnittest, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("OS_TEST_ENV", "os test")
    cmd = f"{SHOWENV_CMD} OS_TEST_ENV"

    #  The setting makes the OS environment the default of the steps
    step_desc = gen_exec_step_desc(cmd=cmd, expected_stdout="os test\n")
    xut.add_test(TEST0, run=[step_desc], reset=True)
    xut.add_setting("exec_step", {"use_os_env": True})

    step_desc = gen_exec_step_desc(cmd=cmd, use_os_env=True, expected_stdout="os test\n")
    xut.add_test(TEST1, run=[step_desc])

    #  A step that sets use_os_env, also to false, uses its own value
    step_desc = gen_exec_step_desc(cmd=cmd, use_os_env=False, expected_stdout="\n")
    xut.add_test(TEST2, run=[step_desc])

    xut.add_setting("common_steps", {"no_os_env": gen_exec_step_desc(use_os_env=False)})
    step_desc = gen_exec_step_desc(base="settings.common_steps.no_os_env", cmd=cmd,
                                   expected_stdout="\n")
    xut.add_test(TEST3, run=[step_desc], save=True)

    expected = gen_test_result(status=PASSED_TEST_STTS, main_results=[GOOD_EXEC_STEP_RES])
    for test in [TEST0, TEST1, TEST2, TEST3]:
        xut.run_compare_test(test, expected)


def test_env(xut: XeetUnittest):
    step_desc = gen_exec_step_desc(cmd=f"{SHOWENV_CMD} TEST_ENV", env={"TEST_ENV": "test"},
                                   expected_stdout="test\n")
    xut.add_test(TEST0, run=[step_desc], reset=True)

    step_desc = gen_exec_step_desc(cmd=f"{SHOWENV_CMD} NOSUCHVAR", expected_stdout="\n")
    xut.add_test(TEST1, run=[step_desc])

    os.environ["OS_TEST_ENV"] = "os test"
    step_desc = gen_exec_step_desc(cmd=f"{SHOWENV_CMD} OS_TEST_ENV", use_os_env=True,
                                   expected_stdout="os test\n")
    xut.add_test(TEST2, run=[step_desc])

    step_desc = gen_exec_step_desc(cmd=f"{SHOWENV_CMD} OS_TEST_ENV", use_os_env=False,
                                   expected_stdout="\n")
    xut.add_test(TEST3, run=[step_desc], save=True)

    expected = xut.gen_test_res(TEST0, status=PASSED_TEST_STTS,
                                main_results=[GOOD_EXEC_STEP_RES])
    expected = gen_test_result(status=PASSED_TEST_STTS, main_results=[GOOD_EXEC_STEP_RES])
    for test in [TEST0, TEST1, TEST2, TEST3]:
        xut.run_compare_test(test, expected)

    with tempfile.NamedTemporaryFile(mode='w', delete=False) as f:
        env_vars = {"var0": "val0", "var1": "val1"}
        f.write(json.dumps(env_vars))
    env_file_path = f.name
    step_desc = gen_exec_step_desc(cmd=f"{SHOWENV_CMD} var0", env_file=env_file_path,
                                   expected_stdout="val0\n")
    xut.add_test(TEST0, run=[step_desc], reset=True)

    step_desc = gen_exec_step_desc(cmd=f"{SHOWENV_CMD} var1", env_file=env_file_path,
                                   expected_stdout="val1\n")
    xut.add_test(TEST1, run=[step_desc])

    step_desc = gen_exec_step_desc(cmd=f"{SHOWENV_CMD} var2", env_file=env_file_path,
                                   expected_stdout="\n")
    xut.add_test(TEST2, run=[step_desc], save=True)

    for test in [TEST0, TEST1, TEST2]:
        xut.run_compare_test(test, expected)

    os.remove(env_file_path)


@pytest.mark.parametrize("content, err", [
    ('{"PORT": 5005}', "the value of 'PORT' must be a string, not a number"),
    ('{"RATIO": 0.5}', "the value of 'RATIO' must be a string, not a number"),
    ('{"DEBUG": true}', "the value of 'DEBUG' must be a string, not a boolean"),
    ('{"PORT": null}', "the value of 'PORT' must be a string, not null"),
    ('{"PORTS": [1, 2]}', "the value of 'PORTS' must be a string, not an array"),
    ('{"DB": {"port": "1"}}', "the value of 'DB' must be a string, not an object"),
    ('["PORT", "5005"]', "expected a JSON object of names and string values, not an array"),
    ('{"PORT": "5005",}', "invalid JSON - "),
    ('{"A=B": "1"}', "invalid variable name 'A=B'"),
    ('{"": "1"}', "invalid variable name ''"),
    ('{"PORT": "50\\u000005"}', "the value of 'PORT' contains a null character"),
])
def test_env_file_errors(xut: XeetUnittest, tmp_path, content: str, err: str):
    env_file = tmp_path / "env.json"
    env_file.write_text(content)
    step_desc = gen_exec_step_desc(cmd=f"{SHOWENV_CMD} PORT", env_file=str(env_file))
    xut.add_test(TEST0, run=[step_desc], reset=True, save=True)

    res = xut.run_test(TEST0)
    assert res.status.primary == TestPrimaryStatus.NotRun
    errmsg = res.main_res.steps_results[0].errmsg
    assert errmsg.startswith(f"Error reading env file: '{env_file}': ")
    assert err in errmsg


def test_required_env_var(xut: XeetUnittest, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("XEET_UT_SET", "set value")
    monkeypatch.delenv("XEET_UT_UNSET", raising=False)
    showenv_cmd = gen_showenv_cmd("key")

    step_desc = gen_exec_step_desc(cmd=showenv_cmd, env={"key": "{$XEET_UT_SET:r}"},
                                   expected_stdout="set value\n")
    xut.add_test(TEST0, run=[step_desc], reset=True)

    step_desc = gen_exec_step_desc(cmd=showenv_cmd, env={"key": "{$XEET_UT_UNSET:r}"})
    xut.add_test(TEST1, run=[step_desc])

    #  Not required, so the step gets an empty value
    step_desc = gen_exec_step_desc(cmd=showenv_cmd, env={"key": "{$XEET_UT_UNSET}"},
                                   expected_stdout="\n")
    xut.add_test(TEST2, run=[step_desc])

    #  A variable with a required reference only fails the tests that use it
    xut.add_var("required", "{$XEET_UT_UNSET:r}")
    step_desc = gen_exec_step_desc(cmd=showenv_cmd, env={"key": "{required}"})
    xut.add_test(TEST3, run=[step_desc])
    step_desc = gen_exec_step_desc(cmd=showenv_cmd, env={"key": "unrelated"},
                                   expected_stdout="unrelated\n")
    xut.add_test(TEST4, run=[step_desc], save=True)

    run_res = xut.run_tests(names={TEST0, TEST1, TEST2, TEST3, TEST4})
    for test in [TEST0, TEST2, TEST4]:
        expected = xut.gen_test_res(test, status=PASSED_TEST_STTS,
                                    main_results=[GOOD_EXEC_STEP_RES])
        assert_test_results_equal(run_res.test_result(test, 0, 0), expected)

    init_err_status = TestStatus(TestPrimaryStatus.NotRun, TestSecondaryStatus.InitErr)
    for test in [TEST1, TEST3]:
        res = run_res.test_result(test, 0, 0)
        assert_test_results_equal(res, xut.gen_test_res(test, status=init_err_status))
        assert "Required environment variable 'XEET_UT_UNSET' is not set" in res.status_reason


def test_shell_usage(xut: XeetUnittest):
    cmd = f"{ECHOCMD} --no-newline 1; {ECHOCMD} --no-newline 2"
    step_desc = gen_exec_step_desc(cmd=cmd, use_shell=True, expected_stdout="12")
    xut.add_test(TEST0, run=[step_desc], reset=True, save=True)

    step_desc = gen_exec_step_desc(cmd=cmd, use_shell=False,
                                   expected_stdout=f"1; {ECHOCMD} --no-newline 2")
    xut.add_test(TEST1, run=[step_desc], save=True)

    expected = gen_test_result(status=PASSED_TEST_STTS, main_results=[GOOD_EXEC_STEP_RES])
    xut.run_compare_test(TEST0, expected)
    xut.run_compare_test(TEST1, expected)


def test_output_behavior(xut: XeetUnittest):
    cmd = f"{OUTPUT_CMD} --stdout O --stderr E --stdout O --stderr E"
    step_desc = gen_exec_step_desc(cmd=cmd, expected_stdout="OEOE")
    xut.add_test(TEST0, run=[step_desc])

    step_desc = gen_exec_step_desc(cmd=cmd, expected_stdout="OEOE",
                                   output_behavior=str(_OutputBehavior.Unify))
    xut.add_test(TEST1, run=[step_desc])

    step_desc = gen_exec_step_desc(cmd=cmd, expected_stdout="OO", expected_stderr="EE",
                                   output_behavior=str(_OutputBehavior.Split))
    xut.add_test(TEST2, run=[step_desc])

    step_desc = gen_exec_step_desc(cmd=cmd, expected_stderr="EE",
                                   output_behavior=str(_OutputBehavior.Split))
    xut.add_test(TEST3, run=[step_desc])
    step_desc = gen_exec_step_desc(cmd=cmd, expected_stdout="OO",
                                   output_behavior=str(_OutputBehavior.Split))
    xut.add_test(TEST4, run=[step_desc])

    step_desc = gen_exec_step_desc(cmd=cmd, expected_stdout="O",
                                   output_behavior=str(_OutputBehavior.Split))
    xut.add_test(TEST5, run=[step_desc])

    step_desc = gen_exec_step_desc(cmd=cmd, expected_stderr="E",
                                   output_behavior=str(_OutputBehavior.Split))
    xut.add_test(TEST6, run=[step_desc], save=True)

    expected = xut.gen_test_res(TEST0, status=PASSED_TEST_STTS,
                                main_results=[GOOD_EXEC_STEP_RES])
    assert_test_results_equal(xut.run_test(TEST0), expected)
    xut.update_test_res_test(expected, TEST1)
    assert_test_results_equal(xut.run_test(TEST1), expected)

    expected_step_res = ExecStepResult(rc=0, rc_ok=True, completed=True,
                                       output_behavior=_OutputBehavior.Split)
    expected = gen_test_result(status=PASSED_TEST_STTS, main_results=[expected_step_res])
    for test in [TEST2, TEST3, TEST4]:
        xut.run_compare_test(test, expected)

    expected_step_res = ExecStepResult(rc=0, rc_ok=True, completed=True, failed=True,
                                       output_behavior=_OutputBehavior.Split, stdout_diff="yes")
    expected = gen_test_result(status=FAILED_TEST_STTS, main_results=[expected_step_res])
    xut.run_compare_test(TEST5, expected)
    expected_step_res = ExecStepResult(rc=0, rc_ok=True, completed=True, failed=True,
                                       output_behavior=_OutputBehavior.Split, stderr_diff="yes")
    expected.main_res.steps_results[0] = expected_step_res
    xut.run_compare_test(TEST6, expected)


def test_unified_expected_stderr(xut: XeetUnittest):
    cmd = f"{OUTPUT_CMD} --stderr E"
    step_desc = gen_exec_step_desc(cmd=cmd, expected_stderr="E")
    xut.add_test(TEST0, run=[step_desc], reset=True)

    step_desc = gen_exec_step_desc(cmd=cmd, expected_stderr="")
    xut.add_test(TEST1, run=[step_desc])

    step_desc = gen_exec_step_desc(cmd=cmd, expected_stderr_file="stderr.txt",
                                   output_behavior=str(_OutputBehavior.Unify))
    xut.add_test(TEST2, run=[step_desc], save=True)

    init_err_status = TestStatus(TestPrimaryStatus.NotRun, TestSecondaryStatus.InitErr)
    for test in [TEST0, TEST1, TEST2]:
        expected = xut.gen_test_res(test, status=init_err_status)
        assert_test_results_equal(xut.run_test(test), expected)


def test_exec_model_inheritance(xut: XeetUnittest):
    dflt_cmd = "cmd"
    dflt_stdout = "stdout"
    dflt_stderr = "stderr"
    dflt_shell_path = "/bin/sh"
    dflt_timeout = 0.5
    dflt_cwd = tempfile.gettempdir()
    dflt_allowed_rc = [1]

    def validate_model(test_name: str,
                       cmd: str = dflt_cmd,
                       cwd: str = dflt_cwd,
                       stdout: str = dflt_stdout,
                       stderr: str = dflt_stderr,
                       shell_path: str = dflt_shell_path,
                       timeout: float = dflt_timeout,
                       use_shell: bool = True,
                       allowed_rc: list[int] = dflt_allowed_rc
                       ) -> None:

        model = xut.get_test(test_name).main_phase.steps[0].model
        assert isinstance(model, ExecStepModel)
        assert model.cmd == cmd
        assert model.cwd == cwd
        assert model.expected_stdout == stdout
        assert model.expected_stderr == stderr
        assert model.shell_path == shell_path
        assert model.timeout == timeout
        assert model.use_shell == use_shell
        assert model.allowed_rc == allowed_rc

    base_step_desc = gen_exec_step_desc(cmd=dflt_cmd,
                                        cwd=dflt_cwd,
                                        expected_stdout=dflt_stdout,
                                        expected_stderr=dflt_stderr,
                                        timeout=dflt_timeout,
                                        use_shell=True,
                                        shell_path=dflt_shell_path,
                                        use_os_env=True,
                                        allowed_rc=dflt_allowed_rc)
    xut.add_setting("base_step", base_step_desc, reset=True)

    step_desc = gen_exec_step_desc(base="settings.base_step", cmd="other_cmd", cwd="")
    xut.add_test(TEST0, run=[step_desc])

    step_desc = gen_exec_step_desc(base="settings.base_step", expected_stdout="other_stdout",
                                   expected_stderr="other_stderr")
    xut.add_test(TEST1, run=[step_desc], save=True)

    step_desc = gen_exec_step_desc(base="settings.base_step", allowed_rc=[0, 2, 5],
                                   use_shell=False, timeout=1, shell_path="/bin/bash")
    xut.add_test(TEST2, run=[step_desc], save=True)

    validate_model(TEST0, cmd="other_cmd", cwd="")
    validate_model(TEST1, stdout="other_stdout", stderr="other_stderr")


def test_env_inheritance(xut: XeetUnittest):
    base_env = {"VAR0": "base0", "VAR1": "base1"}
    xut.add_var("base_env", base_env, reset=True)
    xut.add_setting("base_step", gen_exec_step_desc(env=base_env))
    xut.add_setting("merge_step", gen_exec_step_desc(env=base_env, env_inheritance="merge"))
    xut.add_setting("ref_step", gen_exec_step_desc(env=ref_str("base_env")))
    xut.add_setting("child_step", gen_exec_step_desc(base="settings.base_step",
                                                     env={"VAR2": "child2"},
                                                     env_inheritance="merge"))

    def _step(base: str, var: str, value: str, **kwargs) -> dict:
        return gen_exec_step_desc(base=f"settings.{base}", cmd=gen_showenv_cmd(var),
                                  expected_stdout=f"{value}\n", **kwargs)

    child_env = {"VAR1": "child1"}
    #  Default replaces the base environment
    xut.add_test(TEST0, run=[_step("base_step", "VAR0", "", env=child_env),
                             _step("base_step", "VAR1", "child1", env=child_env)])
    #  Explicit merge, child values win on conflicts
    xut.add_test(TEST1, run=[_step("base_step", "VAR0", "base0", env=child_env,
                                   env_inheritance="merge"),
                             _step("base_step", "VAR1", "child1", env=child_env,
                                   env_inheritance="merge")])
    #  Merge mode inherited from the base step
    xut.add_test(TEST2, run=[_step("merge_step", "VAR0", "base0", env=child_env),
                             _step("merge_step", "VAR1", "child1", env=child_env)])
    #  Base environment given as a reference
    xut.add_test(TEST3, run=[_step("ref_step", "VAR0", "base0", env=child_env,
                                   env_inheritance="merge")])
    #  Merge through a chain of base steps
    xut.add_test(TEST4, run=[_step("child_step", "VAR0", "base0", env=child_env),
                             _step("child_step", "VAR1", "child1", env=child_env),
                             _step("child_step", "VAR2", "child2", env=child_env)])
    #  Explicit replace overrides an inherited merge mode
    xut.add_test(TEST5, run=[_step("merge_step", "VAR0", "", env=child_env,
                                   env_inheritance="replace")], save=True)

    for test in [TEST0, TEST1, TEST2, TEST3, TEST4, TEST5]:
        steps_count = len(xut.get_test(test).main_phase.steps)
        step_results = [ExecStepResult(rc=0, rc_ok=True, completed=True)
                        for _ in range(steps_count)]
        expected = gen_test_result(status=PASSED_TEST_STTS, main_results=step_results)
        xut.run_compare_test(test, expected)


def test_output_filter(xut: XeetUnittest):
    filters: list[dict] = [
        {"from_str": "a", "to_str": "b"},
    ]
    cmd = gen_echo_cmd("--no-newline abcdef")
    step_desc = gen_exec_step_desc(cmd=cmd, expected_stdout="bbcdef", output_filters=filters)
    expected = gen_test_result(status=PASSED_TEST_STTS, main_results=[GOOD_EXEC_STEP_RES])
    xut.add_test(TEST0, run=[step_desc], reset=True, save=True)
    xut.run_compare_test(TEST0, expected)

    #  escpe the curly brace, so it won't be interpreted as a xeet variable
    filters.append({"from_str": "[bc]\\{3}", "to_str": "***", "regex": True})
    step_desc = gen_exec_step_desc(cmd=cmd, expected_stdout="***def", output_filters=filters)
    xut.add_test(TEST0, run=[step_desc], reset=True, save=True)
    xut.run_compare_test(TEST0, expected)


def test_bad_command_quoting(xut: XeetUnittest):
    res = _run_rc_step(xut, 'echo "not closed')
    assert res.status == _NOT_RUN_STTS
    step_res = res.main_res.steps_results[0]
    assert not step_res.completed
    assert step_res.errmsg == "Error splitting command: No closing quotation"


def test_default_shell_path(xut: XeetUnittest, tmp_path: Path):
    def shell(name: str) -> str:
        path = tmp_path / name
        path.write_text(f'#!/bin/sh\necho {name} "$@"\n')
        path.chmod(0o755)
        return str(path)

    xut.add_setting("exec_step", {"default_shell_path": shell("default_shell")})
    step = gen_exec_step_desc(cmd="the command", use_shell=True,
                              expected_stdout="default_shell -c the command\n")
    xut.add_test(TEST0, run=[step])
    step = gen_exec_step_desc(cmd="the command", use_shell=True, shell_path=shell("own_shell"),
                              expected_stdout="own_shell -c the command\n")
    xut.add_test(TEST1, run=[step])
    #  no shell is used
    step = gen_exec_step_desc(cmd=gen_echo_cmd("direct"), expected_stdout="direct\n")
    xut.add_test(TEST2, run=[step], save=True)

    for res in xut.run_tests_list([TEST0, TEST1, TEST2]):
        assert res.status == PASSED_TEST_STTS, res.error_summary()

    xut.add_setting("exec_step", {"default_shell_path": str(tmp_path / "no_such_shell")},
                    save=True)
    res = xut.run_test(TEST0)
    assert res.status == _NOT_RUN_STTS
    assert res.main_res.steps_results[0].os_error  # type: ignore


@pytest.mark.parametrize("stream, behavior", [
    ("stdout", _OutputBehavior.Unify),
    ("stdout", _OutputBehavior.Split),
    ("stderr", _OutputBehavior.Split),
])
def test_expected_output_file(xut: XeetUnittest, tmp_path: Path, stream: str,
                              behavior: _OutputBehavior):
    (tmp_path / "good").write_text("out\n")
    (tmp_path / "bad").write_text("something else\n")
    cmd = f"{OUTPUT_CMD} --{stream} 'out\n'"

    def step(file_name: str) -> dict:
        return gen_exec_step_desc(cmd=cmd, output_behavior=str(behavior),
                                  **{f"expected_{stream}_file": "{dir}/" + file_name})

    xut.add_var("dir", str(tmp_path))
    xut.add_test(TEST0, run=[step("good")])
    xut.add_test(TEST1, run=[step("bad")])
    xut.add_test(TEST2, run=[step("missing")], save=True)
    passed, failed, incomplete = xut.run_tests_list([TEST0, TEST1, TEST2])

    assert passed.status == PASSED_TEST_STTS, passed.error_summary()
    assert failed.status == FAILED_TEST_STTS
    step_res = failed.main_res.steps_results[0]
    assert step_res.errmsg.startswith(f"{stream} differs from expected")
    assert "-something else" in step_res.errmsg and "+out" in step_res.errmsg
    assert incomplete.status == _NOT_RUN_STTS
    assert "Error verifying result" in incomplete.main_res.steps_results[0].errmsg


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
def test_expected_output_and_file(xut: XeetUnittest, stream: str):
    step = gen_exec_step_desc(cmd=TRUE_CMD, output_behavior=str(_OutputBehavior.Split),
                              **{f"expected_{stream}": "x", f"expected_{stream}_file": "x"})
    xut.add_test(TEST0, run=[step], save=True)
    error = f"Only one of 'expected_{stream}' and 'expected_{stream}_file' can be set"
    assert error in xut.get_test(TEST0).error
    assert xut.run_test(TEST0).status == _INIT_ERR_STTS


@pytest.mark.parametrize("iterations, debug", [(1, False), (2, True)])
def test_run_system_variables(xut: XeetUnittest, iterations: int, debug: bool):
    cmd = (f"{ECHOCMD} --no-newline {{XEET_ITERATIONS}} {{XEET_DEBUG}} {{XEET_STEP_OUT_DIR}} "
           "{XEET_EXPECTED_DIR}")
    step = gen_exec_step_desc(cmd=cmd)
    xut.add_test(TEST0, pre_run=[step], run=[step, step], post_run=[step], save=True)
    run_settings = XeetRunSettings(criteria=TestsCriteria(), iterations=iterations, debug=debug)
    run_res = run_tests(XeetSettings(file_path=xut.file_path), run_settings)

    root = os.path.dirname(xut.file_path)
    for i in range(iterations):
        res = run_res.test_result(TEST0, i, 0)
        assert res.status == PASSED_TEST_STTS, res.error_summary()
        out_dir = f"{root}/xeet.out" + (f"/i{i}" if iterations > 1 else "")
        steps = [*res.pre_run_res.steps_results, *res.main_res.steps_results,
                 *res.post_run_res.steps_results]
        for step_res, step_dir in zip(steps, ["pre0", "stp0", "stp1", "pst0"], strict=True):
            with open(step_res.stdout_file) as f:  # type: ignore
                assert f.read() == (f"{iterations} {int(debug)} {out_dir}/{TEST0}/{step_dir} "
                                    f"{root}/xeet.expected")
