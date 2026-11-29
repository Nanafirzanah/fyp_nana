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
import scanner
from folder_locks import (
    find_locked_ancestor,
    folder_gate_id,
    folders_by_id,
    require_locked_folder_access,
    same_key_settings,
)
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
    SCAN_RECEIPT_SECONDS,
)

router = APIRouter(prefix="/documents", tags=["documents"])
logger = logging.getLogger(__name__)


# ---------------------------------------------------------------- virus scanning
# Every scan is written to ScanLogs. If the scanner cannot be reached the request is
# refused (the system fails closed): a file is never accepted unscanned by mistake.


def _scan_unavailable() -> HTTPException:
    return HTTPException(
        status_code=503,
        detail="The virus scanner is not available. Try again later.",
    )


def _scan_bytes(data: bytes) -> scanner.ScanResult:
    try:
        return scanner.scan_bytes(data)
    except scanner.ScannerUnavailable as e:
        logger.error("ClamAV scan failed: %s", e)
        raise _scan_unavailable()


def _scan_object(s3_key: str) -> scanner.ScanResult:
    """Scan a stored object by streaming it from S3 to clamd."""
    try:
        return scanner.scan_chunks(s3_client.iter_object_chunks(s3_key))
    except scanner.ScannerUnavailable as e:
        logger.error("ClamAV scan failed for %s: %s", s3_key, e)
        raise _scan_unavailable()
    except ClientError as e:
        logger.error("S3 read for scan failed for %s: %s", s3_key, e, exc_info=True)
        raise HTTPException(status_code=503, detail="Failed to read the stored file")


def _log_scan(
    department: str,
    file_id: str,
    file_name: str,
    user_email: str,
    scan_type: str,
    result: scanner.ScanResult,
) -> None:
    """Write the ScanLogs entry. A failure here is logged and never fails the request."""
    try:
        dynamodb_client.create_scan_log(
            department=department,
            file_id=file_id,
            file_name=file_name,
            user_email=user_email,
            scan_type=scan_type,
            result=result.status,
            details=result.signature,
        )
    except ClientError as e:
        logger.error("ScanLogs write failed for %s: %s", file_name, e, exc_info=True)


