"""
Folder management routes - create, list, rename, delete (dept scoped)
Folder are DynamoDB only concept. S3 objects use flat UUID keys and are
unaffected by folder operations

Routes:
    POST /folders
    GET /folders
    PATCH /folders/{id}/rename
    DELETE /fodlers/{id}
"""

import asyncio
import uuid
import logging
import bcrypt
from botocore.exceptions import ClientError
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from pydantic import BaseModel

import dynamodb_client
import s3_client
from config import MAX_LOCKED_FILE_BYTES
from dependencies import can_manage_locked, get_current_employee
from folder_locks import (
    find_locked_ancestor,
    folder_gate_id,
    folders_by_id,
    require_locked_folder_access,
    subtree_folder_ids,
    validate_lock_fields,
)

router = APIRouter(prefix="/folders", tags=["folders"])
logger = logging.getLogger(__name__)


class CreateFolderRequest(BaseModel):
    name: str
    parent_folder_id: str | None = None


class RenameFolderRequest(BaseModel):
    name: str


class LockFolderRequest(BaseModel):
    verifier: str
    kdf_salt: str
    kdf_iterations: int


def _audit_create_folder(department: str, employee: dict, folder_id: str, name: str):
    """Runs after the response is sent; a failure is logged and never fails the request."""
    try:
        dynamodb_client.create_audit_log_entry(
            department=department,
            action="create_folder",
            actor_email=employee["email"],
            target_type="folder",
            target_id=folder_id,
            target_name=name,
        )
    except ClientError as e:
        logger.error(
            "Audit log failed for create folder %s: %s", folder_id, e, exc_info=True
        )


@router.post("")
def create_folder(
    body: CreateFolderRequest,
    background: BackgroundTasks,
    employee: dict = Depends(get_current_employee),
):
    """
    Create new folder for authenticated employee dept
    """
    department = employee["department"]
    name = body.name.strip()

    if not name:
        raise HTTPException(status_code=400, detail="Folder name cannot empty")

    folder_id = str(uuid.uuid4())
    try:
        folder = dynamodb_client.create_folder(
            department=department,
            folder_id=folder_id,
            name=name,
            created_by=employee["email"],
            parent_folder_id=body.parent_folder_id,
        )
    except ClientError as e:
        logger.error("Dynamo DB create folder failed: %s", e, exc_info=True)
        raise HTTPException(status_code=503, detail="Failed to create folder")

    background.add_task(_audit_create_folder, department, employee, folder_id, name)
    return folder


@router.get("")
def list_folders(
    parent_folder_id: str | None = Query(default=None),
    flat: bool = Query(default=False),
    employee: dict = Depends(get_current_employee),
):
    """
    List all folders in the authenticated employe's department
    """
    department = employee["department"]
    try:
        folders = dynamodb_client.get_folders_by_department(
            department, parent_folder_id=parent_folder_id, flat=flat
        )
    except ClientError as e:
        logger.error("Dynamo DB get folder failed: %s", e, exc_info=True)
        raise HTTPException(status_code=503, detail="Failed to retrieve folders")

    try:
        creator_emails = {f["created_by"] for f in folders if f.get("created_by")}
        names = dynamodb_client.get_employee_names(creator_emails)
        for f in folders:
            f["created_by_name"] = names.get(f.get("created_by"), f.get("created_by"))
    except ClientError as e:
        logger.error("Dynamo DB resolve creator names failed: %s", e, exc_info=True)
        for f in folders:
            f["created_by_name"] = f.get("created_by")
    return {"department": department, "folders": folders}


@router.patch("/{folder_id}/rename")
def rename_folder(
    folder_id: str,
    body: RenameFolderRequest,
    employee: dict = Depends(get_current_employee),
):
    """
    Rename folder only patch display name
    """
    department = employee["department"]
    name = body.name.strip()

    if not name:
        raise HTTPException(status_code=400, detail="FOlder name cannot be empty")
    try:
        folder = dynamodb_client.get_folder(department, folder_id)
    except ClientError as e:
        logger.error("DynamoDB get folder failed: %s", e, exc_info=True)
        raise HTTPException(status_code=503, detail="Failed to rename folder")
    if folder is None:
        raise HTTPException(status_code=404, detail="Folder not found")
    require_locked_folder_access(folder, employee, "rename")
    try:
        dynamodb_client.rename_folder(
            department, folder_id, name, modified_by=employee["email"]
        )
    except ClientError as e:
        logger.error("DynamoDB rename folder failed: %s", e, exc_info=True)
        raise HTTPException(status_code=503, detail="Failed to rename folder")

    try:
        dynamodb_client.create_audit_log_entry(
            department=department,
            action="rename_folder",
            actor_email=employee["email"],
            target_type="folder",
            target_id=folder_id,
            target_name=name,
        )
    except ClientError as e:
        logger.error(
            "Audit log failed for rename folder %s: %s", folder_id, e, exc_info=True
        )

    return {"folder_id": folder_id, "name": name}


