import requests
import json
from pathlib import Path
from copy import deepcopy
from fastapi import HTTPException
from fastapi_versioning import version
from fastapi.responses import JSONResponse

from pscompose.settings import DataTypes, PSCHEDULER_BASE_URL
from pscompose.utils import generate_router, add_locked_version_field
from pscompose.backends.postgres import backend
from pscompose.form_schemas.test_schemas import (
    TEST_SCHEMA,
    TEST_UI_SCHEMA,
)

# Setup CRUD endpoints
router = generate_router("test")
try:
    _raw = requests.get(f"{PSCHEDULER_BASE_URL}/tests?expanded", timeout=5).json()
except Exception:
    _raw = json.load((Path(__file__).parents[2] / "form_schemas" / "tests.json").open())
TEST_SCHEMAS = {item["name"]: item for item in _raw}


# Custom sanitize function to transform the data for the backend
def sanitize_data(data):
    json_data = data["json"]

    # pScheduler needs a range of at least two ports (lower < upper)
    ports = json_data.get("data-ports")
    if isinstance(ports, dict):
        lower, upper = ports.get("lower"), ports.get("upper")
        if isinstance(lower, int) and isinstance(upper, int) and lower >= upper:
            raise HTTPException(
                status_code=422,
                detail="Data Ports (Lower) must be less than Data Ports (Upper).",
            )

    spec = {k: v for k, v in json_data.items() if k not in ("type", "_meta")}

    output = {"type": json_data["type"], "spec": spec}

    if "_meta" in json_data:
        output["_meta"] = json_data["_meta"]

    data["json"] = output

    return data


router.sanitize = sanitize_data


# Custom endpoints
# @router.get("/test/{testType}/new/form", summary="Return the form to be rendered")
# @version(1)
# def get_form():
#     # Talk to pScheduler API
#     pass

# @router.post(
#   "/test/{testType}/{testId}/form/validate",
#   summary="Validate the form data once user submits the form"
# )
# @version(1)
# def validate_form(testType: str, testId: str):
#     # Talk to pScheduler API
#     # pScheduler API will look at the form data and then append a version number as well
#     pass

# @router.get("/test/{testId}/change")
# @version(1)
# def get_updated_entries(testId: str):
#     results = backend.find_records(target_id=testId)
#     return results


def fetch_pscheduler_test_list() -> list[str]:
    """Fetch available test types from the pScheduler API"""
    url = "https://chic-ps-lat.es.net/pscheduler/tests"
    try:
        response = requests.get(url, timeout=10)
        response.raise_for_status()
        data = response.json()
        return [el.split("/")[-1] for el in data]
    except requests.exceptions.RequestException as e:
        raise HTTPException(
            status_code=503,
            detail=f"Failed to fetch external data: {str(e)}",
        )


@router.get("/test/new/form/", summary="Return the form to be rendered")
@version(1)
def get_form():
    # TODO: Fetch available test types from the pScheduler API
    # tests = fetch_pscheduler_test_list()
    tests = [
        (name, schema.get("label", name))
        for name, schema in TEST_SCHEMAS.items()
        if schema.get("json-forms-compatible", False)
    ]

    enriched_schema = deepcopy(TEST_SCHEMA)
    enriched_schema["properties"]["type"]["oneOf"] = [
        {"const": name, "title": label} for name, label in tests
    ]

    # Remove "spec" from TEST_UI_SCHEMA for the new form
    # enriched_schema["properties"].pop("spec", None)

    enriched_ui_schema = deepcopy(TEST_UI_SCHEMA)
    enriched_ui_schema["elements"] = [
        elem for elem in enriched_ui_schema["elements"] if elem.get("scope") != "#/properties/spec"
    ]

    payload = {"ui_schema": enriched_ui_schema, "json_schema": enriched_schema, "form_data": {}}
    return JSONResponse(content=payload)


@router.get("/test/new/{testType}/form/", summary="Return schema for the relevant test type")
@version(1)
def retrieve_form(testType: str):
    schema = TEST_SCHEMAS.get(testType)
    return JSONResponse(content=schema if schema else {})


