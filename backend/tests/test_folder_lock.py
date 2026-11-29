"""
Locked folders: planning and finishing a lock, files added later, one password and one
attempt counter per folder, and the owner / administrator rules.
"""

import base64
import time

import bcrypt
import pytest
from fastapi.testclient import TestClient

import dynamodb_client
import s3_client
from dependencies import get_current_employee
from main import app

OWNER = {"email": "owner@dept.test", "name": "O", "department": "ops", "role": "employee"}
OTHER = {"email": "colleague@dept.test", "name": "C", "department": "ops", "role": "employee"}
ADMIN = {"email": "admin@dept.test", "name": "A", "department": "ops", "role": "system_admin"}


def b64(seed: int, n: int) -> str:
    return base64.b64encode(bytes((seed + i) % 256 for i in range(n))).decode()


VERIFIER = b64(1, 32)
WRONG_VERIFIER = b64(2, 32)
SALT = b64(3, 16)
OTHER_SALT = b64(4, 16)
IV = b64(5, 12)
KDF = {"version": 1, "kdf": "PBKDF2-SHA256", "iterations": 600000, "salt": SALT}


class World:
    """In-memory Folders, Documents and FilePasswords."""

    def __init__(self):
        self.folders = {
            "top": {"folder_id": "top", "name": "Top", "created_by": OWNER["email"]},
            "sub": {"folder_id": "sub", "name": "Sub", "created_by": OWNER["email"], "parent_folder_id": "top"},
            "free": {"folder_id": "free", "name": "Free", "created_by": OWNER["email"]},
        }
        self.docs = {}
        self.passwords = {}
        self.audit = []
        self.stored = []
        self.deleted_passwords = []

    # -- helpers for tests
    def add_doc(self, file_id, folder_id, locked=False, owner=OWNER["email"], size=100, salt=None):
        doc = {
            "file_id": file_id, "display_name": f"{file_id}.pdf", "s3_key": f"ops/{file_id}",
            "uploaded_by": owner, "content_type": "application/pdf", "file_size": size,
            "is_locked": locked, "folder_id": folder_id,
        }
        if locked:
            doc["lock_kdf"] = {**KDF, "salt": salt or SALT}
            self.passwords[file_id] = {"verifier_hash": hash_of(VERIFIER), "iv": IV, "failed_attempts": 0}
        self.docs[file_id] = doc
        return doc

    def lock_top(self):
        self.folders["top"].update(is_locked=True, lock_kdf=dict(KDF))
        self.passwords["folder#top"] = {"verifier_hash": hash_of(VERIFIER), "iv": "", "failed_attempts": 0}


def hash_of(verifier: str) -> str:
    return bcrypt.hashpw(verifier.encode(), bcrypt.gensalt(rounds=4)).decode()


