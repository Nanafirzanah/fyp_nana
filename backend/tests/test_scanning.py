"""
ClamAV scanning: the INSTREAM client, scan on upload, the scan receipt for locked files,
scan when a file is locked later, scan on download and view, and the admin scan log.
"""

import base64
import socket
import struct
import threading

import pytest
from botocore.exceptions import ClientError
from fastapi.testclient import TestClient

import config
import dynamodb_client
import s3_client
import scanner
from dependencies import get_current_employee
from main import app

USER = {"email": "a@dept.test", "name": "A", "department": "ops", "role": "employee"}
ADMIN = {"email": "admin@dept.test", "name": "Ad", "department": "ops", "role": "system_admin"}

CLEAN = scanner.ScanResult("clean")
VIRUS = scanner.ScanResult("infected", "Eicar-Test-Signature")
ENCRYPTED = scanner.ScanResult("not_fully_scanned", "Heuristics.Encrypted.Zip")


# ============================================================ the INSTREAM client
class FakeClamd:
    """A tiny clamd: reads the INSTREAM command and its chunks, then sends one reply."""

    def __init__(self, reply: bytes | None):
        self.reply = reply
        self.received = b""
        self.server = socket.socket()
        self.server.bind(("127.0.0.1", 0))
        self.server.listen(1)
        self.port = self.server.getsockname()[1]
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self):
        conn, _ = self.server.accept()
        with conn:
            data = b""
            while True:
                part = conn.recv(65536)
                if not part:
                    break
                data += part
                if data.startswith(b"zINSTREAM\0") and data.endswith(struct.pack(">I", 0)):
                    break
            self.received = data
            if self.reply is not None:
                conn.sendall(self.reply)
        self.server.close()


def point_at(monkeypatch, port):
    monkeypatch.setattr(config, "CLAMD_HOST", "127.0.0.1")
    monkeypatch.setattr(config, "CLAMD_PORT", port)
    monkeypatch.setattr(config, "CLAMD_TIMEOUT_SECONDS", 5)


@pytest.fixture
def real_scanner(monkeypatch):
    """Undo the conftest default so the real client talks to a fake clamd."""
    monkeypatch.undo()


def run_scan(monkeypatch, reply, payload=b"hello"):
    clamd = FakeClamd(reply)
    point_at(monkeypatch, clamd.port)
    return clamd, lambda: scanner.scan_bytes(payload)


@pytest.mark.parametrize(
    "reply, expected",
    [
        (b"stream: OK\0", ("clean", None)),
        (b"stream: Eicar-Test-Signature FOUND\0", ("infected", "Eicar-Test-Signature")),
        (b"stream: Win.Test.EICAR_HDB-1 FOUND\0", ("infected", "Win.Test.EICAR_HDB-1")),
        (b"stream: Heuristics.Encrypted.Zip FOUND\0", ("not_fully_scanned", "Heuristics.Encrypted.Zip")),
    ],
)
def test_scanner_reads_the_clamd_verdict(monkeypatch, real_scanner, reply, expected):
    clamd, scan = run_scan(monkeypatch, reply)
    assert tuple(scan()) == expected


def test_scanner_sends_the_instream_format(monkeypatch, real_scanner):
    payload = bytes(range(256)) * 600  # 153,600 bytes: more than one 64 KB piece
    clamd, scan = run_scan(monkeypatch, b"stream: OK\0", payload)
    scan()
    clamd.thread.join(2)
    assert clamd.received.startswith(b"zINSTREAM\0")
    body = clamd.received[len(b"zINSTREAM\0"):]
    rebuilt, pos = b"", 0
    while True:
        (length,) = struct.unpack(">I", body[pos : pos + 4])
        pos += 4
        if length == 0:
            break
        rebuilt += body[pos : pos + length]
        pos += length
    assert rebuilt == payload and pos == len(body)


def test_an_error_reply_means_the_scanner_is_unavailable(monkeypatch, real_scanner):
    clamd, scan = run_scan(monkeypatch, b"INSTREAM size limit exceeded. ERROR\0")
    with pytest.raises(scanner.ScannerUnavailable):
        scan()