@router.get(
    "/test/{item_id}/form/",
    summary="Get the JSON Data and form data identified by the uuid-slug",
)
@version(1)
def get_existing_form(item_id: str, edit: bool = False):
    try:
        response = backend.get_datatype(datatype=DataTypes.TEST, item_id=item_id)
        response_json = response.json
        response_json = {
            k: v for k, v in response_json.items() if v is not None
        }  # Need to remove null fields

        response_json["name"] = response.name  # Adding "name" since it's not present in the json
    except HTTPException:
        raise HTTPException(status_code=404, detail=f"Test with id: {item_id} not found")

    # Flatten the nested spec structure back to form format
    if "spec" in response_json and isinstance(response_json["spec"], dict):
        # Extract spec fields into the main object
        spec_data = response_json.pop("spec")
        response_json.update(spec_data)

    # Get the test type and schema version from the existing data
    test_type = response_json.get("type")
    schema_version = response_json.get("schema")  # This is the numeric version (1, 2, 6, 7, etc.)

    if not test_type or schema_version is None:
        # Fallback to generic schema if no type or schema version specified
        tests = [
            (n, s["label"])
            for n, s in TEST_SCHEMAS.items()
            if s.get("json-forms-compatible", False)
        ]
        # tests = fetch_pscheduler_test_list()
        enriched_schema = deepcopy(TEST_SCHEMA)
        enriched_schema["properties"]["type"]["oneOf"] = [
            {"const": name, "title": label} for name, label in tests
        ]

        payload = {
            "ui_schema": TEST_UI_SCHEMA,
            "json_schema": enriched_schema,
            "form_data": response_json,
        }
        return JSONResponse(content=payload)

    # Get the full test schema by calling retrieve_form
    test_schema_response = retrieve_form(test_type)
    # The response is a JSONResponse, so we need to decode it properly
    full_test_schema = json.loads(test_schema_response.body.decode("utf-8"))

    # # If in edit mode, return the full schema and let frontend handle version logic
    # if edit:
    #     print("Edit mode - returning full schema for frontend to handle versions")
    #     # Add the version field to form data so frontend knows which version to load
    #     response_json["version"] = str(schema_version)

    #     payload = {
    #         "ui_schema": full_test_schema["ui_schema"],
    #         "json_schema": full_test_schema["json_schema"],
    #         "form_data": response_json,
    #         "spec": full_test_schema["spec"],  # Include full spec with all versions
    #     }
    #     return JSONResponse(content=payload)

    # Readonly mode - build specific version schema
    versions_json = full_test_schema["spec"]["jsonschema"]["versions"]
    versions_ui = full_test_schema["spec"]["uischema"]["versions"]

    # versions is a list: index 0 is None, index N is version N
    schema_version_key = int(schema_version)

    version_jsonschema = (
        versions_json[schema_version_key] if 0 < schema_version_key < len(versions_json) else None
    )
    version_uischema = (
        versions_ui[schema_version_key] if 0 < schema_version_key < len(versions_ui) else None
    )

    if not version_jsonschema or not version_uischema:
        raise HTTPException(
            status_code=400, detail=f"Version {schema_version} not found for test type {test_type}"
        )

    # Build the enriched schema by merging base schema with version-specific schema
    tests = [
        (n, s["label"]) for n, s in TEST_SCHEMAS.items() if s.get("json-forms-compatible", False)
    ]
    # tests = fetch_pscheduler_test_list()
    base_schema = deepcopy(TEST_SCHEMA)
    base_schema["properties"]["type"]["oneOf"] = [
        {"const": name, "title": label} for name, label in tests
    ]

    # Merge version-specific properties into base schema
    base_schema["properties"].update(version_jsonschema["properties"])

    # Merge required fields
    if "required" in version_jsonschema:
        base_schema["required"] = list(
            set(base_schema.get("required", []) + version_jsonschema["required"])
        )

    # Build the enriched UI schema
    base_ui_schema = deepcopy(TEST_UI_SCHEMA)

    # Find the Group element in the layout and update it
    for element in base_ui_schema["elements"]:
        if element.get("type") == "Group" and "rule" in element:
            # Set the condition to match the current test type
            element["rule"]["condition"]["schema"]["const"] = test_type
            # Replace the group's elements with the version-specific UI elements
            element["elements"] = version_uischema["elements"]
            add_locked_version_field(base_schema, element, response_json, schema_version)
            break

    payload = {
        "ui_schema": base_ui_schema,
        "json_schema": base_schema,
        "form_data": response_json,
    }
    return JSONResponse(content=payload)
