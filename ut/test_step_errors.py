from ut import *
from ut.ut_dummy_defs import *
from xeet.core.result import TestStatus, TestPrimaryStatus, TestSecondaryStatus


@pytest.mark.parametrize("step, error", [
    ({}, "Step type not specified"),
    ({"type": "nope"}, "Unknown step type 'nope'"),
    ({"base": "settings.steps.no_such_step"}, "Base step 'settings.steps.no_such_step' not found"),
    ({"base": "settings.steps.text"}, "Invalid base step 'settings.steps.text'"),
    ({"base": "settings.steps.exec", "type": "dummy"},
     "Step type 'dummy' doesn't match base type 'exec'"),
    #  an error of the base of a base is the step's error
    ({"base": "settings.steps.bad_type_chain"}, "Step type 'dummy' doesn't match base type 'exec'"),
    ({"type": "dummy", "no_such_field": 1}, "Extra inputs are not permitted"),
])
def test_bad_step(xut: XeetUnittest, step: dict, error: str):
    xut.add_setting("steps", {
        "text": "not a step",
        "exec": {"type": "exec", "cmd": "true"},
        "bad_type_chain": {"base": "settings.steps.exec", "type": "dummy"},
    })
    xut.add_test(TEST0, run=[DUMMY_OK_STEP_DESC, step])
    xut.add_test(TEST1, run=[DUMMY_OK_STEP_DESC], save=True)

    test = xut.get_test(TEST0)
    assert test.error.startswith("error initializing main step 1: ")
    assert error in test.error
    run_res = xut.run_tests()
    assert run_res.test_result(TEST0, 0, 0).status == \
        TestStatus(TestPrimaryStatus.NotRun, TestSecondaryStatus.InitErr)
    assert run_res.test_result(TEST1, 0, 0).status == PASSED_TEST_STTS


@pytest.mark.parametrize("default, error", [
    ("dummy", ""),
    ("nope", "Unknown step type 'nope'"),
    ("", "Step type not specified"),
    (1, "Step type not specified"),
])
def test_default_step_type(xut: XeetUnittest, default: object, error: str):
    xut.add_setting("xeet", {"default_step_type": default})
    xut.add_test(TEST0, run=[{}], save=True)
    test = xut.get_test(TEST0)
    if not error:
        assert not test.error
        assert test.main_phase.steps[0].model.step_type == default
        return
    assert error in test.error
