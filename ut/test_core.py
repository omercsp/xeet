from ut import *
from ut.ut_dummy_defs import *
from ut.ut_exec_defs import gen_exec_step_desc, gen_sleep_cmd
from xeet import XeetException
from xeet.cli import show_test_info, _console_width
from xeet.core.result import (StepResult, TestResult, PhaseResult, TestStatus, TestPrimaryStatus,
                              TestSecondaryStatus)
from xeet.core.test import StepsInheritType, TestModel
from xeet.steps.dummy_step import DummyStepModel
from xeet.core import TestsCriteria
from timeit import default_timer as timer
import os
import sys
import yaml


def test_doc_inheritance(xut: XeetUnittest) -> None:
    xut.add_test(TEST0, short_desc="text", long_desc="text", reset=True)
    xut.add_test(TEST1, base=TEST0, save=True)
    x = xut.get_test(TEST1)
    assert x.model.base == TEST0
    assert x.model.short_desc == ""
    assert x.model.long_desc == ""


def test_step(xut: XeetUnittest):
    xut.add_var("var0", 5)
    xut.add_var("var1", 6)
    step_desc0 = gen_dummy_step_desc(dummy_val0="test")
    step_desc1 = gen_dummy_step_desc(dummy_val0="{var0}", dummy_val1=ref_str("var1"))
    expected_step_res0 = gen_dummy_step_result(step_desc0)
    expected_step_res1 = gen_dummy_step_result({"dummy_val0": "5", "dummy_val1": 6})
    xut.add_test(TEST0, run=[step_desc0, step_desc1], save=True)

    expected_test_steps_results = PhaseResult(
        steps_results=[expected_step_res0, expected_step_res1])
    expected = TestResult(status=PASSED_TEST_STTS, main_res=expected_test_steps_results)
    expected = gen_test_result(status=PASSED_TEST_STTS,
                               main_results=[expected_step_res0, expected_step_res1])
    xut.run_compare_test(TEST0, expected)


def test_step_model_inheritance(xut: XeetUnittest):
    save_steps_path = "settings.my_steps"
    xut.add_setting("my_steps", {
        "base_step0": gen_dummy_step_desc(dummy_val0="test"),
        "base_step1": gen_dummy_step_desc(base=f"{save_steps_path}.base_step0"),
        "base_step2": gen_dummy_step_desc(base=f"{save_steps_path}.base_step1",
                                          dummy_val0="other_from_base")
    }, reset=True)
    #  config = read_config_file(xut.main_config_wrapper.file_path)
    xut.add_test(TEST0, run=[
        gen_dummy_step_desc(base=f"{save_steps_path}.base_step0"),
        gen_dummy_step_desc(base=f"{save_steps_path}.base_step1"),
        gen_dummy_step_desc(base="settings.my_steps.base_step2")])
    xut.add_test(TEST1, run=[gen_dummy_step_desc(base=f"no.such.setting")])
    xut.add_test(TEST2, run=[gen_dummy_step_desc(base=f"tests[0].run[2]")], save=True)
    xut.add_test(TEST3,
                 run=[gen_dummy_step_desc(base=f"tests[?(@.name == '{TEST2}')].run[0]")],
                 save=True)

    model = xut.get_test(TEST0).main_phase.steps[0].model
    assert isinstance(model, DummyStepModel)
    assert model.step_type == "dummy"
    assert model.dummy_val0 == "test"

    test = xut.get_test(TEST1)
    assert test.error != ""

    model = xut.get_test(TEST2).main_phase.steps[0].model
    assert isinstance(model, DummyStepModel)
    assert model.step_type == "dummy"
    assert model.dummy_val0 == "other_from_base"

    model = xut.get_test(TEST3).main_phase.steps[0].model
    assert isinstance(model, DummyStepModel)
    assert model.step_type == "dummy"
    assert model.dummy_val0 == "other_from_base"


def test_step_base_loop(xut: XeetUnittest):
    steps_path = "settings.my_steps"
    xut.add_setting("my_steps", {
        "self_based": gen_dummy_step_desc(base=f"{steps_path}.self_based"),
        "step0": gen_dummy_step_desc(base=f"{steps_path}.step1"),
        "step1": gen_dummy_step_desc(base=f"{steps_path}.step2"),
        "step2": gen_dummy_step_desc(base=f"{steps_path}.step0"),
    }, reset=True)
    xut.add_test(TEST0, run=[gen_dummy_step_desc(base=f"{steps_path}.self_based")])
    xut.add_test(TEST1, run=[gen_dummy_step_desc(base=f"{steps_path}.step0")], save=True)

    for name in (TEST0, TEST1):
        assert "Base step loop detected" in xut.get_test(name).error
        res = xut.run_test(name)
        assert res.status.primary == TestPrimaryStatus.NotRun
        assert res.status.secondary == TestSecondaryStatus.InitErr


