from ut import *
from ut.ut_dummy_defs import *
from xeet.core.result import TestStatus, TestPrimaryStatus, TestSecondaryStatus
from xeet.core.step import Step, StepModel
from xeet.steps import _XSTEP_CLASSES


_TEST_ERR = TestStatus(TestPrimaryStatus.NotRun, TestSecondaryStatus.TestErr)


class _BuggyModel(StepModel):
    fails_in: str  # 'setup' or 'run'


#  A step with a bug, as the code of a step plugin may have: it raises an exception that isn't an
#  xeet one
class _BuggyStep(Step):
    @staticmethod
    def model_class() -> type[StepModel]:
        return _BuggyModel

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.buggy_model: _BuggyModel = kwargs["model"]

    def setup(self, **kwargs) -> None:  # type: ignore
        super().setup(**kwargs)
        if self.buggy_model.fails_in == "setup":
            raise ValueError("plugin setup bug")

    def _run(self, _) -> bool:  # type: ignore
        if self.buggy_model.fails_in == "run":
            raise ValueError("plugin run bug")
        return True


@pytest.fixture(autouse=True)
def buggy_step(monkeypatch):
    monkeypatch.setitem(_XSTEP_CLASSES, "buggy", _BuggyStep)


def _buggy_desc(fails_in: str) -> dict:
    return {"type": "buggy", "fails_in": fails_in}


def test_buggy_step_run(xut: XeetUnittest):
    xut.add_test(TEST0, run=[_buggy_desc("run")])
    xut.add_test(TEST1, run=[DUMMY_OK_STEP_DESC], save=True)
    run_res = xut.run_tests()
    res = run_res.test_result(TEST0, 0, 0)
    assert res.status == _TEST_ERR
    assert "Unexpected error - ValueError: plugin run bug" in res.error_summary()
    #  The step ended as incomplete, rather than the test as a whole
    step_res = res.main_res.steps_results[0]
    assert not step_res.completed
    assert "plugin run bug" in step_res.errmsg
    #  The runner survived, and the run reports that a test didn't run
    assert run_res.test_result(TEST1, 0, 0).status == PASSED_TEST_STTS
    assert run_res.not_run_tests


def test_buggy_step_setup(xut: XeetUnittest):
    xut.add_test(TEST0, run=[_buggy_desc("setup")])
    xut.add_test(TEST1, run=[DUMMY_OK_STEP_DESC], save=True)
    run_res = xut.run_tests()
    res = run_res.test_result(TEST0, 0, 0)
    assert res.status == _TEST_ERR
    assert res.error_summary() == "Unexpected error - ValueError: plugin setup bug"
    assert run_res.test_result(TEST1, 0, 0).status == PASSED_TEST_STTS
    assert run_res.not_run_tests
