from . import XeetSettings
from . import TestsCriteria
from .test import Test, TestModel
from .result import RunResult
from .conf import XeetConfModel
from .schema import gen_schema
from .driver import xeet_driver, XeetRunSettings
from pydantic import ConfigDict, Field
from xeet import XeetException
from enum import Enum


def fetch_tests(config_path: str, criteria: TestsCriteria) -> list[Test]:
    return xeet_driver(XeetSettings(config_path)).fetch_tests(criteria)


def fetch_groups(config_path: str) -> list[str]:
    return list(xeet_driver(XeetSettings(config_path)).all_groups)


def fetch_test_desc(config_path: str, name: str) -> dict | None:
    return xeet_driver(XeetSettings(config_path)).conf.test_desc(name)


def fetch_config(config_path: str) -> dict:
    return xeet_driver(XeetSettings(config_path)).rti.defs_dict


class SchemaType(str, Enum):
    CONFIG = "config"
    XTEST = "test"
    UNIFIED = "unified"


#  For schema generation
class _XeetFullModel(XeetConfModel):
    model_config = ConfigDict(extra='forbid')
    tests: list[TestModel] = Field(default_factory=list)  # type: ignore[override]


def fetch_schema(schema_type: str) -> dict:
    models = {
        SchemaType.CONFIG.value: XeetConfModel,
        SchemaType.XTEST.value: TestModel,
        SchemaType.UNIFIED.value: _XeetFullModel,
    }
    model = models.get(schema_type)
    if model is None:
        raise XeetException(f"Invalid dump type: {schema_type}")
    return gen_schema(model)


def run_tests(settings: XeetSettings, run_settings: XeetRunSettings) -> RunResult:
    run_settings.criteria.abstract_tests = False
    run_settings.criteria.implicit_prmttn_tests = True
    run_settings.criteria.matrix_tests = False
    return xeet_driver(settings).run(run_settings)