def test_bad_test_desc(xut: XeetUnittest):
    xut.add_test(TEST0, bad_setting="text", long_desc="text")
    xut.add_test(TEST1, long_desc="text", variables={"ba d": "value"})
    xut.add_test("bad name", run=[DUMMY_OK_STEP_DESC], save=True)
    results = xut.run_tests_list(names=[TEST0, TEST1, "bad name"])
    assert len(results) == 3
    for r in results:
        assert r.status.primary == TestPrimaryStatus.NotRun
        assert r.status.secondary == TestSecondaryStatus.InitErr


def test_simple_test(xut: XeetUnittest):
    xut.add_test(TEST0, run=[DUMMY_OK_STEP_DESC])
    xut.add_test(TEST1, run=[DUMMY_FAILING_STEP_DESC])
    xut.add_test(TEST2, run=[DUMMY_INCOMPLETED_STEP_DESC], save=True)

    expected = gen_test_result(status=PASSED_TEST_STTS, main_results=[DUMMY_OK_STEP_RES])
    xut.run_compare_test(TEST0, expected)

    expected.main_res.steps_results = [DUMMY_FAILING_STEP_RES]
    expected.status = FAILED_TEST_STTS
    xut.run_compare_test(TEST1, expected)

    expected.main_res.steps_results = [DUMMY_INCOMPLETED_STEP_RES]
    expected.status = TestStatus(TestPrimaryStatus.NotRun, TestSecondaryStatus.TestErr)
    xut.run_compare_test(TEST2, expected)


def test_phases(xut: XeetUnittest):
    # To make things shorter
    ok_step = DUMMY_OK_STEP_DESC
    ok_res = DUMMY_OK_STEP_RES
    incompleted_step = DUMMY_INCOMPLETED_STEP_DESC
    incompleted_res = DUMMY_INCOMPLETED_STEP_RES
    failing_step = DUMMY_FAILING_STEP_DESC
    failing_res = DUMMY_FAILING_STEP_RES

    xut.add_test(TEST0, run=[ok_step])
    xut.add_test(TEST1, run=[ok_step, failing_step, ok_step])
    xut.add_test(TEST2, run=[ok_step, incompleted_step, ok_step], save=True)

    expected = gen_test_result(status=PASSED_TEST_STTS, main_results=[ok_res])
    xut.run_compare_test(TEST0, expected)

    expected.main_res.steps_results = [ok_res, failing_res]
    expected.status = FAILED_TEST_STTS
    xut.run_compare_test(TEST1, expected)

    expected.main_res.steps_results = [ok_res, incompleted_res]
    expected.status = TestStatus(TestPrimaryStatus.NotRun, TestSecondaryStatus.TestErr)
    xut.run_compare_test(TEST2, expected)

    ok_ok_list = [ok_step, ok_step]
    ok_ok_res_list: list[StepResult] = [ok_res, ok_res]
    ok_ok_ok_list = [ok_step, ok_step, ok_step]
    ok_ok_ok_res_list: list[StepResult] = [ok_res, ok_res, ok_res]
    ok_fail_ok_list = [ok_step, failing_step, ok_step]

    ok_fail_ok_res_list: list[StepResult] = [ok_res, failing_res, ok_res]
    ok_fail_res_list: list[StepResult] = [ok_res, failing_res]
    ok_incomplete_ok_list = [ok_step, incompleted_step, ok_step]
    ok_incomplete_ok_res_list: list[StepResult] = [ok_res, incompleted_res, ok_res]
    ok_incomplete_res_list: list[StepResult] = [ok_res, incompleted_res]
    xut.add_test(TEST0, pre_run=ok_ok_list, run=ok_ok_ok_list, post_run=ok_ok_list, reset=True)

    # The following 3 tests should all not-run due to the failing pre-run step.
    xut.add_test(TEST1, pre_run=ok_fail_ok_list, run=ok_ok_list, post_run=ok_ok_list)
    xut.add_test(TEST2, base=TEST1)
    xut.add_test(TEST3, base=TEST0, pre_run=ok_fail_ok_list, save=True)
    expected = gen_test_result(status=PASSED_TEST_STTS,
                               pre_results=dup_step_res_list(ok_ok_res_list),
                               main_results=dup_step_res_list(ok_ok_ok_res_list),
                               post_results=dup_step_res_list(ok_ok_res_list))

    xut.run_compare_test(TEST0, expected)
    expected.status = TestStatus(TestPrimaryStatus.NotRun,
                                 TestSecondaryStatus.PreTestErr)
    expected.pre_run_res.steps_results = dup_step_res_list(ok_fail_res_list)
    expected.main_res.steps_results = []
    expected.post_run_res.steps_results = dup_step_res_list(ok_ok_res_list)
    for t in (TEST1, TEST2, TEST3):
        xut.run_compare_test(t, expected)
    # Check failing run step
    xut.add_test(TEST0, pre_run=ok_ok_list, run=ok_fail_ok_list, post_run=ok_ok_list,
                 reset=True)
    xut.add_test(TEST1, base=TEST0, save=True)
    expected = gen_test_result(status=FAILED_TEST_STTS,
                               pre_results=dup_step_res_list(ok_ok_res_list),
                               main_results=dup_step_res_list(ok_fail_res_list),
                               post_results=dup_step_res_list(ok_ok_res_list))
    for t in (TEST0, TEST1):
        xut.run_compare_test(t, expected)
    # Check incomplete run step
    xut.add_test(TEST0, pre_run=ok_ok_list, run=ok_incomplete_ok_list, post_run=ok_ok_list,
                 reset=True)
    xut.add_test(TEST1, base=TEST0)

    # Add some variations, and validate post-run always runs
    xut.add_test(TEST2, base=TEST0, post_run=[])
    xut.add_test(TEST3, base=TEST2, post_run=ok_incomplete_ok_list)
    xut.add_test(TEST4, base=TEST3, post_run=ok_fail_ok_list, save=True)
    expected = gen_test_result(status=TestStatus(TestPrimaryStatus.NotRun,
                                                 TestSecondaryStatus.TestErr),
                               pre_results=dup_step_res_list(ok_ok_res_list),
                               main_results=dup_step_res_list(ok_incomplete_res_list),
                               post_results=dup_step_res_list(ok_ok_res_list))
    for t in (TEST0, TEST1):
        xut.run_compare_test(t, expected)
    expected.post_run_res.steps_results = []
    xut.run_compare_test(TEST2, expected)
    expected.post_run_res.steps_results = dup_step_res_list(ok_incomplete_ok_res_list)
    xut.run_compare_test(TEST3, expected)
    expected.post_run_res.steps_results = dup_step_res_list(ok_fail_ok_res_list)
    xut.run_compare_test(TEST4, expected)


