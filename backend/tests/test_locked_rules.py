"""
Rename, delete and move of a locked file: only the uploader and a system_admin.
An unlocked file keeps the old behaviour (everyone in the department).
"""

import pytest
from fastapi.testclient import TestClient

import dynamodb_client
import s3_client
from dependencies import get_current_employee
from main import app

OWNER = {"email": "owner@dept.test", "name": "O", "department": "ops", "role": "employee"}
OTHER = {"email": "colleague@dept.test", "name": "C", "department": "ops", "role": "employee"}
ADMIN = {"email": "admin@dept.test", "name": "A", "department": "ops", "role": "system_admin"}


def doc(file_id, locked, owner=OWNER["email"], folder_id=None):
    return {
        "file_id": file_id,
        "display_name": f"{file_id}.pdf",
        "content_type": "application/pdf",
        "s3_key": f"ops/{file_id}",
        "uploaded_by": owner,
        "is_locked": locked,
        "folder_id": folder_id,
    }


@pytest.fixture
def world(monkeypatch):
    docs = {"locked": doc("locked", True), "plain": doc("plain", False)}
    log = []
    monkeypatch.setattr(dynamodb_client, "get_document", lambda d, f: docs.get(f))
    monkeypatch.setattr(
        dynamodb_client, "rename_document", lambda dept, fid, name, modified_by: log.append(("rename", fid))
    )
    monkeypatch.setattr(dynamodb_client, "move_document", lambda dept, fid, dest: log.append(("move", fid)))
    monkeypatch.setattr(
        dynamodb_client, "delete_document", lambda dept, fid: (log.append(("delete", fid)), docs.pop(fid, None))
    )
    monkeypatch.setattr(dynamodb_client, "delete_file_password", lambda dept, fid: log.append(("pw", fid)))
    monkeypatch.setattr(dynamodb_client, "create_audit_log_entry", lambda **k: None)
    monkeypatch.setattr(s3_client, "delete_file_by_key", lambda key: log.append(("s3", key)))
    return docs, log


def as_user(user):
    app.dependency_overrides[get_current_employee] = lambda: user
    return TestClient(app)


@pytest.fixture(autouse=True)
def reset_overrides():
    yield
    app.dependency_overrides.clear()


# ---- rename
def test_colleague_cannot_rename_a_locked_file(world):
    _, log = world
    res = as_user(OTHER).patch("/documents/locked/rename", json={"name": "x"})
    assert res.status_code == 403
    assert "owner" in res.json()["detail"]
    assert log == []


def test_owner_and_admin_can_rename_a_locked_file(world):
    for user in (OWNER, ADMIN):
        assert as_user(user).patch("/documents/locked/rename", json={"name": "x"}).status_code == 200


def test_colleague_can_still_rename_an_unlocked_file(world):
    assert as_user(OTHER).patch("/documents/plain/rename", json={"name": "x"}).status_code == 200


# ---- delete
def test_colleague_cannot_delete_a_locked_file_and_nothing_is_touched(world):
    docs, log = world
    res = as_user(OTHER).delete("/documents/locked")
    assert res.status_code == 403
    assert log == [] and "locked" in docs


def test_owner_and_admin_can_delete_a_locked_file_with_its_password_row(world):
    for user in (OWNER, ADMIN):
        docs, log = world
        docs["locked"] = doc("locked", True)
        log.clear()
        assert as_user(user).delete("/documents/locked").status_code == 200
        assert ("s3", "ops/locked") in log and ("pw", "locked") in log


def test_colleague_can_still_delete_an_unlocked_file(world):
    assert as_user(OTHER).delete("/documents/plain").status_code == 200


# ---- move
def test_move_is_refused_as_a_whole_if_one_file_is_not_allowed(world):
    _, log = world
    res = as_user(OTHER).post("/documents/move", json={"file_ids": ["plain", "locked"], "folder_ids": []})
    assert res.status_code == 403
    assert log == [], "no file may be moved when one of them is refused"


def test_owner_can_move_a_locked_file(world):
    res = as_user(OWNER).post("/documents/move", json={"file_ids": ["locked"], "folder_ids": []})
    assert res.status_code == 200


def test_admin_can_move_a_locked_file(world):
    res = as_user(ADMIN).post("/documents/move", json={"file_ids": ["locked"], "folder_ids": []})
    assert res.status_code == 200


# ---- delete a folder that holds a locked file
def folder_world(monkeypatch, files):
    log = []
    monkeypatch.setattr(dynamodb_client, "get_all_subfolder_ids", lambda d, f: [])
    monkeypatch.setattr(dynamodb_client, "get_folders_by_department", lambda d, **k: [])
    monkeypatch.setattr(dynamodb_client, "get_documents_by_department", lambda d, folder_id=None: files)
    monkeypatch.setattr(s3_client, "delete_file_by_key", lambda key: log.append(("s3", key)))
    monkeypatch.setattr(dynamodb_client, "delete_document", lambda d, f: log.append(("doc", f)))
    monkeypatch.setattr(dynamodb_client, "delete_file_password", lambda d, f: log.append(("pw", f)))
    monkeypatch.setattr(dynamodb_client, "delete_folder", lambda d, f: log.append(("folder", f)))
    monkeypatch.setattr(dynamodb_client, "create_audit_log_entry", lambda **k: None)
    return log


def test_folder_delete_is_refused_when_it_holds_someone_elses_locked_file(monkeypatch):
    log = folder_world(monkeypatch, [doc("a", False, owner=OTHER["email"]), doc("b", True)])
    res = as_user(OTHER).delete("/folders/fo1")
    assert res.status_code == 403
    assert log == [], "nothing may be deleted when the folder delete is refused"


def test_folder_delete_works_for_the_owner_of_the_locked_file_and_for_admin(monkeypatch):
    for user in (OWNER, ADMIN):
        log = folder_world(monkeypatch, [doc("b", True)])
        assert as_user(user).delete("/folders/fo1").status_code == 200
        assert ("pw", "b") in log and ("folder", "fo1") in log


def test_folder_delete_with_only_your_own_or_unlocked_files_still_works(monkeypatch):
    log = folder_world(monkeypatch, [doc("a", False), doc("b", True, owner=OTHER["email"])])
    assert as_user(OTHER).delete("/folders/fo1").status_code == 200
    assert ("folder", "fo1") in log
