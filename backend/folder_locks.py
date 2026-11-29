"""
Rules for locked folders.

A locked folder means every file inside it (the folder and all its subfolders) is
encrypted in the browser with the folder password. All those files share the folder's
public KDF salt, so one PBKDF2 run unlocks them all in a session; each file still has
its own random IV.

Where things live:
    Folders item        is_locked, lock_kdf {version, kdf, iterations, salt}   (public)
    FilePasswords item  key "folder#<folder_id>": bcrypt(verifier), failed_attempts,
                        locked_until. It is the same table and the same rate limit as a
                        locked file, with an id that can never clash with a file UUID.

A file belongs to the folder's lock when it sits under a locked folder and carries that
folder's salt. A file that was locked on its own earlier keeps its own password.
"""

from fastapi import HTTPException

import dynamodb_client

FOLDER_GATE_PREFIX = "folder#"


def folder_gate_id(folder_id: str) -> str:
    """The FilePasswords key that holds a folder's verifier hash and attempt counter."""
    return f"{FOLDER_GATE_PREFIX}{folder_id}"


def folders_by_id(department: str) -> dict[str, dict]:
    folders = dynamodb_client.get_folders_by_department(department, flat=True)
    return {f["folder_id"]: f for f in folders}


def find_locked_ancestor(
    department: str, folder_id: str | None, by_id: dict[str, dict] | None = None
) -> dict | None:
    """
    The nearest locked folder at or above folder_id, or None. Costs no query when
    folder_id is empty (a file in the root), which is the common case.
    """
    if not folder_id:
        return None
    if by_id is None:
        by_id = folders_by_id(department)
    seen: set[str] = set()
    current = folder_id
    while current and current in by_id and current not in seen:
        seen.add(current)
        folder = by_id[current]
        if folder.get("is_locked"):
            return folder
        current = folder.get("parent_folder_id")
    return None


def subtree_folder_ids(by_id: dict[str, dict], folder_id: str) -> list[str]:
    """folder_id and every folder below it."""
    children: dict[str, list[str]] = {}
    for fid, folder in by_id.items():
        parent = folder.get("parent_folder_id")
        if parent:
            children.setdefault(parent, []).append(fid)
    result, queue = [], [folder_id]
    while queue:
        current = queue.pop()
        result.append(current)
        queue.extend(children.get(current, []))
    return result


def can_manage_locked_folder(folder: dict, employee: dict) -> bool:
    """Rename, delete and move of a locked folder: its creator and a system_admin."""
    if not folder.get("is_locked"):
        return True
    return (
        employee.get("role") == "system_admin"
        or folder.get("created_by") == employee["email"]
    )


def require_locked_folder_access(folder: dict, employee: dict, action: str) -> None:
    if not can_manage_locked_folder(folder, employee):
        raise HTTPException(
            status_code=403,
            detail=(
                f"Only the owner of a locked folder or an administrator can {action} it."
            ),
        )


def same_key_settings(folder: dict, kdf_salt: str, kdf_iterations: int) -> bool:
    """True when a file uses the folder's salt and iteration count (so one key fits all)."""
    kdf = folder.get("lock_kdf") or {}
    return kdf.get("salt") == kdf_salt and int(kdf.get("iterations", 0)) == int(
        kdf_iterations
    )


def validate_lock_fields(verifier: str, kdf_salt: str, kdf_iterations: int) -> None:
    """Same checks as a locked upload: exact lengths and a key-derivation floor."""
    import base64
    import binascii

    from config import MAX_KDF_ITERATIONS, MIN_KDF_ITERATIONS

    for value, length, field in ((verifier, 32, "verifier"), (kdf_salt, 16, "salt")):
        try:
            raw = base64.b64decode(value, validate=True)
        except (binascii.Error, ValueError):
            raise HTTPException(status_code=400, detail=f"Invalid {field}")
        if len(raw) != length:
            raise HTTPException(status_code=400, detail=f"Invalid {field}")
    if not MIN_KDF_ITERATIONS <= kdf_iterations <= MAX_KDF_ITERATIONS:
        raise HTTPException(status_code=400, detail="Invalid key derivation settings")