def test_an_unreachable_scanner_raises(monkeypatch, real_scanner):
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    point_at(monkeypatch, port)
    with pytest.raises(scanner.ScannerUnavailable):
        scanner.scan_bytes(b"x")


# ============================================================ routes
class Store:
    """Records the S3 and DynamoDB writes and the scan records."""

    def __init__(self):
        self.s3_writes = []
        self.scan_logs = []
        self.receipts = []
        self.consumed = []
        self.audit = []
        self.document = None
        self.consume_error = None


@pytest.fixture
def store(monkeypatch):
    st = Store()
    monkeypatch.setattr(s3_client, "upload_file_by_key", lambda f, key, ct="x": st.s3_writes.append(key))
    monkeypatch.setattr(s3_client, "delete_file_by_key", lambda key: None)
    monkeypatch.setattr(s3_client, "generate_download_url", lambda s3_key, filename: f"https://s3/{s3_key}")
    monkeypatch.setattr(dynamodb_client, "get_document", lambda d, f: st.document)
    monkeypatch.setattr(dynamodb_client, "create_document", lambda **kw: {"file_id": kw["file_id"], "display_name": kw["display_name"]})
    monkeypatch.setattr(dynamodb_client, "create_file_password", lambda *a, **k: None)
    monkeypatch.setattr(dynamodb_client, "create_audit_log_entry", lambda **kw: st.audit.append(kw["action"]))
    monkeypatch.setattr(dynamodb_client, "create_scan_log", lambda **kw: st.scan_logs.append(kw) or {"scan_id": "log"})
    monkeypatch.setattr(
        dynamodb_client,
        "create_scan_receipt",
        lambda dept, name, email, size, result, details, secs: st.receipts.append((dept, name, email, size, result)) or {"scan_id": "rcpt-1"},
    )

    def consume(dept, scan_id, email, name, size):
        if st.consume_error:
            raise st.consume_error
        st.consumed.append((dept, scan_id, email, name, size))

    monkeypatch.setattr(dynamodb_client, "consume_scan_receipt", consume)
    return st


def as_user(user=USER):
    app.dependency_overrides[get_current_employee] = lambda: user
    return TestClient(app)


@pytest.fixture(autouse=True)
def clear_overrides():
    yield
    app.dependency_overrides.clear()


def scans_say(monkeypatch, result):
    monkeypatch.setattr(scanner, "scan_bytes", lambda data: result)
    monkeypatch.setattr(scanner, "scan_chunks", lambda chunks: result)


def scanner_is_down(monkeypatch):
    def boom(*a, **k):
        raise scanner.ScannerUnavailable("down")

    monkeypatch.setattr(scanner, "scan_bytes", boom)
    monkeypatch.setattr(scanner, "scan_chunks", boom)


# ---- unlocked upload
def upload(client):
    return client.post("/documents/upload", files={"file": ("a.txt", b"hello", "text/plain")})


def test_an_infected_upload_is_rejected_and_nothing_is_stored(monkeypatch, store):
    scans_say(monkeypatch, VIRUS)
    res = upload(as_user())
    assert res.status_code == 422 and "Eicar-Test-Signature" in res.json()["detail"]
    assert store.s3_writes == []
    assert [(l["scan_type"], l["result"], l["details"]) for l in store.scan_logs] == [
        ("upload", "infected", "Eicar-Test-Signature")
    ]


def test_a_clean_upload_is_stored_and_logged(monkeypatch, store):
    scans_say(monkeypatch, CLEAN)
    res = upload(as_user())
    assert res.status_code == 200 and res.json()["scan_result"] == "clean"
    assert len(store.s3_writes) == 1
    assert [(l["scan_type"], l["result"]) for l in store.scan_logs] == [("upload", "clean")]


def test_a_password_protected_file_is_allowed_but_flagged(monkeypatch, store):
    scans_say(monkeypatch, ENCRYPTED)
    res = upload(as_user())
    assert res.status_code == 200 and res.json()["scan_result"] == "not_fully_scanned"
    assert len(store.s3_writes) == 1


def test_upload_is_refused_when_the_scanner_is_down(monkeypatch, store):
    scanner_is_down(monkeypatch)
    res = upload(as_user())
    assert res.status_code == 503 and "scanner" in res.json()["detail"]
    assert store.s3_writes == []