@router.delete("/{folder_id}")
def delete_folder(
    folder_id: str,
    employee: dict = Depends(get_current_employee),
):
    """
    Delete a folder & cascade-delete all documents inside it.

    Order operation
        1. Fetch all doc in folder
        2. Delete each file S3 object
        3. Delete each file's DynamoDB record
        4. Delete folder record itself
    """
    department = employee["department"]
    files_deleted = 0
    try:
        all_folder_ids = [folder_id] + dynamodb_client.get_all_subfolder_ids(
            department, folder_id
        )

        by_id = folders_by_id(department)
        locked_ids = [fid for fid in all_folder_ids if by_id.get(fid, {}).get("is_locked")]
        for fid in locked_ids:
            require_locked_folder_access(by_id[fid], employee, "delete")

        # A locked file inside may belong to someone else: refuse before deleting anything.
        files_by_folder = {
            fid: dynamodb_client.get_documents_by_department(department, folder_id=fid)
            for fid in all_folder_ids
        }
        for files in files_by_folder.values():
            for file in files:
                if not can_manage_locked(file, employee):
                    raise HTTPException(
                        status_code=403,
                        detail=(
                            "This folder holds a locked file that belongs to someone "
                            "else. Only its owner or an administrator can delete it."
                        ),
                    )

        for fid in all_folder_ids:
            files = files_by_folder[fid]
            for file in files:
                s3_client.delete_file_by_key(file["s3_key"])
                dynamodb_client.delete_document(department, file["file_id"])
                if file.get("is_locked"):
                    try:
                        dynamodb_client.delete_file_password(
                            department, file["file_id"]
                        )
                    except ClientError as e:
                        logger.error(
                            "Failed to delete file password for %s: %s",
                            file["file_id"],
                            e,
                            exc_info=True,
                        )
                files_deleted += 1

        for fid in reversed(all_folder_ids):
            dynamodb_client.delete_folder(department, fid)
        for fid in locked_ids:
            try:
                dynamodb_client.delete_file_password(department, folder_gate_id(fid))
            except ClientError as e:
                logger.error(
                    "Failed to delete folder password for %s: %s", fid, e, exc_info=True
                )
    except ClientError as e:
        logger.error(
            "delete folder failed for %s/%s: %s",
            department,
            folder_id,
            e,
            exc_info=True,
        )
        raise HTTPException(status_code=500, detail="Failed to delete folder")

    try:
        dynamodb_client.create_audit_log_entry(
            department=department,
            action="delete_folder",
            actor_email=employee["email"],
            target_type="folder",
            target_id=folder_id,
            details=f"deleted {len(all_folder_ids)} folder(s) and {files_deleted} file(s)",
        )
    except ClientError as e:
        logger.error(
            "Audit log failed for delete folder %s: %s", folder_id, e, exc_info=True
        )

    return {
        "folder_id": folder_id,
        "deleted": True,
        "folders_deleted": len(all_folder_ids),
    }


# ---------------------------------------------------------------- lock a folder
#
# Locking a folder that already holds files is done in three steps, so a folder is
# never "locked" while plaintext files are still inside it:
#   1. GET  /folders/{id}/lock-plan   which files still have to be encrypted
#   2. the browser encrypts each of them with the folder password and sends each to
#      POST /documents/{file_id}/lock (the existing lock-a-file route)
#   3. POST /folders/{id}/lock        re-checks that nothing is left, then marks the
#      folder locked and stores bcrypt(verifier) under FilePasswords "folder#<id>"
# If the browser stops half way the folder simply stays unlocked; the files that were
# already locked keep their own password.


