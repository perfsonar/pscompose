from copy import deepcopy
from typing import Dict, List, Optional
from fastapi import Body
from fastapi_versioning import version
from sqlalchemy.exc import IntegrityError
from fastapi import APIRouter, HTTPException, Header
from pscompose.backends.postgres import backend
from pscompose.schemas import DataTableBase, DataTableUpdate
from pscompose.logger import logger
from pscompose.validation_errors import describe_validation_error
from pydantic import ValidationError

# from pscompose.auth import auth_check
# from pscompose.settings import TOKEN_SCOPES
# from pscompose.models import User
from pscompose.auth.basic import backend as backend_user


def generate_router(datatype: str):
    """
    Generates a FastAPI router with list and item-specific endpoints for a given datatype.

    :param datatype: The name of the datatype (e.g., "template", "host").
    :return: A FastAPI router.
    """

    router = APIRouter(tags=[f"{datatype}"])

    def sanitize_input(data):
        return data

    router.sanitize = sanitize_input

    # Endpoint for retrieving all records of a given datatype (e.g., GET /template/)
    # List endpoint (e.g., GET /template/)
    @router.get(f"/{datatype}/", summary=f"List all {datatype}s")
    @version(1)
    def list_items():
        rows = backend.get_results(datatype=datatype)
        return rows

    # List endpoints with favorites sorted first
    @router.get(
        f"/{datatype}/favorites/{{username}}/",
        summary=f"List all {datatype}s with user's favorites sorted first",
    )
    @version(1)
    def list_items_favs(
        username: str,
    ):
        try:
            db_user = backend_user.query(username=username)[0]
        except Exception:
            raise HTTPException(status_code=422)

        rows = backend.get_results(datatype=datatype)

        favorite_ids = set(getattr(db_user, "favorites", []))
        favorites_first = sorted(rows, key=lambda item: 0 if item.id in favorite_ids else 1)

        return favorites_first

    # Endpoint for CREATING a new record
    # Create endpoint (e.g., POST /template/)
    @router.post(f"/{datatype}/", summary=f"Create a new {datatype}")
    @version(1)
    def create_item(
        data=Body(...),
        # user: User = Security(auth_check, scopes=[TOKEN_SCOPES["admin"]]),
        isImport: Optional[bool] = Header(default=None, alias="X-Import"),
        conflictResolve: Optional[str] = Header(default=None, alias="X-Conflict"),
        orphanBool: Optional[bool] = Header(default=None, alias="X-Orphan"),
    ):
        try:
            response = _create_item(data, isImport, conflictResolve, orphanBool)
            result = {"message": f"{datatype} created successfully", "id": response.id}
            if hasattr(response, "orphans") and response.orphans:
                result["orphans"] = response.orphans
            return result
        except HTTPException as e:
            # already has the right status (e.g. 422 for invalid data); pass it through
            logger.warning(f"create_item {datatype} failed ({e.status_code}): {e.detail}")
            raise
        except Exception as e:
            logger.error(f"Unhandled error in create_item {datatype}: {str(e)}", exc_info=True)
            raise HTTPException(status_code=500, detail="Internal server error")

    def _create_item(
        data,
        isImport: Optional[bool] = False,
        conflictResolve: Optional[str] = "keep_both",
        orphanBool: Optional[bool] = False,
    ):
        """
        Internal create_item
        """
        # TODO: Check if datatype with name already exists -> error (or do this in frontend?)

        if isImport:
            try:
                return router.create_import_template(data, conflictResolve, orphanBool)
            except HTTPException:
                raise
            except Exception:
                logger.exception(f"Unexpected error importing {datatype}")
                raise HTTPException(status_code=500, detail=f"Could not import the {datatype}.")
        sanitized_data = router.sanitize(data)

        # Convert sanitized dict into a proper DataTableBase object
        try:
            data = DataTableBase(**sanitized_data)
        except ValidationError as e:
            message, details = describe_validation_error(datatype, e, sanitized_data.get("json"))
            logger.warning(f"Invalid {datatype} rejected on create:\n{details}")
            raise HTTPException(status_code=422, detail=message)

        if backend.name_taken(datatype, data.name):
            raise HTTPException(
                status_code=409, detail=f"{datatype} named '{data.name}' already exists."
            )

        # TODO: Fix the created_by and last_edited_by
        try:
            response = backend.create_datatype(
                ref_set=data.ref_set,
                datatype=datatype,
                json=data.json_data.dict(by_alias=True),
                name=data.name,
                created_by=data.created_by,
                # created_by=user.name,
                last_edited_by=data.last_edited_by,
                # last_edited_by=user.name,
            )
            return response
        except IntegrityError:
            logger.exception(f"Integrity error creating {datatype}")
            raise HTTPException(
                status_code=400,
                detail=f"Could not save the {datatype}: it conflicts with existing data.",
            )
        except HTTPException:
            raise
        except Exception:
            logger.exception(f"Unexpected error creating {datatype}")
            raise HTTPException(status_code=500, detail=f"Could not save the {datatype}.")

    router._create_item = _create_item

    # Endpoint for UPDATING an existing record
    # Update endpoint (e.g., PUT /template/uuid-slug/)
    @router.put(f"/{datatype}/{{item_id}}/", summary=f"Update a {datatype}")
    @version(1)
    def update_item(
        item_id: str,
        updated_data=Body(...),
        # user: User = Security(auth_check, scopes=[TOKEN_SCOPES["admin"]]),
    ):
        return _update_item(item_id, updated_data)

    def _update_item(item_id, updated_data):
        """
        Internal update_item
        """
        sanitized_data = router.sanitize(updated_data)

        try:
            updated_data = DataTableUpdate(**sanitized_data)
        except ValidationError as e:
            message, details = describe_validation_error(datatype, e, sanitized_data.get("json"))
            logger.warning(f"Invalid {datatype} {item_id} rejected on update:\n{details}")
            raise HTTPException(status_code=422, detail=message)

        if updated_data.name is not None and backend.name_taken(
            datatype, updated_data.name, exclude_id=item_id
        ):
            raise HTTPException(
                status_code=409, detail=f"A {datatype} named '{updated_data.name}' already exists."
            )

        existing_result = backend.get_datatype(datatype=datatype, item_id=item_id)
        if not existing_result:
            raise HTTPException(
                status_code=404, detail=f"{datatype.capitalize()} with ID {item_id} not found"
            )

        response = backend.update_datatype(
            existing_result=existing_result, updated_data=updated_data
        )
        return response

    router._update_item = _update_item

    # Endpoint for DELETING an existing record
    # Delete endpoint (e.g., DELETE /template/)
    @router.delete(f"/{datatype}/{{item_id}}/", summary=f"Delete a {datatype}")
    @version(1)
    def delete_item(
        item_id: str,
        # user: User = Security(auth_check, scopes=[TOKEN_SCOPES["admin"]]),
    ):
        logger.debug("Deleting item with ID:", item_id)

        # Find all ref_set references to this item_id and remove them
        # Also, update the JSON
        cleanup_response = backend.remove_references(item_id)  # noqa: F841

        existing_item = backend.get_datatype(datatype=datatype, item_id=item_id)
        if not existing_item:
            raise HTTPException(
                status_code=404, detail=f"{datatype.capitalize()} with ID {item_id} not found"
            )

        response = backend.delete_datatype(existing_item)
        logger.debug("Delete response:", response)
        return response

    # Endpoint for retrieving a specific item by ID
    @router.get(
        f"/{datatype}/{{item_id}}/", summary=f"Retrieve a specific {datatype} record by its ID"
    )
    def get_item(item_id: str):
        try:
            response = backend.get_datatype(datatype=datatype, item_id=item_id)
        except HTTPException:
            raise HTTPException(
                status_code=404, detail=f"{datatype.capitalize()} with id: {item_id} not found"
            )
        return response

    # Endpoint for retrieving list of records which reference a particular item
    @router.get(
        f"/{datatype}/{{item_id}}/find/",
        summary="Retrieve the records which reference a particular record",
    )
    def find_records(item_id: str):
        try:
            response = backend.find_records(target_id=item_id)
        except HTTPException:
            raise HTTPException(status_code=404, detail="Error in finding records")
        return response

    return router


