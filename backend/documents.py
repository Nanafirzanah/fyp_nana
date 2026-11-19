"""
Documents management routes - upload, list, download

Upload flow:
    file received
        1,. generate UUID as file_id
        2. S3 upload at '{department}/{file_uuid}'
        3, DynamoDB record created: {file_id, display_name, s3_key, .....}
"""

import os
import uuid
import io
import base64
import binascii
from datetime import datetime, timezone
import asyncio
import logging
import bcrypt
import dynamodb_client
import s3_client
from preview import preview_content_type

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    HTTPException,
    UploadFile,
    File,
    Form,
    Query,
)
from pydantic import BaseModel
from dependencies import get_current_employee, require_locked_access
from botocore.exceptions import ClientError
from config import (
    MAX_UPLOAD_SIZE_BYTES,
    MAX_LOCKED_FILE_BYTES,
    GCM_TAG_BYTES,
    MIN_KDF_ITERATIONS,
    MAX_KDF_ITERATIONS,
    UNLOCK_MAX_FAILED_ATTEMPTS,
    UNLOCK_LOCKOUT_SECONDS,
)

router = APIRouter(prefix="/documents", tags=["documents"])
logger = logging.getLogger(__name__)


CONTENT_TYPE_EXTENSIONS: dict[str, str] = {
    "application/pdf": ".pdf",
    "application/msword": ".doc",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/vnd.ms-excel": ".xls",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
    "text/csv": ".csv",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "text/plain": ".txt",
}


class RenameDocumentRequest(BaseModel):
    name: str


class UnlockRequest(BaseModel):
    verifier: str


class MoveItemsRequest(BaseModel):
    file_ids: list[str] = []
    folder_ids: list[str] = []
    destination_folder_id: str | None = None


@router.post("/upload")
async def upload_document(
    background: BackgroundTasks,
    file: UploadFile = File(...),
    folder_id: str | None = Query(default=None),
    employee: dict = Depends(get_current_employee),
):
    """
    Upload a document to the authenticated employee's department folder in S3 & Create metadata in DynamoDB

    folder_id query param is optional:
        None = file stores in root
        <uuid> = files stored in that folder
    """

    department = employee["department"]
    if not department:
        raise HTTPException(
            status_code=403, detail="No department assigned to this account."
        )

    # Cleaning display name
    display_name = os.path.basename(file.filename or "")
    if not display_name:
        raise HTTPException(status_code=400, detail="Invalid filename")

    file_id = str(uuid.uuid4())
    s3_key = f"{department}/{file_id}"
    content_type = file.content_type or "application/octet-stream"

    # Upload bytes to S3
    file_bytes = bytearray()
    chunk_size = 1024 * 1024
    while chunk := await file.read(chunk_size):
        file_bytes.extend(chunk)
        if len(file_bytes) > MAX_UPLOAD_SIZE_BYTES:
            raise HTTPException(
                status_code=413, detail="File exceeds 50MB upload limit."
            )
    file_bytes = bytes(file_bytes)
    # boto3 calls block, so run them in worker threads: otherwise one slow upload
    # would freeze the event loop and parallel uploads would queue behind it.
    try:
        await asyncio.to_thread(
            s3_client.upload_file_by_key,
            io.BytesIO(file_bytes),
            s3_key,
            content_type,
        )
    except ClientError as e:
        logger.error("S3 upload failed for %s: %s", s3_key, e, exc_info=True)
        raise HTTPException(status_code=503, detail="Failed to upload file to storage")

    try:
        # Write metadata to DynamoDB
        document = await asyncio.to_thread(
            dynamodb_client.create_document,
            department=department,
            file_id=file_id,
            display_name=display_name,
            s3_key=s3_key,
            uploaded_by=employee["email"],
            file_size=file.size or 0,
            content_type=content_type,
            folder_id=folder_id,
        )
    except ClientError as e:
        logger.error(
            "DynamoDB create document failed for %s: %s", file_id, e, exc_info=True
        )
        try:
            s3_client.delete_file_by_key(s3_key)
        except ClientError:
            logger.error("S3 rollback failed - orphaned key %s", s3_key)
        raise HTTPException(status_code=503, detail="Failed to save file record")

    # The audit entry is written after the response is sent (saves one AWS round trip).
    background.add_task(_audit, department, "upload", employee, file_id, display_name)

    return document


