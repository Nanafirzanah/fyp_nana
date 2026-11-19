"""
Live check against a real clamd (the SafeFile ClamAV container). Skipped when clamd is not
running, so the normal test run needs no Docker:

    docker run -d --name safefile-clamav -p 127.0.0.1:3310:3310 safefile-clamav
"""

import base64
import socket

import pytest
from fastapi.testclient import TestClient

import config
import dynamodb_client
import s3_client
from dependencies import get_current_employee
from main import app


def clamd_is_up() -> bool:
    try:
        with socket.create_connection((config.CLAMD_HOST, config.CLAMD_PORT), timeout=2) as s:
            s.sendall(b"zPING\0")
            return s.recv(16).startswith(b"PONG")
    except OSError:
        return False


pytestmark = pytest.mark.skipif(not clamd_is_up(), reason="clamd is not running on CLAMD_HOST:CLAMD_PORT")

USER = {"email": "a@dept.test", "name": "A", "department": "ops", "role": "employee"}
# The standard EICAR test string (harmless; every antivirus must flag it), built in two
# pieces so this file is not itself flagged by an antivirus on the developer's computer.
EICAR = (b"X5O!P%@AP[4\PZX54(P^)7CC)7}$" + b"EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*")
# A tiny ZIP that is protected with a password (the content is the word "secret").
ENCRYPTED_ZIP = base64.b64decode("UEsDBAoACQAAAMd+c12MsuviEwAAAAcAAAAFABwAcy50eHRVVAkAA6Yb/2qmG/9qdXgLAAEEAAAAAAQAAAAAqozjKLeoNxCponS4SrafOYsaklBLBwiMsuviEwAAAAcAAABQSwECHgMKAAkAAADHfnNdjLLr4hMAAAAHAAAABQAYAAAAAAABAAAApIEAAAAAcy50eHRVVAUAA6Yb/2p1eAsAAQQAAAAABAAAAABQSwUGAAAAAAEAAQBLAAAAYgAAAAAA")


@pytest.fixture
def client(monkeypatch):
    monkeypatch.undo()  # drop the "every scan is clean" default: use the real scanner
    stored = []
    monkeypatch.setattr(s3_client, "upload_file_by_key", lambda f, key, ct="x": stored.append(key))
    monkeypatch.setattr(dynamodb_client, "create_document", lambda **kw: {"file_id": kw["file_id"]})
    monkeypatch.setattr(dynamodb_client, "create_audit_log_entry", lambda **kw: None)
    monkeypatch.setattr(dynamodb_client, "create_scan_log", lambda **kw: {"scan_id": "log"})
    monkeypatch.setattr(
        dynamodb_client, "create_scan_receipt", lambda *a, **k: {"scan_id": "receipt"}
    )
    app.dependency_overrides[get_current_employee] = lambda: USER
    c = TestClient(app)
    c.stored = stored
    yield c
    app.dependency_overrides.clear()


def post(client, path, name, data):
    return client.post(path, files={"file": (name, data, "application/octet-stream")})


def test_eicar_is_rejected_at_upload(client):
    res = post(client, "/documents/upload", "eicar.txt", EICAR)
    assert res.status_code == 422 and "Eicar-Test-Signature" in res.json()["detail"]
    assert client.stored == []


def test_a_normal_file_is_accepted(client):
    res = post(client, "/documents/upload", "note.txt", b"just some text")
    assert res.status_code == 200 and res.json()["scan_result"] == "clean"
    assert len(client.stored) == 1


def test_a_password_protected_zip_is_accepted_but_flagged(client):
    res = post(client, "/documents/upload", "locked.zip", ENCRYPTED_ZIP)
    assert res.status_code == 200 and res.json()["scan_result"] == "not_fully_scanned"


def test_eicar_gets_no_receipt_for_a_locked_upload(client):
    res = post(client, "/documents/scan", "eicar.txt", EICAR)
    assert res.status_code == 422


def test_a_clean_file_gets_a_receipt_for_a_locked_upload(client):
    res = post(client, "/documents/scan", "note.txt", b"just some text")
    assert res.status_code == 200 and res.json() == {"scan_id": "receipt", "result": "clean"}