def test_abstract_tests(xut: XeetUnittest):
    xut.add_test(TEST0, run=[DUMMY_OK_STEP_DESC], abstract=True)
    xut.add_test(TEST1, base=TEST0)
    xut.add_test(TEST2, base=TEST0, run=[DUMMY_FAILING_STEP_DESC], save=True)
    with pytest.raises(XeetException):
        xut.run_test(TEST0)

    expected = gen_test_result(status=PASSED_TEST_STTS, main_results=[DUMMY_OK_STEP_RES])
    xut.run_compare_test(TEST1, expected)

    expected.status = FAILED_TEST_STTS
    expected.main_res.steps_results = [DUMMY_FAILING_STEP_RES]
    xut.run_compare_test(TEST2, expected)


def test_skipped_tests(xut: XeetUnittest):
    xut.add_test(TEST0, pre_run=[DUMMY_FAILING_STEP_DESC], run=[
                  DUMMY_OK_STEP_DESC], skip=True)
    xut.add_test(TEST1, base=TEST0, skip=True)  # Skip isn't inherited
    xut.add_test(TEST2, base=TEST0, save=True)

    expected = gen_test_result(status=TestStatus(TestPrimaryStatus.Skipped))
    for test in [TEST0, TEST1]:
        xut.run_compare_test(test, expected)

    expected.status = TestStatus(TestPrimaryStatus.NotRun, TestSecondaryStatus.PreTestErr)
    expected.pre_run_res.steps_results = [DUMMY_FAILING_STEP_RES]
    xut.run_compare_test(TEST2, expected)


def test_expected_failure(xut: XeetUnittest):
    xut.add_test(TEST0, run=[DUMMY_FAILING_STEP_DESC], expected_failure=True)
    xut.add_test(TEST1, base=TEST0, expected_failure=True)
    xut.add_test(TEST2, base=TEST0, post_run=[DUMMY_INCOMPLETED_STEP_DESC])
    xut.add_test(TEST3, base=TEST2, run=[DUMMY_OK_STEP_DESC], save=True)

    expected = gen_test_result(status=TestStatus(TestPrimaryStatus.Passed,
                                                 TestSecondaryStatus.ExpectedFail),
                               main_results=[DUMMY_FAILING_STEP_RES])
    for test in [TEST0, TEST1]:
        xut.run_compare_test(test, expected)

    # Expected failure aren't inherited
    expected.status = FAILED_TEST_STTS
    expected.post_run_res.steps_results = [DUMMY_INCOMPLETED_STEP_RES]
    xut.run_compare_test(TEST2, expected)

    expected.status = PASSED_TEST_STTS
    expected.main_res.steps_results = [DUMMY_OK_STEP_RES]
    xut.run_compare_test(TEST3, expected)