def _decode_b64(value: str, expected_len: int, field: str) -> bytes:
    """Decode strict base64 and require an exact byte length."""
    try:
        raw = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(status_code=400, detail=f"Invalid {field}")
    if len(raw) != expected_len:
        raise HTTPException(status_code=400, detail=f"Invalid {field}")
    return raw


def _hash_verifier(verifier: str) -> str:
    return bcrypt.hashpw(verifier.encode("ascii"), bcrypt.gensalt()).decode("ascii")


@router.post("/upload-locked")
async def upload_locked_document(
    background: BackgroundTasks,
    file: UploadFile = File(...),
    verifier: str = Form(...),
    kdf_salt: str = Form(...),
    kdf_iterations: int = Form(...),
    iv: str = Form(...),
    original_content_type: str = Form(...),
    folder_id: str | None = Query(default=None),
    employee: dict = Depends(get_current_employee),
):
    """
    Upload a file that the browser has already encrypted (AES-256-GCM).

    The body is ciphertext. The password and the AES key never reach the server;
    it only receives the verifier, which it stores as bcrypt(verifier) in
    FilePasswords, plus the public KDF parameters. Order: S3, FilePasswords,
    Documents - the file only appears in listings once everything is stored.
    """
    department = employee["department"]
    if not department:
        raise HTTPException(
            status_code=403, detail="No department assigned to this account."
        )

    display_name = os.path.basename(file.filename or "")
    if not display_name:
        raise HTTPException(status_code=400, detail="Invalid filename")

    _decode_b64(verifier, 32, "verifier")
    _decode_b64(kdf_salt, 16, "salt")
    _decode_b64(iv, 12, "iv")
    if not MIN_KDF_ITERATIONS <= kdf_iterations <= MAX_KDF_ITERATIONS:
        raise HTTPException(status_code=400, detail="Invalid key derivation settings")

    max_cipher_bytes = MAX_LOCKED_FILE_BYTES + GCM_TAG_BYTES
    cipher = bytearray()
    while chunk := await file.read(1024 * 1024):
        cipher.extend(chunk)
        if len(cipher) > max_cipher_bytes:
            raise HTTPException(
                status_code=413,
                detail=f"Locked files are limited to {MAX_LOCKED_FILE_BYTES // (1024 * 1024)}MB.",
            )
    cipher = bytes(cipher)
    if len(cipher) < GCM_TAG_BYTES:
        raise HTTPException(status_code=400, detail="Invalid encrypted file")
    plaintext_size = len(cipher) - GCM_TAG_BYTES

    real_content_type = (
        original_content_type
        if original_content_type in CONTENT_TYPE_EXTENSIONS
        else "application/octet-stream"
    )

    file_id = str(uuid.uuid4())
    s3_key = f"{department}/{file_id}"

    # bcrypt (CPU) and the S3 upload (network) are independent: run them together.
    hash_task = asyncio.create_task(asyncio.to_thread(_hash_verifier, verifier))
    try:
        await asyncio.to_thread(
            s3_client.upload_file_by_key,
            io.BytesIO(cipher),
            s3_key,
            "application/octet-stream",
        )
    except ClientError as e:
        logger.error("S3 upload failed for %s: %s", s3_key, e, exc_info=True)
        raise HTTPException(status_code=503, detail="Failed to upload file to storage")
    verifier_hash = await hash_task

    def rollback(password_saved: bool) -> None:
        if password_saved:
            try:
                dynamodb_client.delete_file_password(department, file_id)
            except ClientError:
                logger.error("Rollback failed - orphaned file password %s", file_id)
        try:
            s3_client.delete_file_by_key(s3_key)
        except ClientError:
            logger.error("S3 rollback failed - orphaned key %s", s3_key)

    try:
        await asyncio.to_thread(
            dynamodb_client.create_file_password,
            department,
            file_id,
            verifier_hash,
            iv,
            employee["email"],
        )
    except ClientError as e:
        logger.error("DynamoDB file password failed for %s: %s", file_id, e, exc_info=True)
        rollback(password_saved=False)
        raise HTTPException(status_code=503, detail="Failed to save file record")

    try:
        document = await asyncio.to_thread(
            dynamodb_client.create_document,
            department=department,
            file_id=file_id,
            display_name=display_name,
            s3_key=s3_key,
            uploaded_by=employee["email"],
            file_size=plaintext_size,
            content_type=real_content_type,
            folder_id=folder_id,
            lock_kdf={
                "version": 1,
                "kdf": "PBKDF2-SHA256",
                "iterations": kdf_iterations,
                "salt": kdf_salt,
            },
        )
    except ClientError as e:
        logger.error("DynamoDB create document failed for %s: %s", file_id, e, exc_info=True)
        rollback(password_saved=True)
        raise HTTPException(status_code=503, detail="Failed to save file record")

    background.add_task(
        _audit, department, "upload_locked", employee, file_id, display_name
    )

    return document


