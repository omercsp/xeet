#  The JSON schemas of the configuration, as 'xeet dump schema' prints them. They are meant for
#  editors. The models are the ones that validate a configuration.
from .conf import XeetConfModel
from .test import TestModel
from .fixture import FixtureModel, FIXTURES_SETTINGS_KEY
from .condition import ConditionModel, REJECTED_FIELDS
from xeet.steps import xstep_classes
from pydantic import AliasChoices, BaseModel
from pydantic.fields import FieldInfo
from pydantic.json_schema import models_json_schema
from typing import Any
import copy


#  Step types that exist for the unit tests, and aren't part of the schema
_HIDDEN_STEP_TYPES = {"dummy"}
#  The fields that hold lists of steps
_STEP_LISTS = {TestModel: ("pre_run", "run", "post_run"), FixtureModel: ("setup", "teardown")}
#  The fields that hold lists of conditions
_CONDITION_LISTS = {TestModel: ("run_if",)}
#  The entry of the settings that, by convention, holds steps
_COMMON_STEPS_KEY = "common_steps"
_DEFS_PREFIX = "#/$defs/"


#  The names a field is given in a configuration
def _names(name: str, field: FieldInfo) -> list[str]:
    alias = field.validation_alias
    if isinstance(alias, AliasChoices):
        return [c for c in alias.choices if isinstance(c, str)]
    if isinstance(alias, str):
        return [alias]
    return [field.alias or name]


#  Internal fields are never in a configuration
def _strip_internal_fields(defs: dict[str, dict], models: dict[str, type[BaseModel]]) -> None:
    for name, model in models.items():
        if name not in defs:
            continue
        props, required = defs[name].get("properties", {}), defs[name].get("required", [])
        for fname, field in model.model_fields.items():
            if not field.exclude:
                continue
            for n in _names(fname, field):
                props.pop(n, None)
                if n in required:
                    required.remove(n)


#  A property has one name in a schema. Add the other names a field can be given.
def _expand_aliases(defs: dict[str, dict], models: dict[str, type[BaseModel]]) -> None:
    for name, model in models.items():
        props = defs.get(name, {}).get("properties", {})
        for fname, field in model.model_fields.items():
            names = _names(fname, field)
            shown = next((n for n in names if n in props), None)
            if shown is None:
                continue
            for n in names:
                props.setdefault(n, copy.deepcopy(props[shown]))


def _type_steps(defs: dict[str, dict], any_step: dict[str, Any]) -> None:
    for model, fields in _STEP_LISTS.items():
        props = defs.get(model.__name__, {}).get("properties", {})
        for field in fields:
            if field in props:
                props[field]["items"] = copy.deepcopy(any_step)


#  A condition is judged by its return code alone, so its fields that judge anything else are out
def _type_conditions(defs: dict[str, dict]) -> None:
    condition = {"$ref": _DEFS_PREFIX + ConditionModel.__name__}
    for model, fields in _CONDITION_LISTS.items():
        props = defs.get(model.__name__, {}).get("properties", {})
        for field in fields:
            if field in props:
                props[field]["items"] = copy.deepcopy(condition)
    props = defs.get(ConditionModel.__name__, {}).get("properties", {})
    for field in REJECTED_FIELDS:
        props.pop(field, None)


def _describe_settings(schema: dict[str, Any], any_step: dict[str, Any]) -> None:
    settings = schema.get("properties", {}).get("settings")
    if settings is None:
        return
    props = settings.setdefault("properties", {})
    props[_COMMON_STEPS_KEY] = {"type": "object", "additionalProperties": copy.deepcopy(any_step)}
    fixture = {"$ref": _DEFS_PREFIX + FixtureModel.__name__}
    props[FIXTURES_SETTINGS_KEY] = {"type": "object", "additionalProperties": fixture}


#  Removes the definitions nothing refers to
def _prune_defs(schema: dict[str, Any]) -> None:
    defs = schema["$defs"]
    used: set[str] = set()
    todo: list[Any] = [v for k, v in schema.items() if k != "$defs"]
    while todo:
        node = todo.pop()
        if isinstance(node, list):
            todo.extend(node)
            continue
        if not isinstance(node, dict):
            continue
        ref = node.get("$ref", "")
        if ref.startswith(_DEFS_PREFIX) and ref[len(_DEFS_PREFIX):] not in used:
            used.add(ref[len(_DEFS_PREFIX):])
            todo.append(defs[ref[len(_DEFS_PREFIX):]])
        todo.extend(node.values())
    for name in [n for n in defs if n not in used]:
        del defs[name]


def gen_schema(root: type[BaseModel]) -> dict[str, Any]:
    steps = [c.model_class() for t, c in xstep_classes().items() if t not in _HIDDEN_STEP_TYPES]
    models = {m.__name__: m for m in (root, XeetConfModel, TestModel, *steps, FixtureModel,
                                      ConditionModel)}
    #  A configuration is validated as the input of a model, so the schema is of that mode
    validated = (root, *steps, FixtureModel, ConditionModel)
    _, out = models_json_schema([(m, "validation") for m in validated],
                                ref_template=_DEFS_PREFIX + "{model}")
    defs: dict[str, dict] = out["$defs"]
    schema = defs.pop(root.__name__)
    schema["$defs"] = defs
    named = {root.__name__: schema, **defs}

    any_step = {"anyOf": [{"$ref": _DEFS_PREFIX + m.__name__} for m in steps]}
    _strip_internal_fields(named, models)
    _expand_aliases(named, models)
    _type_steps(named, any_step)
    _type_conditions(named)
    _describe_settings(schema, any_step)
    _prune_defs(schema)
    return schema