def _lock_plan(department: str, folder_id: str, employee: dict) -> tuple[dict, list[dict], int]:
    """Check that employee may lock this folder. Returns (folder, files to lock, already locked)."""
    by_id = folders_by_id(department)
    folder = by_id.get(folder_id)
    if folder is None:
        raise HTTPException(status_code=404, detail="Folder not found")
    if folder.get("created_by") != employee["email"]:
        raise HTTPException(
            status_code=403, detail="Only the person who created this folder can lock it"
        )
    if folder.get("is_locked"):
        raise HTTPException(status_code=409, detail="This folder is already locked")
    if find_locked_ancestor(department, folder.get("parent_folder_id"), by_id) is not None:
        raise HTTPException(
            status_code=409, detail="This folder is inside a locked folder, which already protects it"
        )
    ids = subtree_folder_ids(by_id, folder_id)
    if any(by_id[fid].get("is_locked") for fid in ids if fid != folder_id):
        raise HTTPException(
            status_code=409, detail="A folder inside this one is already locked"
        )

    files: list[dict] = []
    for fid in ids:
        files.extend(dynamodb_client.get_documents_by_department(department, folder_id=fid))
    unlocked = [f for f in files if not f.get("is_locked")]

    others = [f for f in unlocked if f.get("uploaded_by") != employee["email"]]
    if others:
        raise HTTPException(
            status_code=409,
            detail=(
                f"{len(others)} file(s) in this folder were uploaded by someone else, so "
                "the folder cannot be locked. They need to lock or remove their files first."
            ),
        )
    too_big = [f for f in unlocked if f.get("file_size", 0) > MAX_LOCKED_FILE_BYTES]
    if too_big:
        raise HTTPException(
            status_code=409,
            detail=(
                f"{len(too_big)} file(s) are over the {MAX_LOCKED_FILE_BYTES // (1024 * 1024)}MB "
                "limit for locked files. Move or delete them first."
            ),
        )
    return folder, unlocked, len(files) - len(unlocked)


@router.get("/{folder_id}/lock-plan")
def lock_folder_plan(
    folder_id: str,
    employee: dict = Depends(get_current_employee),
):
    """The files that still have to be encrypted before this folder can be locked."""
    department = employee["department"]
    try:
        _, unlocked, already_locked = _lock_plan(department, folder_id, employee)
    except ClientError as e:
        logger.error("Lock plan failed for %s: %s", folder_id, e, exc_info=True)
        raise HTTPException(status_code=503, detail="Failed to check the folder")
    return {
        "folder_id": folder_id,
        "files": [
            {
                "file_id": f["file_id"],
                "display_name": f["display_name"],
                "file_size": f.get("file_size", 0),
            }
            for f in unlocked
        ],
        "already_locked": already_locked,
    }


@router.post("/{folder_id}/lock")
async def lock_folder(
    folder_id: str,
    body: LockFolderRequest,
    background: BackgroundTasks,
    employee: dict = Depends(get_current_employee),
):
    """
    Finish locking a folder: every file in it (and its subfolders) must already be
    encrypted. Only the person who created the folder may do this. The password never
    reaches the server; it gets the verifier and the public key-derivation settings.
    """
    department = employee["department"]
    validate_lock_fields(body.verifier, body.kdf_salt, body.kdf_iterations)

    try:
        folder, unlocked, _ = await asyncio.to_thread(
            _lock_plan, department, folder_id, employee
        )
    except ClientError as e:
        logger.error("Lock check failed for %s: %s", folder_id, e, exc_info=True)
        raise HTTPException(status_code=503, detail="Failed to lock the folder")
    if unlocked:
        raise HTTPException(
            status_code=409,
            detail=(
                f"{len(unlocked)} file(s) in this folder are not locked yet "
                "(a new file may have been added). Try again."
            ),
        )

    verifier_hash = await asyncio.to_thread(
        lambda: bcrypt.hashpw(body.verifier.encode("ascii"), bcrypt.gensalt()).decode("ascii")
    )
    gate_id = folder_gate_id(folder_id)
    try:
        await asyncio.to_thread(
            dynamodb_client.create_file_password,
            department,
            gate_id,
            verifier_hash,
            "",
            employee["email"],
        )
    except ClientError as e:
        logger.error("Folder password failed for %s: %s", folder_id, e, exc_info=True)
        raise HTTPException(status_code=503, detail="Failed to lock the folder")

    try:
        await asyncio.to_thread(
            dynamodb_client.lock_folder,
            department,
            folder_id,
            {
                "version": 1,
                "kdf": "PBKDF2-SHA256",
                "iterations": body.kdf_iterations,
                "salt": body.kdf_salt,
            },
            employee["email"],
        )
    except ClientError as e:
        try:
            dynamodb_client.delete_file_password(department, gate_id)
        except ClientError:
            logger.error("Rollback failed - orphaned folder password %s", folder_id)
        if e.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            raise HTTPException(status_code=409, detail="This folder is already locked")
        logger.error("DynamoDB lock folder failed for %s: %s", folder_id, e, exc_info=True)
        raise HTTPException(status_code=503, detail="Failed to lock the folder")

    background.add_task(_audit_lock_folder, department, employee, folder_id, folder.get("name", ""))
    return {"folder_id": folder_id, "is_locked": True}


def _audit_lock_folder(department: str, employee: dict, folder_id: str, name: str):
    try:
        dynamodb_client.create_audit_log_entry(
            department=department,
            action="lock_folder",
            actor_email=employee["email"],
            target_type="folder",
            target_id=folder_id,
            target_name=name,
        )
    except ClientError as e:
        logger.error("Audit log failed for lock folder %s: %s", folder_id, e, exc_info=True)