# ---- scan before locking
def scan_call(client, data=b"x" * 100, name="plan.pdf"):
    return client.post("/documents/scan", files={"file": (name, data, "application/pdf")})


def test_scan_gives_a_receipt_bound_to_user_name_and_size(monkeypatch, store):
    scans_say(monkeypatch, CLEAN)
    res = scan_call(as_user())
    assert res.status_code == 200 and res.json() == {"scan_id": "rcpt-1", "result": "clean"}
    assert store.receipts == [("ops", "plan.pdf", USER["email"], 100, "clean")]


def test_scan_refuses_an_infected_file_and_gives_no_receipt(monkeypatch, store):
    scans_say(monkeypatch, VIRUS)
    res = scan_call(as_user())
    assert res.status_code == 422
    assert store.receipts == []
    assert store.scan_logs[0]["result"] == "infected"


def test_scan_refuses_a_file_over_the_locked_limit(monkeypatch, store):
    monkeypatch.setattr(config, "MAX_LOCKED_FILE_BYTES", 10)
    import documents
    monkeypatch.setattr(documents, "MAX_LOCKED_FILE_BYTES", 10)
    assert scan_call(as_user(), b"x" * 11).status_code == 413


# ---- locked upload shows the receipt
def b64(n):
    return base64.b64encode(bytes(range(n))).decode()


LOCKED_FORM = {
    "verifier": b64(32), "kdf_salt": b64(16), "kdf_iterations": "600000", "iv": b64(12),
    "original_content_type": "application/pdf", "scan_id": "rcpt-1",
}


def locked_upload(client, form=None, size=100):
    return client.post(
        "/documents/upload-locked",
        files={"file": ("plan.pdf", b"c" * (size + 16), "application/octet-stream")},
        data=form or LOCKED_FORM,
    )


def test_locked_upload_consumes_the_receipt_with_the_plaintext_size(store):
    res = locked_upload(as_user())
    assert res.status_code == 200
    assert store.consumed == [("ops", "rcpt-1", USER["email"], "plan.pdf", 100)]


def test_locked_upload_needs_a_scan_id(store):
    form = {k: v for k, v in LOCKED_FORM.items() if k != "scan_id"}
    assert locked_upload(as_user(), form).status_code == 422
    assert store.s3_writes == []


@pytest.mark.parametrize("why", ["used", "expired", "other user", "other name", "other size"])
def test_locked_upload_is_refused_when_the_receipt_does_not_fit(store, why):
    store.consume_error = ClientError(
        {"Error": {"Code": "ConditionalCheckFailedException", "Message": why}}, "UpdateItem"
    )
    res = locked_upload(as_user())
    assert res.status_code == 400 and "scan" in res.json()["detail"].lower()
    assert store.s3_writes == [], "nothing may be stored without a valid receipt"


# ---- locking an existing file
def stored_doc(locked=False):
    return {
        "file_id": "f1", "display_name": "quote.pdf", "s3_key": "ops/old", "uploaded_by": USER["email"],
        "content_type": "application/pdf", "file_size": 100, "is_locked": locked,
    }


def lock_call(client):
    return client.post(
        "/documents/f1/lock",
        files={"file": ("quote.pdf", b"c" * 116, "application/octet-stream")},
        data={k: v for k, v in LOCKED_FORM.items() if k in ("verifier", "kdf_salt", "kdf_iterations", "iv")},
    )


def test_locking_scans_the_stored_plaintext_first(monkeypatch, store):
    store.document = stored_doc()
    monkeypatch.setattr(s3_client, "get_object_size", lambda key: 100)
    monkeypatch.setattr(dynamodb_client, "lock_existing_document", lambda *a: None)
    scans_say(monkeypatch, VIRUS)
    res = lock_call(as_user())
    assert res.status_code == 422 and "not locked" in res.json()["detail"]
    assert store.s3_writes == []
    assert [(l["scan_type"], l["result"]) for l in store.scan_logs] == [("lock", "infected")]