def test_autovars(xut: XeetUnittest):
    xeet_root = os.path.dirname(xut.file_path)
    out_dir = f"{xeet_root}/xeet.out"

    step_desc0 = gen_dummy_step_desc(dummy_val0="{XEET_ROOT} {XEET_CWD} {XEET_OUT_DIR}")
    step_desc1 = gen_dummy_step_desc(dummy_val0="{XEET_TEST_NAME} {XEET_TEST_OUT_DIR}")
    step_desc2 = gen_dummy_step_desc(dummy_val0="{XEET_TEST_BASE_NAME}")
    xut.add_test(TEST0, run=[step_desc0, step_desc1, step_desc2], save=True, reset=True)

    cwd = os.getcwd()
    expected_step_result0 = gen_dummy_step_result(step_desc0)
    expected_step_result0.dummy_val0 = f"{xeet_root} {cwd} {out_dir}"
    expected_step_result1 = gen_dummy_step_result(step_desc1)
    expected_step_result1.dummy_val0 = f"{TEST0} {out_dir}/{TEST0}"
    expected_step_result2 = gen_dummy_step_result(step_desc2)
    expected_step_result2.dummy_val0 = TEST0
    expected = gen_test_result(status=PASSED_TEST_STTS,
                               main_results=[expected_step_result0, expected_step_result1,
                                             expected_step_result2])
    xut.run_compare_test(TEST0, expected)


def test_fetch_tests(xut: XeetUnittest):
    criteria = TestsCriteria()
    xut.add_test(TEST0)
    xut.add_test(TEST1)
    xut.add_test(TEST2)
    xut.add_test(TEST3)
    xut.add_test(TEST4)
    xut.add_test(TEST5, save=True)

    tests = xut.driver().fetch_tests(criteria)
    assert len(tests) == 6
    assert set([t.name for t in tests]) == {TEST0, TEST1, TEST2, TEST3, TEST4, TEST5}

    criteria.names = [TEST0, TEST1, TEST5]
    tests = xut.driver().fetch_tests(criteria)
    assert len(tests) == 3
    assert set([t.name for t in tests]) == set(criteria.names)

    criteria.names = [TEST0, TEST1, TEST5, "no such test"]
    tests = xut.driver().fetch_tests(criteria)
    assert len(tests) == 3
    assert set([t.name for t in tests]) == {TEST0, TEST1, TEST5}


def test_fetch_groups_list(xut: XeetUnittest):
    xut.add_test(TEST0, groups=["group0", "group1"])
    xut.add_test(TEST1, groups=["group1"])
    xut.add_test(TEST2, groups=["group1", "group2"])
    xut.add_test(TEST3, groups=["group2"])
    xut.add_test(TEST4, groups=["group2"])
    xut.add_test(TEST5, save=True)
    criteria = TestsCriteria(include_groups=["group1"])

    tests = xut.driver().fetch_tests(criteria)
    assert len(tests) == 3
    assert set([t.name for t in tests]) == {TEST0, TEST1, TEST2}

    criteria.include_groups = list()
    criteria.names = [TEST0, TEST2, TEST3, "no such test"]
    tests = xut.driver().fetch_tests(criteria)
    assert len(tests) == 3
    assert set([t.name for t in tests]) == {TEST0, TEST2, TEST3}


def test_empty_run_result(xut: XeetUnittest):
    xut.add_test(TEST0, run=[DUMMY_OK_STEP_DESC], save=True)
    assert not xut.run_tests().is_empty()

    for iterations in (1, 2):
        run_res = xut.run_tests(names=["no_such_test"], iterations=iterations)
        assert run_res.is_empty()
        #  A run that ran nothing looks like one in which everything passed
        assert not run_res.failed_tests and not run_res.not_run_tests