@router.post("/{file_id}/lock")
async def lock_existing_document(
    file_id: str,
    background: BackgroundTasks,
    file: UploadFile = File(...),
    verifier: str = Form(...),
    kdf_salt: str = Form(...),
    kdf_iterations: int = Form(...),
    iv: str = Form(...),
    employee: dict = Depends(get_current_employee),
):
    """
    Lock a file that was uploaded without a password. Only the person who
    uploaded it may do this.

    The browser downloads the plaintext, encrypts it (AES-256-GCM) and sends the
    ciphertext here with the verifier. Order: new S3 object, FilePasswords, then
    the Documents record switches to the new object (conditional, so it cannot
    race), and only then is the old plaintext object deleted. The key is never
    overwritten in place, so a failure cannot leave a half-encrypted file.
    """
    department = employee["department"]
    if not department:
        raise HTTPException(status_code=403, detail="No dept assigned to this acc.")

    document = await asyncio.to_thread(dynamodb_client.get_document, department, file_id)
    if document is None:
        raise HTTPException(status_code=404, detail="File not found")
    if document.get("is_locked"):
        raise HTTPException(status_code=409, detail="This file is already locked")
    if document.get("uploaded_by") != employee["email"]:
        raise HTTPException(
            status_code=403,
            detail="Only the person who uploaded this file can lock it",
        )

    _decode_b64(verifier, 32, "verifier")
    _decode_b64(kdf_salt, 16, "salt")
    _decode_b64(iv, 12, "iv")
    if not MIN_KDF_ITERATIONS <= kdf_iterations <= MAX_KDF_ITERATIONS:
        raise HTTPException(status_code=400, detail="Invalid key derivation settings")

    old_key = document["s3_key"]
    try:
        stored_size = await asyncio.to_thread(s3_client.get_object_size, old_key)
    except ClientError as e:
        logger.error("S3 head failed for %s: %s", old_key, e, exc_info=True)
        raise HTTPException(status_code=503, detail="Failed to read the stored file")
    if stored_size > MAX_LOCKED_FILE_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"Files over {MAX_LOCKED_FILE_BYTES // (1024 * 1024)}MB cannot be locked.",
        )

    cipher = bytearray()
    while chunk := await file.read(1024 * 1024):
        cipher.extend(chunk)
        if len(cipher) > MAX_LOCKED_FILE_BYTES + GCM_TAG_BYTES:
            raise HTTPException(status_code=413, detail="Encrypted file is too large")
    cipher = bytes(cipher)
    if len(cipher) != stored_size + GCM_TAG_BYTES:
        raise HTTPException(
            status_code=400,
            detail="The encrypted file does not match the stored file",
        )

    new_key = f"{department}/{uuid.uuid4()}"
    hash_task = asyncio.create_task(asyncio.to_thread(_hash_verifier, verifier))
    try:
        await asyncio.to_thread(
            s3_client.upload_file_by_key,
            io.BytesIO(cipher),
            new_key,
            "application/octet-stream",
        )
    except ClientError as e:
        logger.error("S3 upload failed for %s: %s", new_key, e, exc_info=True)
        raise HTTPException(status_code=503, detail="Failed to upload file to storage")
    verifier_hash = await hash_task

    def rollback(password_saved: bool) -> None:
        if password_saved:
            try:
                dynamodb_client.delete_file_password(department, file_id)
            except ClientError:
                logger.error("Rollback failed - orphaned file password %s", file_id)
        try:
            s3_client.delete_file_by_key(new_key)
        except ClientError:
            logger.error("S3 rollback failed - orphaned key %s", new_key)

    try:
        await asyncio.to_thread(
            dynamodb_client.create_file_password,
            department,
            file_id,
            verifier_hash,
            iv,
            employee["email"],
        )
    except ClientError as e:
        logger.error("DynamoDB file password failed for %s: %s", file_id, e, exc_info=True)
        rollback(password_saved=False)
        raise HTTPException(status_code=503, detail="Failed to lock the file")

    try:
        await asyncio.to_thread(
            dynamodb_client.lock_existing_document,
            department,
            file_id,
            new_key,
            {
                "version": 1,
                "kdf": "PBKDF2-SHA256",
                "iterations": kdf_iterations,
                "salt": kdf_salt,
            },
            employee["email"],
        )
    except ClientError as e:
        rollback(password_saved=True)
        if e.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            raise HTTPException(status_code=409, detail="This file is already locked")
        logger.error("DynamoDB lock failed for %s: %s", file_id, e, exc_info=True)
        raise HTTPException(status_code=503, detail="Failed to lock the file")

    # The file is now locked. Remove the old plaintext object; if that fails it is
    # reported so the owner knows a plaintext copy may remain.
    old_object_deleted = True
    try:
        await asyncio.to_thread(s3_client.delete_file_by_key, old_key)
    except ClientError as e:
        old_object_deleted = False
        logger.error("Old plaintext object %s was not deleted: %s", old_key, e, exc_info=True)

    background.add_task(_audit, department, "lock", employee, file_id, document["display_name"])

    return {
        "file_id": file_id,
        "s3_key": new_key,
        "is_locked": True,
        "old_object_deleted": old_object_deleted,
    }


