from ut import project_root
from xeet.core.api import fetch_schema, _XeetFullModel
from xeet.core.conf import XeetConfModel
from xeet.core.test import TestModel
from xeet.core.fixture import FixtureModel
from xeet.steps import xstep_classes
from pydantic import AliasChoices
import glob
import json
import os
import pytest
import yaml


_SCHEMA_PATH = os.path.join(project_root(), "schemas", "xeet_schema.json")
_ROOTS = {"config": XeetConfModel, "test": TestModel, "unified": _XeetFullModel}
_STEP_MODELS = {t: c.model_class() for t, c in xstep_classes().items() if t != "dummy"}
_MODELS = [XeetConfModel, _XeetFullModel, TestModel, *_STEP_MODELS.values(), FixtureModel]


def _names(name, field) -> list[str]:
    alias = field.validation_alias
    if isinstance(alias, AliasChoices):
        return [c for c in alias.choices if isinstance(c, str)]
    return [alias] if isinstance(alias, str) else [field.alias or name]


def _validator():
    jsonschema = pytest.importorskip("jsonschema")
    schema = fetch_schema("unified")
    jsonschema.Draft202012Validator.check_schema(schema)
    return jsonschema.Draft202012Validator(schema)


def test_schema_file_is_the_unified_schema():
    #  Regenerate it with 'xeet dump schema -t unified > schemas/xeet_schema.json'
    with open(_SCHEMA_PATH) as f:
        assert f.read() == json.dumps(fetch_schema("unified"), indent=4) + "\n"


@pytest.mark.parametrize("schema_type", _ROOTS)
def test_names_of_a_configuration_are_in_the_schema(schema_type: str):
    schema = fetch_schema(schema_type)
    defs = {_ROOTS[schema_type].__name__: schema, **schema["$defs"]}
    checked = 0
    for model in _MODELS:
        if model.__name__ not in defs:
            continue
        checked += 1
        props = defs[model.__name__]["properties"]
        for name, field in model.model_fields.items():
            names = set(_names(name, field))
            if field.exclude:
                assert not names & set(props), f"{model.__name__}.{name} is internal"
            else:
                assert names <= set(props), f"{model.__name__}.{name} names {names - set(props)}"
    assert checked


def test_steps_are_in_the_schema():
    schema = fetch_schema("unified")
    defs = schema["$defs"]
    names = {m.__name__ for m in _STEP_MODELS.values()}
    assert names <= set(defs)
    #  The type of the unit tests isn't there
    assert "DummyStepModel" not in defs
    refs = {"#/$defs/" + n for n in names}
    for key in ("pre_run", "run", "post_run"):
        items = defs["TestModel"]["properties"][key]["items"]
        assert {i["$ref"] for i in items["anyOf"]} == refs
    common = schema["properties"]["settings"]["properties"]["common_steps"]
    assert {i["$ref"] for i in common["additionalProperties"]["anyOf"]} == refs


def test_fixtures_are_in_the_schema():
    schema = fetch_schema("unified")
    defs = schema["$defs"]
    refs = {"#/$defs/" + m.__name__ for m in _STEP_MODELS.values()}
    for key in ("setup", "teardown"):
        items = defs["FixtureModel"]["properties"][key]["items"]
        assert {i["$ref"] for i in items["anyOf"]} == refs
    fixtures = schema["properties"]["settings"]["properties"]["fixtures"]
    assert fixtures["additionalProperties"] == {"$ref": "#/$defs/FixtureModel"}


#  What the testbed has, on purpose, that the schema refuses, as (file, message): a setting that
#  doesn't exist, and a field that a condition can't have
_INVALID_ON_PURPOSE = (("", "bad_setting"), ("xeet_conditions.yaml", "'allowed_rc' was unexpected"))


def test_schema_validates_the_configurations_of_the_repo():
    validator = _validator()
    root = project_root()
    paths = glob.glob(os.path.join(root, "tests", "*.yaml"))
    paths += glob.glob(os.path.join(root, "tests", "testbed", "*.yaml"))
    for path in sorted(paths):
        with open(path) as f:
            doc = yaml.safe_load(f)
        errors = [e.message for e in validator.iter_errors(doc)
                  if not any(name in path and text in e.message
                             for name, text in _INVALID_ON_PURPOSE)]
        assert not errors, f"{os.path.relpath(path, root)}: {errors[:3]}"


@pytest.mark.parametrize("field, valid", [
    ({"reason": "another lane"}, True),
    ({"timeout": 5}, True),
    ({"allowed_rc": [0, 1]}, False),
    ({"not_run_rcs": [2]}, False),
    ({"expected_stdout": "x"}, False),
])
def test_schema_validates_conditions(field: dict, valid: bool):
    doc = {"tests": [{"name": "t", "run_if": [{"cmd": "true", **field}]}]}
    assert _validator().is_valid(doc) == valid


@pytest.mark.parametrize("step, valid", [
    ({"type": "exec", "cmd": "echo hi"}, True),
    ({"type": "exec", "cmdd": "echo hi"}, False),
    ({"type": "exec", "cmd": "echo hi", "timeout": "soon"}, False),
])
def test_schema_validates_steps(step: dict, valid: bool):
    doc = {"tests": [{"name": "t", "run": [step]}]}
    assert _validator().is_valid(doc) == valid