@pytest.fixture
def world(monkeypatch):
    w = World()
    d = dynamodb_client

    def folders(department, parent_folder_id=None, flat=False):
        items = list(w.folders.values())
        if flat:
            return items
        return [f for f in items if f.get("parent_folder_id") == parent_folder_id]

    monkeypatch.setattr(d, "get_folders_by_department", folders)
    monkeypatch.setattr(d, "get_folder", lambda dept, fid: w.folders.get(fid))
    monkeypatch.setattr(
        d, "get_documents_by_department",
        lambda dept, folder_id=None, **k: [x for x in w.docs.values() if x.get("folder_id") == folder_id],
    )
    monkeypatch.setattr(d, "get_document", lambda dept, fid: w.docs.get(fid))
    monkeypatch.setattr(d, "get_file_password", lambda dept, gate: w.passwords.get(gate))

    def create_password(dept, gate, hashed, iv, by):
        w.passwords[gate] = {"verifier_hash": hashed, "iv": iv, "failed_attempts": 0}

    monkeypatch.setattr(d, "create_file_password", create_password)
    monkeypatch.setattr(d, "delete_file_password", lambda dept, gate: (w.passwords.pop(gate, None), w.deleted_passwords.append(gate)))

    def failed(dept, gate, max_attempts, lockout_seconds):
        row = w.passwords[gate]
        row["failed_attempts"] += 1
        if row["failed_attempts"] >= max_attempts:
            row["failed_attempts"] = 0
            row["locked_until"] = int(time.time()) + lockout_seconds
            return {"failed_attempts": 0, "locked_until": row["locked_until"]}
        return {"failed_attempts": row["failed_attempts"], "locked_until": None}

    monkeypatch.setattr(d, "register_failed_unlock", failed)
    monkeypatch.setattr(d, "clear_failed_unlocks", lambda dept, gate: w.passwords[gate].update(failed_attempts=0))

    def lock_folder(dept, fid, kdf, by):
        w.folders[fid].update(is_locked=True, lock_kdf=kdf)

    monkeypatch.setattr(d, "lock_folder", lock_folder)
    monkeypatch.setattr(d, "rename_folder", lambda dept, fid, name, modified_by: w.folders[fid].update(name=name))
    monkeypatch.setattr(d, "delete_folder", lambda dept, fid: w.folders.pop(fid, None))
    monkeypatch.setattr(d, "delete_document", lambda dept, fid: w.docs.pop(fid, None))
    monkeypatch.setattr(d, "move_document", lambda dept, fid, dest: None)
    monkeypatch.setattr(d, "move_folder", lambda dept, fid, dest: None)

    def create_document(**kw):
        w.docs[kw["file_id"]] = kw
        return {"file_id": kw["file_id"], "folder_id": kw.get("folder_id")}

    monkeypatch.setattr(d, "create_document", create_document)
    monkeypatch.setattr(d, "create_audit_log_entry", lambda **kw: w.audit.append(kw["action"]))
    monkeypatch.setattr(s3_client, "upload_file_by_key", lambda f, key, ct="x": w.stored.append(key))
    monkeypatch.setattr(s3_client, "delete_file_by_key", lambda key: None)
    monkeypatch.setattr(s3_client, "generate_download_url", lambda s3_key, filename: f"https://s3/{s3_key}")
    return w


def as_user(user=OWNER):
    app.dependency_overrides[get_current_employee] = lambda: user
    return TestClient(app)


@pytest.fixture(autouse=True)
def reset_overrides():
    yield
    app.dependency_overrides.clear()


def lock_body(verifier=VERIFIER, salt=SALT, iterations=600000):
    return {"verifier": verifier, "kdf_salt": salt, "kdf_iterations": iterations}


# ============================================================ planning a lock
def test_plan_lists_the_unlocked_files_in_the_folder_and_its_subfolders(world):
    world.add_doc("a", "top")
    world.add_doc("b", "sub")
    world.add_doc("c", "top", locked=True, salt=OTHER_SALT)
    body = as_user().get("/folders/top/lock-plan").json()
    assert sorted(f["file_id"] for f in body["files"]) == ["a", "b"]
    assert body["already_locked"] == 1


def test_only_the_creator_can_lock_a_folder(world):
    for user in (OTHER, ADMIN):
        assert as_user(user).get("/folders/top/lock-plan").status_code == 403
        assert as_user(user).post("/folders/top/lock", json=lock_body()).status_code == 403


def test_a_folder_with_someone_elses_unlocked_file_cannot_be_locked(world):
    world.add_doc("a", "sub", owner=OTHER["email"])
    res = as_user().get("/folders/top/lock-plan")
    assert res.status_code == 409 and "someone else" in res.json()["detail"]


def test_a_folder_with_a_file_over_the_locked_limit_cannot_be_locked(world):
    world.add_doc("big", "top", size=26 * 1024 * 1024)
    res = as_user().get("/folders/top/lock-plan")
    assert res.status_code == 409 and "25MB" in res.json()["detail"]


def test_nested_locks_are_refused(world):
    world.lock_top()
    assert as_user().get("/folders/sub/lock-plan").status_code == 409  # inside a locked folder
    world.folders["top"].pop("is_locked")
    world.folders["top"].pop("lock_kdf")
    world.folders["sub"].update(is_locked=True, lock_kdf=dict(KDF))
    assert as_user().get("/folders/top/lock-plan").status_code == 409  # holds a locked folder


# ============================================================ finishing a lock
def test_finishing_is_refused_while_a_file_is_still_unlocked(world):
    world.add_doc("a", "top")
    res = as_user().post("/folders/top/lock", json=lock_body())
    assert res.status_code == 409 and "not locked yet" in res.json()["detail"]
    assert "folder#top" not in world.passwords and not world.folders["top"].get("is_locked")