@router.get("/list")
def list_documents(
    folder_id: str | None = Query(default=None),
    flat: bool = Query(default=False),
    employee: dict = Depends(get_current_employee),
):
    """
    List all documents in the authenticated employee's dept folder
    folder_id omitted at root level
    """
    department = employee["department"]
    if not department:
        raise HTTPException(status_code=403, detail="No dept assigned to this acc.")

    try:
        files = dynamodb_client.get_documents_by_department(
            department, folder_id=folder_id, flat=flat
        )
    except ClientError as e:
        logger.error("DynamoDB get documents failed: %s", e, exc_info=True)
        raise HTTPException(status_code=503, detail="Failed to retrieve documents")

    try:
        uploader_emails = {f["uploaded_by"] for f in files if f.get("uploaded_by")}
        names = dynamodb_client.get_employee_names(uploader_emails)
        for f in files:
            f["uploaded_by_name"] = names.get(
                f.get("uploaded_by"), f.get("uploaded_by")
            )
    except ClientError as e:
        logger.error("DynamoDB resolve uploader names failed: %s", e, exc_info=True)
        for f in files:
            f["uploaded_by_name"] = f.get("uploaded_by")

    return {"department": department, "folder_id": folder_id, "files": files}


@router.get("/view/{file_id}")
def view_document(
    file_id: str,
    background: BackgroundTasks,
    employee: dict = Depends(get_current_employee),
):
    """
    Short-lived URL that shows an unlocked file inline (PDF, image, text, CSV).
    Locked files cannot be viewed here: the browser decrypts them after unlock.
    """
    department = employee["department"]
    if not department:
        raise HTTPException(status_code=403, detail="No dept assigned")
    document = dynamodb_client.get_document(department, file_id)
    if document is None:
        raise HTTPException(status_code=404, detail="File not found")

    if document.get("is_locked"):
        raise HTTPException(
            status_code=403,
            detail="This file is locked. Unlock it with its password.",
        )

    content_type = preview_content_type(document["display_name"])
    if content_type is None:
        raise HTTPException(
            status_code=400, detail="Preview is not available for this file type"
        )

    try:
        url = s3_client.generate_view_url(document["s3_key"], content_type)
    except ClientError as e:
        logger.error(
            "S3 presign failed for %s: %s", document["s3_key"], e, exc_info=True
        )
        raise HTTPException(status_code=503, detail="Failed to generate preview link")

    background.add_task(_audit, department, "view", employee, file_id, document["display_name"])

    return {
        "file_id": file_id,
        "filename": document["display_name"],
        "content_type": content_type,
        "url": url,
    }