def test_step_details(xut: XeetUnittest):
    test_desc = gen_dummy_step_desc(dummy_val0="var={test_var}", dummy_val1=10)
    xut.add_var("test_var", "var")
    xut.add_test(TEST0, run=[test_desc], save=True)

    test = xut.get_test(TEST0)
    assert test is not None
    step = test.main_phase.steps[0]

    step_details = step.details(full=False, printable=False)
    assert list(step_details.keys()) == ["step_type", "dummy_val1", "dummy_val0"]
    assert step_details["dummy_val0"] == "var={test_var}"
    assert step_details["dummy_val1"] == 10
    assert step_details["step_type"] == "dummy"

    step_details = step.details(full=False, printable=True)
    assert list(step_details.keys()) == ["Step type", "Dummy val1", "Printable dummy value 0"]
    assert step_details["Printable dummy value 0"] == "Printable var={test_var}"
    assert step_details["Dummy val1"] == "10"
    assert step_details["Step type"] == "dummy"

    step_details = step.details(full=True, printable=False)
    assert list(step_details.keys()) == ["name", "step_type", "base", "dummy_val1", "dummy_val0",
                                         "self_id", "timeout"]
    assert step_details["dummy_val0"] == "var={test_var}"
    assert step_details["dummy_val1"] == 10
    assert step_details["step_type"] == "dummy"

    step_details = step.details(full=True, printable=True)
    assert list(step_details.keys()) == ["Name", "Step type", "Base", "Dummy val1",
                                         "Printable dummy value 0", "Step ID", "Timeout"]
    assert step_details["Printable dummy value 0"] == "Printable var={test_var}"
    assert step_details["Dummy val1"] == "10"
    assert step_details["Step type"] == "dummy"

    #  And again after setup
    test.setup(setup_steps=True)

    step_details = step.details(full=False, printable=False)
    assert list(step_details.keys()) == ["step_type", "dummy_val1", "dummy_val0"]
    assert step_details["dummy_val0"] == "var=var"
    assert step_details["dummy_val1"] == 10
    assert step_details["step_type"] == "dummy"

    step_details = step.details(full=False, printable=True)
    assert list(step_details.keys()) == ["Step type", "Dummy val1", "Printable dummy value 0"]
    assert step_details["Printable dummy value 0"] == "Printable var=var"
    assert step_details["Dummy val1"] == "10"
    assert step_details["Step type"] == "dummy"

    step_details = step.details(full=True, printable=False)
    assert list(step_details.keys()) == ["name", "step_type", "base", "dummy_val1", "dummy_val0",
                                         "self_id", "timeout"]
    assert step_details["dummy_val0"] == "var=var"
    assert step_details["dummy_val1"] == 10
    assert step_details["step_type"] == "dummy"

    step_details = step.details(full=True, printable=True)
    assert list(step_details.keys()) == ["Name", "Step type", "Base", "Dummy val1",
                                         "Printable dummy value 0", "Step ID", "Timeout"]
    assert step_details["Printable dummy value 0"] == "Printable var=var"
    assert step_details["Dummy val1"] == "10"
    assert step_details["Step type"] == "dummy"


def assert_dummy_descs_equal(res: dict, expected: dict) -> None:
    assert isinstance(res, dict)
    assert isinstance(expected, dict)
    for k, v in expected.items():
        assert k in res
        assert res[k] == v
    for k in res.keys():
        assert k in expected


def test_step_lists_inheritance(xut: XeetUnittest):
    def assert_step_desc_list_equal(steps: list[dict] | None, expected: list[dict] | None) -> None:
        if expected is None:
            assert steps is None
            return
        assert steps is not None
        assert len(steps) == len(expected)
        for step_desc, expected_step_desc in zip(steps, expected):
            assert_dummy_descs_equal(step_desc, expected_step_desc)

    def assert_test_model_steps(name: str,
                                pre_run: list = list(), run: list = list(),
                                post_run: list = list()) -> None:
        model = xut.driver().test_by_name[name].model
        assert isinstance(model, TestModel)
        assert_step_desc_list_equal(model.pre_run_steps(), pre_run)
        assert_step_desc_list_equal(model.run_steps(), run)
        assert_step_desc_list_equal(model.post_run_steps(), post_run)

    xut.add_test(TEST0, run=[DUMMY_OK_STEP_DESC])
    xut.add_test(TEST1, pre_run=[DUMMY_OK_STEP_DESC], base=TEST0)
    xut.add_test(TEST2, base=TEST1, run=[DUMMY_FAILING_STEP_DESC])
    xut.add_test(TEST3, base=TEST0, run_inheritance=StepsInheritType.Append.value,
                 run=[DUMMY_FAILING_STEP_DESC])
    xut.add_test(TEST4, base=TEST0, run_inheritance=StepsInheritType.Prepend.value,
                 run=[DUMMY_FAILING_STEP_DESC])
    xut.add_test(TEST5, base=TEST1, run=[], post_run=[DUMMY_OK_STEP_DESC, DUMMY_OK_STEP_DESC])
    xut.add_test(TEST6, base=TEST5, run=[DUMMY_FAILING_STEP_DESC],
                 run_inheritance=StepsInheritType.Append.value, save=True)

    assert_test_model_steps(TEST0, run=[DUMMY_OK_STEP_DESC])
    assert_test_model_steps(TEST1, pre_run=[DUMMY_OK_STEP_DESC], run=[DUMMY_OK_STEP_DESC])
    assert_test_model_steps(TEST2, pre_run=[DUMMY_OK_STEP_DESC], run=[DUMMY_FAILING_STEP_DESC])
    assert_test_model_steps(TEST3, run=[DUMMY_OK_STEP_DESC, DUMMY_FAILING_STEP_DESC])
    assert_test_model_steps(TEST4, run=[DUMMY_FAILING_STEP_DESC, DUMMY_OK_STEP_DESC])
    assert_test_model_steps(TEST5, pre_run=[DUMMY_OK_STEP_DESC],
                            post_run=[DUMMY_OK_STEP_DESC, DUMMY_OK_STEP_DESC])
    assert_test_model_steps(TEST6, pre_run=[DUMMY_OK_STEP_DESC],
                            run=[DUMMY_FAILING_STEP_DESC],
                            post_run=[DUMMY_OK_STEP_DESC, DUMMY_OK_STEP_DESC])