def test_locking_a_clean_file_logs_a_lock_scan(monkeypatch, store):
    store.document = stored_doc()
    monkeypatch.setattr(s3_client, "get_object_size", lambda key: 100)
    monkeypatch.setattr(dynamodb_client, "lock_existing_document", lambda *a: None)
    scans_say(monkeypatch, CLEAN)
    assert lock_call(as_user()).status_code == 200
    assert [(l["scan_type"], l["result"]) for l in store.scan_logs] == [("lock", "clean")]


# ---- download and view warn about a virus
def test_download_of_an_infected_file_gives_a_warning_and_no_url(monkeypatch, store):
    store.document = stored_doc()
    scans_say(monkeypatch, VIRUS)
    body = as_user().get("/documents/download/f1").json()
    assert body["infected"] is True and body["signature"] == "Eicar-Test-Signature"
    assert "url" not in body and store.audit == []
    assert store.scan_logs[0]["scan_type"] == "download" and store.scan_logs[0]["result"] == "infected"


def test_continue_anyway_gives_the_url_and_is_audited_as_infected(monkeypatch, store):
    store.document = stored_doc()
    scans_say(monkeypatch, VIRUS)
    body = as_user().get("/documents/download/f1?allow_infected=true").json()
    assert body["url"] == "https://s3/ops/old" and body["scan_result"] == "infected"
    assert store.audit == ["download_infected"]


def test_download_of_a_clean_file_is_normal(monkeypatch, store):
    store.document = stored_doc()
    scans_say(monkeypatch, CLEAN)
    body = as_user().get("/documents/download/f1").json()
    assert body["url"] and body["scan_result"] == "clean" and store.audit == ["download"]


def test_download_is_refused_when_the_scanner_is_down(monkeypatch, store):
    store.document = stored_doc()
    scanner_is_down(monkeypatch)
    res = as_user().get("/documents/download/f1")
    assert res.status_code == 503 and store.audit == []


def test_a_locked_file_is_still_not_downloadable_or_scanned(monkeypatch, store):
    store.document = stored_doc(locked=True)
    res = as_user().get("/documents/download/f1")
    assert res.status_code == 403 and store.scan_logs == []


def test_view_of_an_infected_file_warns_first(monkeypatch, store):
    store.document = {**stored_doc(), "display_name": "x.pdf"}
    monkeypatch.setattr(s3_client, "generate_view_url", lambda key, ct: f"https://s3/view/{key}")
    scans_say(monkeypatch, VIRUS)
    client = as_user()
    assert client.get("/documents/view/f1").json()["infected"] is True
    body = client.get("/documents/view/f1?allow_infected=true").json()
    assert body["url"] == "https://s3/view/ops/old" and body["scan_result"] == "infected"


# ---- admin scan log
def test_admin_can_read_the_scan_log_and_an_employee_cannot(monkeypatch):
    import admin

    seen = {}
    monkeypatch.setattr(
        admin, "get_scan_logs",
        lambda department=None, result=None, limit=200: seen.update(result=result) or [{"file_name": "a.txt"}],
    )
    assert as_user(USER).get("/admin/scan-logs").status_code == 403
    res = as_user(ADMIN).get("/admin/scan-logs?result=infected")
    assert res.status_code == 200 and res.json()["logs"] == [{"file_name": "a.txt"}]
    assert seen["result"] == "infected"


# ---- the receipt condition itself
_real_consume = dynamodb_client.consume_scan_receipt  # captured before the autouse stub


def test_the_receipt_condition_binds_user_name_size_and_single_use(monkeypatch):
    calls = []

    class Table:
        def update_item(self, **kw):
            calls.append(kw)

    monkeypatch.setattr(dynamodb_client, "_scan_logs_table", Table())
    _real_consume("ops", "scan-1", "a@dept.test", "plan.pdf", 100)

    kw = calls[0]
    assert kw["Key"] == {"department": "ops", "scan_id": "scan-1"}
    for part in ("user_email = :u", "file_name = :n", "file_size = :s",
                 "receipt_used = :f", "expires_at > :now", "#r IN"):
        assert part in kw["ConditionExpression"]
    values = kw["ExpressionAttributeValues"]
    assert (values[":u"], values[":n"], values[":s"], values[":f"], values[":t"]) == (
        "a@dept.test", "plan.pdf", 100, False, True
    )
    assert {values[":clean"], values[":partial"]} == {"clean", "not_fully_scanned"}
