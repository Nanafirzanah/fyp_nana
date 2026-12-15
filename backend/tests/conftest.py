"""
Test setup for the backend.

config.py refuses to import without these variables, so set dummy values before
anything imports the app. The tests never touch AWS: every S3/DynamoDB call is
replaced with a fake in the test itself.
"""

import os
import sys

os.environ.setdefault("COGNITO_USER_POOL_ID", "test-pool")
os.environ.setdefault("COGNITO_APP_CLIENT_ID", "test-client")
os.environ.setdefault("S3_BUCKET_NAME", "test-bucket")
os.environ.setdefault("RESEND_API_KEY", "test")
os.environ.setdefault("RESEND_FROM_EMAIL", "test@example.com")
os.environ.setdefault("AWS_REGION", "ap-southeast-2")
os.environ.setdefault("AWS_DEFAULT_REGION", "ap-southeast-2")

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def scanning_is_clean(monkeypatch):
    """
    By default every scan says "clean" and no scan record touches DynamoDB, so the tests
    never need clamd or AWS. A test that cares about scanning overrides these.
    """
    import dynamodb_client
    import s3_client
    import scanner

    monkeypatch.setattr(scanner, "scan_bytes", lambda data: scanner.ScanResult("clean"))
    monkeypatch.setattr(scanner, "scan_chunks", lambda chunks: scanner.ScanResult("clean"))
    monkeypatch.setattr(s3_client, "iter_object_chunks", lambda key, chunk_size=0: iter([b"data"]))
    monkeypatch.setattr(dynamodb_client, "create_scan_log", lambda **kw: {"scan_id": "log1", **kw})
    monkeypatch.setattr(dynamodb_client, "create_scan_receipt", lambda *a, **k: {"scan_id": "receipt1"})
    monkeypatch.setattr(dynamodb_client, "consume_scan_receipt", lambda *a, **k: None)


@pytest.fixture(autouse=True)
def no_real_aws(monkeypatch):
    """
    Without this a test that forgets a fake quietly talks to the real tables whenever AWS
    credentials exist (a developer's laptop) and fails only on a clean machine such as CI.
    Every real boto3 call goes through this one method, so refusing it covers DynamoDB,
    S3 and Cognito. (Signing a presigned URL is local and does not call it.)
    """
    import botocore.client

    def refuse(self, operation_name, api_params):
        raise AssertionError(f"a test reached the real AWS ({operation_name}); fake it")

    monkeypatch.setattr(botocore.client.BaseClient, "_make_api_call", refuse)