def _infected(result: scanner.ScanResult, consequence: str) -> HTTPException:
    return HTTPException(
        status_code=422,
        detail=f"A virus was found in this file ({result.signature}). {consequence}",
    )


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

    if folder_id:
        locked_folder = await asyncio.to_thread(
            find_locked_ancestor, department, folder_id
        )
        if locked_folder is not None:
            raise HTTPException(
                status_code=409,
                detail="This folder is locked: files must be locked with the folder password.",
            )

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

    # Scan before anything is stored: an infected file is rejected.
    scan = await asyncio.to_thread(_scan_bytes, file_bytes)
    if scan.status == "infected":
        await asyncio.to_thread(
            _log_scan, department, file_id, display_name, employee["email"], "upload", scan
        )
        raise _infected(scan, "The file was not uploaded.")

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
    background.add_task(
        _log_scan, department, file_id, display_name, employee["email"], "upload", scan
    )

    # "not_fully_scanned" means the file has its own password, so ClamAV could not
    # look inside it; the browser tells the user.
    document["scan_result"] = scan.status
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
    scan_id: str = Form(...),
    folder_id: str | None = Query(default=None),
    employee: dict = Depends(get_current_employee),
):
    """
    Upload a file that the browser has already encrypted (AES-256-GCM).

    The server cannot read the ciphertext, so the browser first sent the original
    file to POST /documents/scan. The scan_id from that call must be shown here: it is
    single use, short lived and bound to this user, this file name and the file size
    (ciphertext size = scanned size + 16).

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

    await _enforce_folder_lock(
        department, folder_id, employee, verifier, kdf_salt, kdf_iterations, display_name
    )

    try:
        await asyncio.to_thread(
            dynamodb_client.consume_scan_receipt,
            department,
            scan_id,
            employee["email"],
            display_name,
            plaintext_size,
        )
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            raise HTTPException(
                status_code=400,
                detail="The virus scan receipt is missing, already used, expired or "
                "does not match this file. Scan the file again.",
            )
        logger.error("Scan receipt check failed: %s", e, exc_info=True)
        raise HTTPException(status_code=503, detail="Failed to check the scan receipt")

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


@router.post("/scan")
async def scan_before_locking(
    file: UploadFile = File(...),
    employee: dict = Depends(get_current_employee),
):
    """
    Scan the original (unencrypted) file of a locked upload. The server keeps it only in
    memory for the scan and discards it. A clean (or not fully scanned) result returns a
    scan_id that the locked upload must show; an infected file is refused.
    """
    department = employee["department"]
    if not department:
        raise HTTPException(
            status_code=403, detail="No department assigned to this account."
        )
    display_name = os.path.basename(file.filename or "")
    if not display_name:
        raise HTTPException(status_code=400, detail="Invalid filename")

    data = bytearray()
    while chunk := await file.read(1024 * 1024):
        data.extend(chunk)
        if len(data) > MAX_LOCKED_FILE_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"Locked files are limited to {MAX_LOCKED_FILE_BYTES // (1024 * 1024)}MB.",
            )
    data = bytes(data)

    scan = await asyncio.to_thread(_scan_bytes, data)
    if scan.status == "infected":
        await asyncio.to_thread(
            _log_scan, department, "", display_name, employee["email"], "upload", scan
        )
        raise _infected(scan, "The file was not uploaded.")

    try:
        receipt = await asyncio.to_thread(
            dynamodb_client.create_scan_receipt,
            department,
            display_name,
            employee["email"],
            len(data),
            scan.status,
            scan.signature,
            SCAN_RECEIPT_SECONDS,
        )
    except ClientError as e:
        logger.error("ScanLogs receipt failed for %s: %s", display_name, e, exc_info=True)
        raise HTTPException(status_code=503, detail="Failed to record the scan")

    return {"scan_id": receipt["scan_id"], "result": scan.status}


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

    await _enforce_folder_lock(
        department,
        document.get("folder_id"),
        employee,
        verifier,
        kdf_salt,
        kdf_iterations,
        document["display_name"],
    )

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

    # The server reads this plaintext object itself, so it scans it before the file is
    # encrypted: after locking, nobody (the server included) can look inside it.
    scan = await asyncio.to_thread(_scan_object, old_key)
    await asyncio.to_thread(
        _log_scan, department, file_id, document["display_name"], employee["email"], "lock", scan
    )
    if scan.status == "infected":
        raise _infected(scan, "The file was not locked.")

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
    allow_infected: bool = Query(default=False),
    employee: dict = Depends(get_current_employee),
):
    """
    Short-lived URL that shows an unlocked file inline (PDF, image, text, CSV).
    Locked files cannot be viewed here: the browser decrypts them after unlock.

    The file is scanned first. If a virus is found no URL is given, only a warning
    ({"infected": true, "signature": ...}); the user may continue by asking again
    with allow_infected=true.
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

    scan = _scan_object(document["s3_key"])
    _log_scan(
        department, file_id, document["display_name"], employee["email"], "view", scan
    )
    if scan.status == "infected" and not allow_infected:
        return {
            "file_id": file_id,
            "filename": document["display_name"],
            "infected": True,
            "signature": scan.signature,
        }

    try:
        url = s3_client.generate_view_url(document["s3_key"], content_type)
    except ClientError as e:
        logger.error(
            "S3 presign failed for %s: %s", document["s3_key"], e, exc_info=True
        )
        raise HTTPException(status_code=503, detail="Failed to generate preview link")

    action = "view_infected" if scan.status == "infected" else "view"
    background.add_task(_audit, department, action, employee, file_id, document["display_name"])

    return {
        "file_id": file_id,
        "filename": document["display_name"],
        "content_type": content_type,
        "url": url,
        "scan_result": scan.status,
    }