def _assert_init_error(xut: XeetUnittest, name: str, error: str) -> None:
    assert error in xut.get_test(name).error
    res = xut.run_test(name)
    assert res.status == TestStatus(TestPrimaryStatus.NotRun, TestSecondaryStatus.InitErr)


@pytest.mark.parametrize("bases", [
    {TEST0: TEST0},
    {TEST0: TEST1, TEST1: TEST0},
    {TEST0: TEST1, TEST1: TEST2, TEST2: TEST0},
    #  a loop that the first test leads to, without being in it
    {TEST0: TEST1, TEST1: TEST2, TEST2: TEST1},
])
def test_base_loop(xut: XeetUnittest, bases: dict[str, str]):
    for name, base in bases.items():
        xut.add_test(name, base=base, run=[DUMMY_OK_STEP_DESC])
    xut.save()
    for name in bases:
        _assert_init_error(xut, name, "Inheritance loop detected")


def test_bad_base(xut: XeetUnittest):
    xut.add_test(TEST0, base="no_such_test")
    xut.add_test(TEST1, bad_setting=1)
    xut.add_test(TEST2, base=TEST1, run=[DUMMY_OK_STEP_DESC])
    xut.add_test(TEST3, base=TEST2)
    xut.add_test(TEST4, run=[DUMMY_OK_STEP_DESC], save=True)

    _assert_init_error(xut, TEST0, "No such base test 'no_such_test'")
    _assert_init_error(xut, TEST2, f"Base test '{TEST1}' error: ")
    #  The error of a base of a base is passed on
    _assert_init_error(xut, TEST3, f"Base test '{TEST2}' error: Base test '{TEST1}' error: ")
    #  The other tests aren't affected
    assert xut.run_test(TEST4).status == PASSED_TEST_STTS


@pytest.mark.parametrize("child, grandchild", [
    ({}, "base own"),
    ({"inherit_variables": False}, "global own"),
])
def test_variables_inheritance(xut: XeetUnittest, child: dict, grandchild: str):
    xut.add_var("v", "global")
    step = gen_dummy_step_desc(dummy_val0="{v} {w}")
    xut.add_test(TEST0, abstract=True, variables={"v": "base", "w": "base"})
    xut.add_test(TEST1, base=TEST0, variables={"w": "own"}, run=[step], **child)
    #  What a test didn't inherit isn't passed on to the tests that inherit from it
    xut.add_test(TEST2, base=TEST1, save=True)

    expected = grandchild
    for name in (TEST1, TEST2):
        res = xut.run_test(name)
        assert res.status == PASSED_TEST_STTS
        assert res.main_res.steps_results[0].dummy_val0 == expected  # type: ignore


@pytest.mark.parametrize("phase", ["pre_run", "run", "post_run"])
@pytest.mark.parametrize("inheritance, expected", [
    (None, ["own"]),
    (StepsInheritType.Replace, ["own"]),
    (StepsInheritType.Append, ["base", "child", "own"]),
    (StepsInheritType.Prepend, ["own", "child", "base"]),
])
def test_phase_inheritance(xut: XeetUnittest, phase: str, inheritance: StepsInheritType | None,
                           expected: list[str]):
    def step(value: str) -> dict:
        return gen_dummy_step_desc(dummy_val0=value)

    how = {f"{phase}_inheritance": inheritance.value} if inheritance else {}
    xut.add_test(TEST0, abstract=True, **{phase: [step("base")]})
    xut.add_test(TEST1, base=TEST0, **{phase: [step("child")]}, **how)
    xut.add_test(TEST2, base=TEST1, **{phase: [step("own")]}, **how)
    #  A test that doesn't list steps gets the base's, however they are inherited
    xut.add_test(TEST3, base=TEST0, save=True, **how)

    def values(name: str) -> list[str]:
        model = xut.driver().test_by_name[name].model
        return [s["dummy_val0"] for s in getattr(model, f"{phase}_steps")()]

    assert values(TEST2) == expected
    assert values(TEST3) == ["base"]
    for other in {"pre_run", "run", "post_run"} - {phase}:
        assert getattr(xut.driver().test_by_name[TEST2].model, f"{other}_steps")() == []


@pytest.mark.parametrize("desc, error", [
    ({"variables": {"XEET_VAR": 1}}, "Invalid user variable name 'XEET_VAR'"),
    ({"matrix": {"XEET_ROOT": [1]}}, "Invalid user variable name 'XEET_ROOT'"),
    ({"variables": {"m": 1}, "matrix": {"m": [1]}}, "are also used in matrix"),
    ({"abstract": True, "groups": [GROUP0]}, "Abstract tests can't have groups"),
])
def test_name_rules(xut: XeetUnittest, desc: dict, error: str):
    xut.add_test(TEST0, save=True, **desc)
    test = xut.driver().test_by_name[TEST0]
    assert error in test.error


