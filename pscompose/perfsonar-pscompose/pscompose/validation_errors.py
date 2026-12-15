"""
Turn pydantic validation errors into short, user-facing messages.

DataTableBase validates "json" against a Union of every datatype's model, so a single bad
field produces an error for each datatype it was tried against ("42 validation errors...").
To report only what's wrong for the record being saved, the JSON is re-validated against
the model for its own datatype, and errors are collapsed to one entry per top-level field.
"""

from typing import Optional, Tuple

from pydantic import ValidationError, parse_obj_as
from pydantic.error_wrappers import display_errors

from pscompose.schemas import (
    AddressSpecification,
    ArchiveSpecification,
    ContextSpecification,
    GroupDisjointSpecification,
    GroupListSpecification,
    GroupMeshSpecification,
    ScheduleSpecification,
    TaskSpecification,
    TemplateSpecification,
    TestSpecification,
)
from pscompose.settings import DataTypes

SPEC_BY_DATATYPE = {
    DataTypes.ADDRESS: AddressSpecification,
    DataTypes.ARCHIVE: ArchiveSpecification,
    DataTypes.CONTEXT: ContextSpecification,
    DataTypes.SCHEDULE: ScheduleSpecification,
    DataTypes.TASK: TaskSpecification,
    DataTypes.TEMPLATE: TemplateSpecification,
    DataTypes.TEST: TestSpecification,
}

GROUP_SPEC_BY_TYPE = {
    "list": GroupListSpecification,
    "disjoint": GroupDisjointSpecification,
    "mesh": GroupMeshSpecification,
}

# the "json" column, as named in DataTableBase / DataTableUpdate errors
JSON_FIELD = "json"


def _spec_for(datatype: str, json_data: dict):
    if datatype == DataTypes.GROUP:
        return GROUP_SPEC_BY_TYPE.get(json_data.get("type"))
    return SPEC_BY_DATATYPE.get(datatype)


def _is_required(spec, field: str) -> bool:
    """Whether `field` (its JSON name) is a required field of `spec`."""
    for model_field in getattr(spec, "__fields__", {}).values():
        if model_field.alias == field:
            return model_field.required
    return False


def _collect(problems: dict, errors: list, json_data=None, spec=None):
    """Record one problem per top-level field, e.g. 'is required' or 'is invalid'."""
    for err in errors:
        parts = [str(p) for p in err["loc"] if p != "__root__"]
        if not parts:
            continue
        field = parts[0]
        top_level = len(parts) == 1
        left_empty = (
            isinstance(json_data, dict)
            and json_data.get(field) in ("", None, [], {})
            and _is_required(spec, field)
        )
        if top_level and err["type"] in ("value_error.missing", "value_error.any_str.min_length"):
            problem = "is required"
        elif left_empty:
            # e.g. "address": "" fails the hostname check, but the user just left it blank
            problem = "is required"
        elif top_level and err["type"] == "value_error.list.min_items":
            problem = "needs at least one item"
        elif top_level and err["type"] == "value_error.extra":
            problem = "is not allowed"
        else:
            problem = "is invalid"
        problems.setdefault(field, problem)


def describe_validation_error(
    datatype: str, error: Optional[ValidationError] = None, json_data=None
) -> Tuple[str, str]:
    """
    Returns (message, details):
      message  short text for the user, e.g. "address is required; lead-bind-address is invalid"
      details  the relevant pydantic errors, for the server log

    error:      a ValidationError from DataTableBase / DataTableUpdate, if there was one.
                Its non-JSON errors (e.g. "name") are reported as they are.
    json_data:  the record's JSON. It is re-validated against the datatype's own model so
                only the relevant field errors are reported, not one per datatype.
    """
    problems: dict = {}
    relevant_errors: list = []

    if error is not None:
        record_errors = [e for e in error.errors() if e["loc"][:1] != (JSON_FIELD,)]
        _collect(problems, record_errors)
        relevant_errors += record_errors

    if isinstance(json_data, dict):
        spec = _spec_for(datatype, json_data)
        if spec is None and datatype == DataTypes.GROUP:
            # unknown group type, so there's no model to check the rest against
            problems.setdefault("type", "is invalid")
        elif spec is not None:
            try:
                parse_obj_as(spec, json_data)
            except ValidationError as json_error:
                json_errors = [
                    {**e, "loc": (JSON_FIELD,) + tuple(p for p in e["loc"] if p != "__root__")}
                    for e in json_error.errors()
                ]
                _collect(problems, json_error.errors(), json_data, spec)
                relevant_errors += json_errors

    if relevant_errors:
        details = display_errors(relevant_errors)
    else:
        details = str(error) if error is not None else "no details"

    if not problems:
        return f"This {datatype} is invalid.", details
    message = "; ".join(f"{field} {problem}" for field, problem in problems.items())
    return message, details
