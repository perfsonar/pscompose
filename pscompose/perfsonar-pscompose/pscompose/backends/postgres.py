from fastapi import HTTPException
from sqlalchemy import func
from pscompose.db_session import Session
from pscompose.logger import logger
from pscompose.models import DataTable, engine
from pscompose.schemas import DataTableBase
from pscompose.validation_errors import describe_validation_error
from pydantic import ValidationError


class PostgresBackend:
    """
    This class is intended to provide connectivity to a postgreSQL database.
    Specifically, the table that stores all the data outside of users
    """

    def __init__(self):
        DataTable.__table__.create(bind=engine, checkfirst=True)
        # scoped_session proxy: each request transparently gets its own session
        self.session = Session

    def _recover_session(self):
        """Roll back or discard the session when it's left in a broken state."""
        try:
            self.session.rollback()
        except Exception:
            Session.remove()

    def create_datatype(self, ref_set, datatype, json, name, created_by, last_edited_by):
        try:
            new_type = DataTable(
                ref_set=ref_set,
                type=datatype,
                json=json,
                name=name,
                created_by=created_by,
                last_edited_by=last_edited_by,
                # created_at = created_at,
                # last_edited_at = last_edited_at,
                # url = url
            )
            self.session.add(new_type)
            self.session.commit()
            return new_type
        except Exception:
            logger.exception(f"Unexpected error creating {datatype}")
            self._recover_session()
            raise HTTPException(status_code=500, detail=f"Could not save the {datatype}.")

    def update_datatype(self, existing_result, updated_data):
        try:
            updated_dict = updated_data.dict(exclude_unset=True, by_alias=True)
            for field, value in updated_dict.items():
                setattr(existing_result, field, value)

            try:
                # Validate the full ORM object
                DataTableBase.from_orm(existing_result)
            except ValidationError as ve:
                message, details = describe_validation_error(
                    existing_result.type, ve, json_data=existing_result.json
                )
                logger.warning(
                    f"Invalid {existing_result.type} {existing_result.id} rejected on update:\n"
                    f"{details}"
                )
                self._recover_session()
                raise HTTPException(status_code=422, detail=message)

            self.session.commit()
            self.session.refresh(existing_result)

            return {
                "id": existing_result.id,
                "type": existing_result.type,
                "name": existing_result.name,
                "json": existing_result.json,
                "ref_set": existing_result.ref_set,
                "last_edited_by": existing_result.last_edited_by,
                "last_edited_at": existing_result.last_edited_at,
            }
        except HTTPException:
            # already has the right status (e.g. 422 for invalid data); pass it through
            raise
        except Exception:
            logger.exception(
                f"Unexpected error updating {existing_result.type} {existing_result.id}"
            )
            self._recover_session()
            raise HTTPException(
                status_code=500, detail=f"Could not save the {existing_result.type}."
            )

    def delete_datatype(self, res):
        try:
            self.session.delete(res)
            self.session.commit()
            return {"message": f"Record with {res.id} deleted successfully"}
        except Exception:
            logger.exception(f"Unexpected error deleting {res.type} {res.id}")
            self._recover_session()
            raise HTTPException(status_code=500, detail=f"Could not delete the {res.type}.")

    def find_records(self, target_id):
        """
        Find all records in the database where the ref_set contains the given target_id.
        """
        try:
            # Query to find records where target_id is in ref_set
            query = (
                self.session.query(DataTable)
                .filter(DataTable.ref_set.any(target_id))
                .order_by(DataTable.created_at.desc())
            )
            results = query.all()
            return results
        except Exception:
            logger.exception(f"Unexpected error finding records that reference {target_id}")
            self._recover_session()
            raise HTTPException(status_code=500, detail="Could not look up related records.")

    def update_json(self, obj, target_id):
        """
        Recursively remove all references to target_id in:
            - dicts with 'name': target_id
            - lists of dicts
            - lists of strings/IDs
        """
        if isinstance(obj, dict):
            new_dict = {}
            for k, v in obj.items():
                new_dict[k] = self.update_json(v, target_id)
            return new_dict
        elif isinstance(obj, list):
            new_list = []
            for item in obj:
                if isinstance(item, dict) and item.get("name") == target_id:
                    continue
                elif isinstance(item, str) and item == target_id:
                    continue
                else:
                    new_list.append(self.update_json(item, target_id))
            return new_list
        else:
            return obj

    def remove_references(self, target_id: str):
        """
        Remove target_id from all ref_set arrays and the JSON where it appears
        """
        try:
            records = self.find_records(target_id)
            for record in records:
                # Remove from JSON recursively
                if isinstance(record.json, dict):
                    cleaned_json = self.update_json(record.json, target_id)
                    if "name" in cleaned_json:
                        del cleaned_json["name"]
                    record.json = cleaned_json

                    try:
                        # Validate the full ORM object
                        DataTableBase.from_orm(record)
                    except ValidationError as ve:
                        self._recover_session()
                        raise HTTPException(
                            status_code=422,
                            detail=f"Cleanup would invalidate record {record.id}: {ve.errors()}",
                        )

                if target_id in record.ref_set:
                    record.ref_set.remove(target_id)

                print(f"Updated record {record.id}, updated ref_set:", record.ref_set)
                print(f"Updated record {record.id}, updated json:", record.json)

            self.session.commit()
            return {"message": f"Removed {target_id} from {len(records)} record(s)"}
        except HTTPException:
            raise
        except Exception:
            logger.exception(f"Unexpected error removing references to {target_id}")
            self._recover_session()
            raise HTTPException(
                status_code=500, detail="Could not remove references to this record."
            )

    def get_results(self, datatype):
        query = (
            self.session.query(DataTable)
            .filter_by(type=datatype)
            .order_by(DataTable.created_at.desc())
        )
        rows = query.all()
        return [row for row in rows]

    def get_datatype(self, datatype, item_id):
        query = self.session.query(DataTable).filter_by(type=datatype)
        if item_id:
            query = query.filter_by(id=item_id)

        result = query.first()
        if not result:
            raise HTTPException(status_code=404, detail=f"This {datatype} no longer exists.")
        else:
            return result

    def name_taken(self, datatype, name, exclude_id=None):
        """True if another record of this datatype already uses this name."""
        query = self.session.query(DataTable.id).filter_by(type=datatype, name=name)
        if exclude_id:
            query = query.filter(DataTable.id != exclude_id)  # ignore the record being edited
        return query.first() is not None

    def get_result_by_id(self, item_id: str):
        if item_id:
            row = self.session.query(DataTable).filter_by(id=item_id).first()
            return row if row else None
        else:
            return None

    def get_results_by_datatype_and_name(self, datatype, item_name: str):
        query = self.session.query(DataTable).filter_by(type=datatype)

        if item_name:
            query = query.filter(func.substring(DataTable.name, 1, len(item_name)) == item_name)

        return query.all()

    def get_results_by_ids(self, item_ids: list[str], limit: int = 3):
        query = self.session.query(DataTable).filter(DataTable.id.in_(item_ids)).limit(limit)
        rows = query.all()
        return [row for row in rows]

    def get_recently_edited(self, limit: int = 5):
        query = self.session.query(DataTable).order_by(DataTable.created_at.desc()).limit(limit)
        rows = query.all()
        return [row for row in rows]


backend = PostgresBackend()