@pytest.mark.parametrize("matrix", [{}, {"matrix": {"m": [1, 2]}}], ids=["plain", "matrix"])
@pytest.mark.parametrize("broken", [
    {"base": "no_such_test"},
    {"base": TEST0},
    {"base": TEST3},
    {"base": TEST4, "matrix": {"v": [1]}},
    {"nope": 1},
], ids=["unknown base", "base loop", "base with error", "variable clash", "bad field"])
def test_broken_test_is_reported(xut: XeetUnittest, broken: dict, matrix: dict):
    xut.add_test(TEST3, abstract=True, nope=1)
    xut.add_test(TEST4, abstract=True, variables={"v": 1})
    xut.add_test(TEST0, groups=[GROUP0], **{**matrix, **broken})
    xut.add_test(TEST1, groups=[GROUP0], run=[DUMMY_OK_STEP_DESC], save=True)

    #  Whichever way the tests are selected
    for criteria in ({}, {"include_groups": [GROUP0]}, {"names": {TEST0, TEST1}}):
        run_res = xut.run_tests(**criteria)
        results = run_res.iter_results[0].mtrx_results[0].results
        assert {TEST0, TEST1} <= set(results)
        assert results[TEST0].status == \
            TestStatus(TestPrimaryStatus.NotRun, TestSecondaryStatus.InitErr)
        assert results[TEST1].status == PASSED_TEST_STTS
        assert run_res.not_run_tests


@pytest.mark.parametrize("groups, names", [
    (GROUP0, [GROUP0]),
    ([GROUP0, 1], [GROUP0]),
    ([f" {GROUP0} ", "", ["x"]], [GROUP0]),
    (1, []),
    ({"x": 1}, []),
])
def test_bad_groups(xut: XeetUnittest, groups: object, names: list[str]):
    xut.add_test(TEST0, groups=groups, run=[DUMMY_OK_STEP_DESC], save=True)
    test = xut.driver().test_by_name[TEST0]
    assert "groups" in test.error
    assert test.model.groups == names


def test_unnamed_tests(xut: XeetUnittest, tmp_path):
    included = tmp_path / "included.yaml"
    included.write_text(f"tests: [{{groups: [{GROUP0}]}}]")
    xut.add_include(str(included))
    step = [DUMMY_OK_STEP_DESC]
    xut.tests.append({"run": step, "groups": [GROUP0]})
    xut.tests.append({"name": "  ", "run": step, "groups": [GROUP0]})
    xut.add_test(TEST0, groups=[GROUP0], run=step, save=True)

    for criteria in ({}, {"include_groups": [GROUP0]}):
        results = xut.run_tests(**criteria).iter_results[0].mtrx_results[0].results
        #  each one is reported
        unnamed = [f"<unnamed #{i}>" for i in (1, 2, 3)]
        assert list(results) == [*unnamed, TEST0]
        for name in unnamed:
            assert results[name].status == \
                TestStatus(TestPrimaryStatus.NotRun, TestSecondaryStatus.InitErr)
            assert results[name].status_reason == "Test has no name"
        assert results[TEST0].status == PASSED_TEST_STTS


#  YAML reads 'off' as a boolean
@pytest.mark.parametrize("name", [False, True, 0, 5, 1.5, ["a"], {"a": 1}])
@pytest.mark.parametrize("in_include", [False, True], ids=["main", "included"])
def test_name_not_a_string(xut: XeetUnittest, tmp_path, name: object, in_include: bool):
    desc = {"name": name, "run": [DUMMY_OK_STEP_DESC], "groups": [GROUP0]}
    if in_include:
        included = tmp_path / "included.yaml"
        included.write_text(yaml.dump({"tests": [desc]}))
        xut.add_include(str(included))
    else:
        xut.tests.append(desc)
    xut.add_test(TEST0, groups=[GROUP0], run=[DUMMY_OK_STEP_DESC], save=True)

    run_res = xut.run_tests(include_groups=[GROUP0])
    results = run_res.iter_results[0].mtrx_results[0].results
    assert list(results) == ["<unnamed #1>", TEST0]
    assert results["<unnamed #1>"].status_reason == f"Test name must be a string, not {name!r}"
    assert results[TEST0].status == PASSED_TEST_STTS


def test_thread_support(xut: XeetUnittest):
    sleep1_desc = gen_exec_step_desc(cmd=gen_sleep_cmd(1))
    xut.add_test(TEST0, run=[sleep1_desc])
    xut.add_test(TEST1, run=[sleep1_desc])
    xut.add_test(TEST2, run=[sleep1_desc], save=True)

    start = timer()
    results = xut.run_tests_list([TEST0, TEST1, TEST2], jobs=3)
    results = list(results)
    duration = timer() - start
    assert duration < 3 and duration > 1
    for res in results:
        assert res.status.primary == TestPrimaryStatus.Passed
        assert res.duration >= 1