def test_finishing_marks_the_folder_and_stores_only_the_hash_of_the_verifier(world):
    world.add_doc("a", "top", locked=True)
    res = as_user().post("/folders/top/lock", json=lock_body())
    assert res.status_code == 200 and res.json()["is_locked"] is True
    folder = world.folders["top"]
    assert folder["is_locked"] and folder["lock_kdf"]["salt"] == SALT
    assert "verifier_hash" not in folder and VERIFIER not in str(folder)
    stored = world.passwords["folder#top"]["verifier_hash"]
    assert stored != VERIFIER and bcrypt.checkpw(VERIFIER.encode(), stored.encode())
    assert "lock_folder" in world.audit


def test_an_empty_folder_can_be_locked(world):
    assert as_user().post("/folders/free/lock", json=lock_body()).status_code == 200


def test_weak_key_settings_are_refused(world):
    assert as_user().post("/folders/free/lock", json=lock_body(iterations=1000)).status_code == 400
    assert as_user().post("/folders/free/lock", json=lock_body(salt="AAAA")).status_code == 400


def test_a_second_lock_is_refused(world):
    world.lock_top()
    assert as_user().post("/folders/top/lock", json=lock_body()).status_code == 409


# ============================================================ files added later
def upload(client, folder_id):
    return client.post(f"/documents/upload?folder_id={folder_id}", files={"file": ("a.txt", b"hello", "text/plain")})


def locked_upload(client, folder_id, verifier=VERIFIER, salt=SALT, size=100):
    return client.post(
        f"/documents/upload-locked?folder_id={folder_id}",
        files={"file": ("a.pdf", b"c" * (size + 16), "application/octet-stream")},
        data={"verifier": verifier, "kdf_salt": salt, "kdf_iterations": "600000", "iv": IV,
              "original_content_type": "application/pdf", "scan_id": "receipt1"},
    )


def test_an_unlocked_upload_into_a_locked_folder_or_its_subfolder_is_refused(world):
    world.lock_top()
    for folder in ("top", "sub"):
        res = upload(as_user(), folder)
        assert res.status_code == 409 and "locked" in res.json()["detail"]
    assert world.stored == []
    assert upload(as_user(), "free").status_code == 200  # an unlocked folder is unaffected


def test_a_locked_upload_needs_the_folder_password_and_salt(world):
    world.lock_top()
    assert locked_upload(as_user(), "top").status_code == 200
    assert locked_upload(as_user(), "sub").status_code == 200  # a subfolder follows the lock
    assert locked_upload(as_user(), "top", salt=OTHER_SALT).status_code == 400
    wrong = locked_upload(as_user(), "top", verifier=WRONG_VERIFIER)
    assert wrong.status_code == 403 and "attempt" in wrong.json()["detail"]


def test_guessing_the_folder_password_through_uploads_hits_the_folder_lockout(world):
    world.lock_top()
    codes = [locked_upload(as_user(), "top", verifier=WRONG_VERIFIER).status_code for _ in range(5)]
    assert codes == [403, 403, 403, 403, 429]
    # even the right password is refused while the folder is locked out
    assert locked_upload(as_user(), "top").status_code == 429


def test_locked_uploads_into_an_unlocked_folder_are_not_checked_against_any_folder(world):
    assert locked_upload(as_user(), "free", verifier=WRONG_VERIFIER, salt=OTHER_SALT).status_code == 200


def test_locking_an_existing_file_inside_a_locked_folder_needs_the_folder_password(world, monkeypatch):
    world.lock_top()
    world.add_doc("a", "top")
    def form(verifier):
        return {"verifier": verifier, "kdf_salt": SALT, "kdf_iterations": "600000", "iv": IV}
    monkeypatch.setattr(s3_client, "get_object_size", lambda key: 100)
    monkeypatch.setattr(dynamodb_client, "lock_existing_document", lambda *a: None)

    def call(verifier):
        return as_user().post(
            "/documents/a/lock",
            files={"file": ("a.pdf", b"c" * 116, "application/octet-stream")},
            data=form(verifier),
        )

    assert call(WRONG_VERIFIER).status_code == 403
    assert call(VERIFIER).status_code == 200


# ============================================================ one counter per folder when unlocking
def unlock(client, file_id, verifier):
    return client.post(f"/documents/{file_id}/unlock", json={"verifier": verifier})