@router.get("/download/{file_id}")
def download_document(
    file_id: str,
    allow_infected: bool = Query(default=False),
    employee: dict = Depends(get_current_employee),
):
    """
    Generate a URL to download the file.

    The file is scanned first. If a virus is found no URL is given, only a warning
    ({"infected": true, "signature": ...}); the user may continue by asking again
    with allow_infected=true.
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

    scan = _scan_object(document["s3_key"])
    _log_scan(
        department, file_id, document["display_name"], employee["email"], "download", scan
    )
    if scan.status == "infected" and not allow_infected:
        return {
            "file_id": file_id,
            "filename": document["display_name"],
            "infected": True,
            "signature": scan.signature,
        }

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
            action="download_infected" if scan.status == "infected" else "download",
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
        "scan_result": scan.status,
    }


async def _locked_folder_gate(department: str, document: dict) -> dict | None:
    """
    The locked folder whose password also unlocks this file, or None. A file belongs
    to a folder's lock when it sits under that folder and carries the folder's salt;
    a file that was locked on its own earlier keeps its own password.
    """
    if not document.get("folder_id"):
        return None
    folder = await asyncio.to_thread(
        find_locked_ancestor, department, document["folder_id"]
    )
    if folder is None:
        return None
    salt = (document.get("lock_kdf") or {}).get("salt")
    if salt and salt == (folder.get("lock_kdf") or {}).get("salt"):
        return folder
    return None


async def _check_verifier(
    department: str,
    gate_id: str,
    verifier: str,
    employee: dict,
    audit_id: str,
    audit_name: str,
) -> dict:
    """
    Check a verifier against the FilePasswords item gate_id (a file id, or
    folder#<folder_id>) and count wrong attempts: UNLOCK_MAX_FAILED_ATTEMPTS wrong
    verifiers start a lockout of UNLOCK_LOCKOUT_SECONDS. Returns the item on a match.
    """
    try:
        gate = dynamodb_client.get_file_password(department, gate_id)
    except ClientError as e:
        logger.error("DynamoDB get file password failed: %s", e, exc_info=True)
        raise HTTPException(status_code=503, detail="Failed to unlock file")
    if gate is None:
        logger.error("Locked item %s has no FilePasswords item", gate_id)
        raise HTTPException(status_code=500, detail="Lock data is missing for this file")

    now = int(datetime.now(timezone.utc).timestamp())
    locked_until = dynamodb_client.unlock_locked_until(gate)
    if locked_until is not None:
        minutes = max(1, -(-(locked_until - now) // 60))
        raise HTTPException(
            status_code=429,
            detail=f"Too many failed attempts. Try again in {minutes} minute(s).",
        )

    matches = await asyncio.to_thread(
        bcrypt.checkpw,
        verifier.encode("ascii"),
        gate["verifier_hash"].encode("ascii"),
    )
    if matches:
        return gate

    try:
        result = dynamodb_client.register_failed_unlock(
            department, gate_id, UNLOCK_MAX_FAILED_ATTEMPTS, UNLOCK_LOCKOUT_SECONDS
        )
    except ClientError as e:
        logger.error("DynamoDB register failed unlock: %s", e, exc_info=True)
        raise HTTPException(status_code=503, detail="Failed to unlock file")
    _audit(department, "unlock_failed", employee, audit_id, audit_name)
    if result["locked_until"] is not None:
        _audit(department, "unlock_lockout", employee, audit_id, audit_name)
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


async def _enforce_folder_lock(
    department: str,
    folder_id: str | None,
    employee: dict,
    verifier: str,
    kdf_salt: str,
    kdf_iterations: int,
    audit_name: str,
) -> None:
    """
    Files added to a locked folder (or any folder under it) must be locked with the
    folder password: same salt and iterations, and a verifier that matches the folder's.
    Wrong verifiers count against the folder's own rate limit, so the upload route
    cannot be used to guess the folder password.
    """
    if not folder_id:
        return
    folder = await asyncio.to_thread(find_locked_ancestor, department, folder_id)
    if folder is None:
        return
    if not same_key_settings(folder, kdf_salt, kdf_iterations):
        raise HTTPException(
            status_code=400,
            detail="This folder is locked: files must be locked with the folder password.",
        )
    await _check_verifier(
        department,
        folder_gate_id(folder["folder_id"]),
        verifier,
        employee,
        folder["folder_id"],
        folder.get("name", audit_name),
    )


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

    # A file in a locked folder is unlocked by the folder password, and wrong attempts
    # are counted per folder (so many files cannot multiply the guesses).
    folder = await _locked_folder_gate(department, document)
    gate_id = folder_gate_id(folder["folder_id"]) if folder else file_id

    gate = await _check_verifier(
        department, gate_id, body.verifier, employee, file_id, document["display_name"]
    )
    if gate_id == file_id:
        file_password = gate
    else:
        try:
            file_password = dynamodb_client.get_file_password(department, file_id)
        except ClientError as e:
            logger.error("DynamoDB get file password failed: %s", e, exc_info=True)
            raise HTTPException(status_code=503, detail="Failed to unlock file")
        if file_password is None:
            logger.error("Locked file %s has no FilePasswords item", file_id)
            raise HTTPException(status_code=500, detail="Lock data is missing for this file")

    try:
        dynamodb_client.clear_failed_unlocks(department, gate_id)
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

    # Locked folders: nothing may be moved INTO one (its files must be locked with the
    # folder password, which a move cannot check), and a locked folder can only be moved
    # by its owner or an administrator.
    if destination or body.folder_ids:
        try:
            by_id = folders_by_id(department)
        except ClientError as e:
            logger.error("Folder lookup failed for move: %s", e, exc_info=True)
            raise HTTPException(status_code=503, detail="Failed to validate move")
        if find_locked_ancestor(department, destination, by_id) is not None:
            raise HTTPException(
                status_code=409,
                detail="Items cannot be moved into a locked folder. Upload them into it instead.",
            )
        for folder_id in body.folder_ids:
            folder = by_id.get(folder_id)
            if folder is not None:
                require_locked_folder_access(folder, employee, "move")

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