@pytest.mark.parametrize("as_var", ["global_var", "test_var", "XEET_TEST_NAME", "twice"])
def test_resource_variable_clash(xut: XeetUnittest, as_var: str):
    xut.add_var("global_var", 1)
    xut.add_resource("pool", "", "value")
    xut.add_resource("other", "", "value")
    resources = [{"pool": "pool", "as_var": as_var}]
    if as_var == "twice":
        resources.append({"pool": "other", "as_var": as_var})
    xut.add_test(TEST0, variables={"test_var": 1}, run=[DUMMY_OK_STEP_DESC], resources=resources)
    xut.add_test(TEST1, run=[DUMMY_OK_STEP_DESC], resources=[{"pool": "pool"}, {"pool": "other"}],
                 save=True)

    first, second = xut.run_tests_list([TEST0, TEST1])
    assert first.status == TestStatus(TestPrimaryStatus.NotRun, TestSecondaryStatus.InitErr)
    assert f"Variable '{as_var}' already exists" in first.status_reason
    #  The resources that the failed test took were released
    assert second.status == PASSED_TEST_STTS


def test_matrix_info_expansion(xut: XeetUnittest):
    xut.add_test(TEST0, matrix={"param": ["val0", "val1"]},
                 run=[{"cmd": "echo {param}", "type": "exec"}], save=True, reset=True)
    crit = TestsCriteria(names=[TEST0], implicit_prmttn_tests=False)

    # Without colon syntax, Test.setup() binds permutation 0
    test = xut.driver().test_by_name[TEST0]
    test.build_steps()
    assert test.model.prmttn == {}
    test.setup(setup_steps=True)
    assert test.model.prmttn == {"param": "val0"}
    assert getattr(test.main_phase.steps[0], "cmd") == "echo val0"

    xut.save()
    # Without colon syntax, show_test_info uses permutation 0
    show_test_info(xut.file_path, crit, setup=True, full_details=False, permutation=-1)

    # With colon syntax, specified permutation is used
    crit_prmttn = TestsCriteria(names=[f"{TEST0}:1"])
    show_test_info(xut.file_path, crit_prmttn, setup=True, full_details=False, permutation=-1)


@pytest.mark.parametrize("child, permutations", [
    ({}, ["a c", "b c"]),
    ({"inherit_matrix": False}, []),
])
def test_matrix_inheritance(xut: XeetUnittest, child: dict, permutations: list[str]):
    xut.add_test(TEST0, abstract=True, matrix={"m": ["a", "b"]})
    step = gen_dummy_step_desc(dummy_val0="{m} {n}")
    if not permutations:
        xut.add_var("m", "not_of_the_base")
    xut.add_test(TEST1, base=TEST0, matrix={"n": ["c"]}, run=[step], save=True, **child)

    test = xut.driver().test_by_name[TEST1]
    assert not test.error
    assert set(test.model.matrix) == ({"m", "n"} if permutations else {"n"})
    run_res = xut.run_tests(names={TEST1})
    results = run_res.iter_results[0].mtrx_results[0].results
    assert [results[f"{TEST1}:{i}"].main_res.steps_results[0].dummy_val0  # type: ignore
            for i in range(len(permutations))] == permutations


@pytest.mark.parametrize("base, child", [
    ({"variables": {"m": 1}}, {"matrix": {"m": [1]}}),
    ({"matrix": {"m": [1]}}, {"variables": {"m": 1}}),
])
def test_inherited_variable_and_matrix_clash(xut: XeetUnittest, base: dict, child: dict):
    xut.add_test(TEST0, abstract=True, **base)
    xut.add_test(TEST1, base=TEST0, run=[DUMMY_OK_STEP_DESC], save=True, **child)
    assert "used for both variables and matrix" in xut.get_test(TEST1).error


def test_info_wrap_width(monkeypatch):
    class _FakeStdout:
        def __init__(self, tty: bool):
            self.tty = tty

        def isatty(self) -> bool:
            return self.tty

    monkeypatch.setattr("xeet.cli.shutil.get_terminal_size", lambda: os.terminal_size((100, 24)))

    # Wrapping is done only on a terminal, and only if not disabled
    monkeypatch.setattr(sys, "stdout", _FakeStdout(True))
    assert _console_width(no_wrap=False) == 98
    assert _console_width(no_wrap=True) == sys.maxsize

    monkeypatch.setattr(sys, "stdout", _FakeStdout(False))
    assert _console_width(no_wrap=False) == sys.maxsize
    assert _console_width(no_wrap=True) == sys.maxsize