# Helper function to ensure unique items while preserving order
def _unique_keep_order(seq):
    """Return a new list with duplicate items removed while preserving order."""
    seen, out = set(), []
    for item in seq:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def enrich_schema(base_schema: Dict, updates: Dict[str, List]) -> Dict:
    """
    Enrich a JSON schema by injecting 'oneOf' options for multiple properties at once.

    Args:
        base_schema: JSON schema to enrich.
        updates: Mapping of property name -> rows list
                 (e.g., {"group": groups, "addresses": address_rows})

    Returns:
        Updated copy of the schema.
    """
    schema_copy = deepcopy(base_schema)

    def inject_items(props: Dict, prop_name: str, rows: List):
        """Inject oneOf entries for a single property."""

        if prop_name not in props:
            return

        prop_def = props[prop_name]

        # Determine where the 'oneOf' list lives
        if prop_def.get("type") == "array":
            items = prop_def.get("items")
            if not items or "oneOf" not in items:
                return
            oneof_target = items["oneOf"]
        else:
            if "oneOf" not in prop_def:
                prop_def["oneOf"] = []
            oneof_target = prop_def["oneOf"]

        # Clear existing options
        oneof_target.clear()

        # Handle empty rows
        if not rows:
            oneof_target.append({"const": "", "title": "No options available"})
            return

        # Prepare unique IDs and labels
        ids = _unique_keep_order([str(row.id) for row in rows])
        labels = [str(row.name) for row in rows if str(row.id) in ids]

        for id_, label in zip(ids, labels):
            oneof_target.append({"const": id_, "title": label})

    def walk(node: Dict):
        """Recursively walk the schema and inject into any properties block found."""
        if not isinstance(node, dict):
            return

        if "properties" in node:
            for prop_name, rows in updates.items():
                if prop_name not in node["properties"]:
                    for prop_def in node["properties"].values():
                        # print('prop_def: ', prop_def)
                        walk(prop_def)
                else:
                    inject_items(node["properties"], prop_name, rows)

        # Recurse into known schema keywords that can contain nested schemas
        for key in ("items", "then", "else", "if", "additionalProperties"):
            if key in node:
                walk(node[key])

        for key in ("allOf", "anyOf", "oneOf"):
            for branch in node.get(key, []):
                walk(branch)

    walk(schema_copy)

    return schema_copy


def add_locked_version_field(schema: Dict, group: Dict, form_data: Dict, schema_version) -> None:
    """
    Show the saved schema version as a locked Version dropdown at the top of the type's group.

    Used by the existing-record forms (readonly and edit), which are built for a single version.
    """
    saved_version = int(schema_version)
    schema["properties"]["version"] = {
        "type": "integer",
        "title": "Version",
        "oneOf": [{"const": saved_version, "title": str(saved_version)}],
    }
    version_control = {
        "type": "Control",
        "scope": "#/properties/version",
        "customComponent": "ps-select",
        "options": {"readonly": True},
    }
    group["elements"] = [version_control] + group["elements"]
    form_data["version"] = saved_version