@router.get("/download/{file_id}")
def download_document(
    file_id: str,
    employee: dict = Depends(get_current_employee),
):
    """
    Generate a URL to download the file
    """
    department = employee["department"]
    if not department:
        raise HTTPException(status_code=403, detail="No dept assigned")
    document = dynamodb_client.get_document(department, file_id)
    if document is None:
        raise HTTPException(status_code=404, detail="File not found")

    if document.get("is_locked"):
        raise HTTPException(
            status_code=403,
            detail="This file is locked. Unlock it with its password.",
        )

    try:
        url = s3_client.generate_download_url(
            s3_key=document["s3_key"],
            filename=document["display_name"],
        )
    except ClientError as e:
        logger.error(
            "S3 presign failed for %s: %s", document["s3_key"], e, exc_info=True
        )
        raise HTTPException(status_code=503, detail="Failed to generate download link")

    try:
        dynamodb_client.create_audit_log_entry(
            department=department,
            action="download",
            actor_email=employee["email"],
            target_type="document",
            target_id=file_id,
            target_name=document["display_name"],
        )
    except ClientError as e:
        logger.error("Audit log failed for download %s: %s", file_id, e, exc_info=True)

    return {
        "file_id": file_id,
        "filename": document["display_name"],
        "url": url,
    }


def _audit(department: str, action: str, employee: dict, file_id: str, name: str):
    """Audit failures are logged but never fail the request."""
    try:
        dynamodb_client.create_audit_log_entry(
            department=department,
            action=action,
            actor_email=employee["email"],
            target_type="document",
            target_id=file_id,
            target_name=name,
        )
    except ClientError as e:
        logger.error("Audit log failed for %s %s: %s", action, file_id, e, exc_info=True)