def test_wrong_passwords_are_counted_per_folder_not_per_file(world):
    world.lock_top()
    world.add_doc("a", "top", locked=True)
    world.add_doc("b", "sub", locked=True)
    client = as_user(OTHER)
    codes = [unlock(client, "a", WRONG_VERIFIER).status_code for _ in range(3)]
    codes += [unlock(client, "b", WRONG_VERIFIER).status_code for _ in range(2)]
    assert codes == [403, 403, 403, 403, 429], "5 wrong tries over 2 files must lock the folder"
    assert unlock(client, "a", VERIFIER).status_code == 429
    assert world.passwords["a"]["failed_attempts"] == 0, "the file's own counter is not used"


def test_the_folder_password_unlocks_every_file_and_returns_that_files_iv(world):
    world.lock_top()
    world.add_doc("a", "top", locked=True)
    world.add_doc("b", "sub", locked=True)
    world.passwords["b"]["iv"] = b64(9, 12)
    client = as_user(OTHER)
    ra, rb = unlock(client, "a", VERIFIER), unlock(client, "b", VERIFIER)
    assert ra.status_code == rb.status_code == 200
    assert ra.json()["iv"] == IV and rb.json()["iv"] == b64(9, 12)


def test_a_file_with_its_own_password_keeps_its_own_gate(world):
    world.lock_top()
    world.add_doc("own", "top", locked=True, salt=OTHER_SALT)
    world.passwords["own"]["verifier_hash"] = hash_of(WRONG_VERIFIER)
    client = as_user(OTHER)
    assert unlock(client, "own", VERIFIER).status_code == 403
    assert world.passwords["own"]["failed_attempts"] == 1
    assert world.passwords["folder#top"]["failed_attempts"] == 0
    assert unlock(client, "own", WRONG_VERIFIER).status_code == 200


# ============================================================ moves
def test_nothing_can_be_moved_into_a_locked_folder(world):
    world.lock_top()
    world.add_doc("a", "free")
    for dest in ("top", "sub"):
        res = as_user().post("/documents/move", json={"file_ids": ["a"], "folder_ids": [], "destination_folder_id": dest})
        assert res.status_code == 409
    res = as_user().post("/documents/move", json={"file_ids": [], "folder_ids": ["free"], "destination_folder_id": "sub"})
    assert res.status_code == 409


def test_a_locked_folder_moves_only_for_its_owner_or_an_admin(world):
    world.lock_top()
    body = {"file_ids": [], "folder_ids": ["top"], "destination_folder_id": "free"}
    assert as_user(OTHER).post("/documents/move", json=body).status_code == 403
    # the destination "free" is unlocked, so the owner and the admin may move it
    for user in (OWNER, ADMIN):
        assert as_user(user).post("/documents/move", json=body).status_code == 200


# ============================================================ rename and delete
def test_a_locked_folder_is_renamed_only_by_its_owner_or_an_admin(world):
    world.lock_top()
    assert as_user(OTHER).patch("/folders/top/rename", json={"name": "x"}).status_code == 403
    for user in (OWNER, ADMIN):
        assert as_user(user).patch("/folders/top/rename", json={"name": "x"}).status_code == 200


def test_an_unlocked_folder_can_still_be_renamed_by_anyone(world):
    assert as_user(OTHER).patch("/folders/free/rename", json={"name": "x"}).status_code == 200


def test_renaming_a_missing_folder_is_404(world):
    assert as_user().patch("/folders/nope/rename", json={"name": "x"}).status_code == 404


def test_a_locked_folder_is_deleted_only_by_its_owner_or_an_admin_and_its_password_goes(world):
    world.lock_top()
    world.add_doc("a", "top", locked=True)
    res = as_user(OTHER).delete("/folders/top")
    assert res.status_code == 403 and "top" in world.folders and "a" in world.docs
    assert as_user(ADMIN).delete("/folders/top").status_code == 200
    assert "top" not in world.folders and "sub" not in world.folders
    assert "folder#top" in world.deleted_passwords and "a" in world.deleted_passwords


def test_deleting_a_folder_that_holds_a_locked_subfolder_checks_that_subfolder_too(world):
    world.folders["sub"].update(is_locked=True, lock_kdf=dict(KDF), created_by=OWNER["email"])
    world.folders["top"]["created_by"] = OTHER["email"]
    res = as_user(OTHER).delete("/folders/top")
    assert res.status_code == 403 and "sub" in world.folders