@router.post("/{file_id}/unlock")
async def unlock_document(
    file_id: str,
    body: UnlockRequest,
    employee: dict = Depends(get_current_employee),
):
    """
    Release a locked file's ciphertext - only if the verifier matches.

    The browser derives the verifier from the password (never sent itself) and
    posts it here. On a match the server returns a short-lived presigned URL for
    the ciphertext plus the IV; the browser decrypts locally. Wrong verifiers are
    counted per file, and after UNLOCK_MAX_FAILED_ATTEMPTS the file is locked out
    for UNLOCK_LOCKOUT_SECONDS.
    """
    department = employee["department"]
    if not department:
        raise HTTPException(status_code=403, detail="No dept assigned to this acc.")

    document = dynamodb_client.get_document(department, file_id)
    if document is None:
        raise HTTPException(status_code=404, detail="File not found")
    if not document.get("is_locked"):
        raise HTTPException(status_code=400, detail="This file is not locked")

    _decode_b64(body.verifier, 32, "verifier")

    try:
        file_password = dynamodb_client.get_file_password(department, file_id)
    except ClientError as e:
        logger.error("DynamoDB get file password failed: %s", e, exc_info=True)
        raise HTTPException(status_code=503, detail="Failed to unlock file")
    if file_password is None:
        logger.error("Locked file %s has no FilePasswords item", file_id)
        raise HTTPException(status_code=500, detail="Lock data is missing for this file")

    now = int(datetime.now(timezone.utc).timestamp())
    locked_until = dynamodb_client.unlock_locked_until(file_password)
    if locked_until is not None:
        minutes = max(1, -(-(locked_until - now) // 60))
        raise HTTPException(
            status_code=429,
            detail=f"Too many failed attempts. Try again in {minutes} minute(s).",
        )

    matches = await asyncio.to_thread(
        bcrypt.checkpw,
        body.verifier.encode("ascii"),
        file_password["verifier_hash"].encode("ascii"),
    )

    if not matches:
        try:
            result = dynamodb_client.register_failed_unlock(
                department, file_id, UNLOCK_MAX_FAILED_ATTEMPTS, UNLOCK_LOCKOUT_SECONDS
            )
        except ClientError as e:
            logger.error("DynamoDB register failed unlock: %s", e, exc_info=True)
            raise HTTPException(status_code=503, detail="Failed to unlock file")
        _audit(department, "unlock_failed", employee, file_id, document["display_name"])
        if result["locked_until"] is not None:
            _audit(department, "unlock_lockout", employee, file_id, document["display_name"])
            raise HTTPException(
                status_code=429,
                detail=(
                    "Too many failed attempts. Try again in "
                    f"{UNLOCK_LOCKOUT_SECONDS // 60} minute(s)."
                ),
            )
        attempts_left = UNLOCK_MAX_FAILED_ATTEMPTS - result["failed_attempts"]
        raise HTTPException(
            status_code=403,
            detail=f"Invalid password. {attempts_left} attempt(s) left.",
        )

    try:
        dynamodb_client.clear_failed_unlocks(department, file_id)
        url = s3_client.generate_download_url(
            s3_key=document["s3_key"], filename=document["display_name"]
        )
    except ClientError as e:
        logger.error("Unlock failed for %s: %s", file_id, e, exc_info=True)
        raise HTTPException(status_code=503, detail="Failed to unlock file")

    _audit(department, "unlock", employee, file_id, document["display_name"])
    return {
        "file_id": file_id,
        "filename": document["display_name"],
        "content_type": document["content_type"],
        "url": url,
        "iv": file_password["iv"],
        "lock_kdf": document["lock_kdf"],
    }


@router.patch("/{file_id}/rename")
def rename_document(
    file_id: str,
    body: RenameDocumentRequest,
    employee: dict = Depends(get_current_employee),
):
    """
    Rename a doc's display name. The extension is derived from the file's
    stored content_type and always re-applied - whatever extension the
    caller submits (or omits) is discarded, so a rename can never desync
    the display name from the file's real type.
    """
    department = employee["department"]
    if not department:
        raise HTTPException(status_code=403, detail="Noe dept assigned to this acc.")

    raw_name = body.name.strip()
    if not raw_name:
        raise HTTPException(status_code=400, detail="File name cannot empty")

    document = dynamodb_client.get_document(department, file_id)
    if document is None:
        raise HTTPException(status_code=404, detail="File not found")

    require_locked_access(document, employee, "rename")

    base_name = raw_name.rsplit(".", 1)[0] if "." in raw_name else raw_name
    base_name = base_name.strip()
    if not base_name:
        raise HTTPException(status_code=400, detail="File name cannot be empty")

    extension = CONTENT_TYPE_EXTENSIONS.get(document["content_type"])
    if extension is None:
        current_name = document["display_name"]
        extension = f".{current_name.rsplit('.', 1)[-1]}" if "." in current_name else ""

    name = f"{base_name}{extension}"

    try:
        dynamodb_client.rename_document(
            department, file_id, name, modified_by=employee["email"]
        )
    except ClientError as e:
        logger.error(
            "DynamoDB rename_document failed for %s: %s", file_id, e, exc_info=True
        )
        raise HTTPException(status_code=503, detail="Failed to rename file")

    return {"file_id": file_id, "display_name": name}


@router.post("/move")
def move_items(
    body: MoveItemsRequest,
    employee: dict = Depends(get_current_employee),
):
    """
    Move a batch of files / folders to a new destination folder.
    Folder logic same, it will cycle checked first.
    """
    department = employee["department"]
    if not department:
        raise HTTPException(status_code=403, detail="No dept assigned to this acc.")

    if not body.file_ids and not body.folder_ids:
        raise HTTPException(status_code=400, detail="Nothing selected to move")

    destination = body.destination_folder_id

    for folder_id in body.folder_ids:
        if folder_id == destination:
            raise HTTPException(
                status_code=400, detail="Cannot move a folder into itself"
            )
        try:
            descendant_ids = dynamodb_client.get_all_subfolder_ids(
                department, folder_id
            )
        except ClientError as e:
            logger.error(
                "get_all_subfolder_ids failed for %s: %s", folder_id, e, exc_info=True
            )
            raise HTTPException(status_code=503, detail="Failed to validate move")
        if destination is not None and destination in descendant_ids:
            raise HTTPException(
                status_code=400,
                detail="Cannot move a folder into one of its own subfolders",
            )

    # Check every file first so that a refused file stops the whole move.
    try:
        for file_id in body.file_ids:
            document = dynamodb_client.get_document(department, file_id)
            if document is not None:
                require_locked_access(document, employee, "move")
    except ClientError as e:
        logger.error("Move check failed: %s", e, exc_info=True)
        raise HTTPException(status_code=503, detail="Failed to validate move")

    try:
        for file_id in body.file_ids:
            dynamodb_client.move_document(department, file_id, destination)
        for folder_id in body.folder_ids:
            dynamodb_client.move_folder(department, folder_id, destination)

    except ClientError as e:
        logger.error("Move failed: %s", e, exc_info=True)
        raise HTTPException(status_code=503, detail="Failed to move item(s)")

    try:
        dynamodb_client.create_audit_log_entry(
            department=department,
            action="move",
            actor_email=employee["email"],
            target_type="mixed",
            details=(
                f"moved {len(body.file_ids)} file(s), {len(body.folder_ids)} "
                f"folder(s) to {destination or 'root'}"
            ),
        )
    except ClientError as e:
        logger.error("Audit log failed for move: %s", e, exc_info=True)

    return {
        "moved_files": len(body.file_ids),
        "moved_folders": len(body.folder_ids),
        "destination_folder_id": destination,
    }


@router.delete("/{file_id}")
def delete_document(
    file_id: str,
    employee: dict = Depends(get_current_employee),
):
    """
    Delete a doc - S3 object first, then dynamodb record.
    If S3 delete fails, dynamodb record stays
    """
    department = employee["department"]
    if not department:
        raise HTTPException(status_code=403, detail="No dept assigned to this acc.")
    document = dynamodb_client.get_document(department, file_id)
    if document is None:
        raise HTTPException(status_code=404, detail="File not found")

    require_locked_access(document, employee, "delete")

    try:
        s3_client.delete_file_by_key(document["s3_key"])
    except ClientError as e:
        logger.error(
            "S3 delete failed for %s: %s", document["s3_key"], e, exc_info=True
        )
        raise HTTPException(
            status_code=503, detail="Failed to delete file from storage"
        )

    try:
        dynamodb_client.delete_document(department, file_id)
    except ClientError as e:
        logger.error(
            "DyanmoDB delete_document failed for %s: %s", file_id, e, exc_info=True
        )
        raise HTTPException(status_code=503, detail="Failed to delete file record")

    if document.get("is_locked"):
        try:
            dynamodb_client.delete_file_password(department, file_id)
        except ClientError as e:
            logger.error(
                "Failed to delete file password for %s: %s", file_id, e, exc_info=True
            )

    try:
        dynamodb_client.create_audit_log_entry(
            department=department,
            action="delete",
            actor_email=employee["email"],
            target_type="document",
            target_id=file_id,
            target_name=document["display_name"],
        )
    except ClientError as e:
        logger.error("Audit log failed for delete %s: %s", file_id, e, exc_info=True)

    return {"file_id": file_id, "deleted": True}
