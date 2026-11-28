import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import requests

from scripts.receipt_status import inspect_receipt


class Response:
    def __init__(self, content=b"", status=200):
        self.content = content
        self.status_code = status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))

    def json(self):
        return json.loads(self.content.decode("utf-8"))


class Session:
    def __init__(self, responses):
        self.responses = responses

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def get(self, url, timeout):
        for suffix, response in self.responses.items():
            if url.endswith(suffix):
                return response
        return Response(status=404)


class ReceiptStatusTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "receipt.json"
        self.receipt = {
            "schema_version": 1,
            "status": "completed",
            "candidate_commit": "a" * 40,
        }
        self.raw = (json.dumps(self.receipt, sort_keys=True) + "\n").encode()
        self.path.write_bytes(self.raw)
        self.digest = hashlib.sha256(self.raw).hexdigest()

    def tearDown(self):
        self.temp.cleanup()

    def test_processed_record_must_match_local_receipt_sha_and_candidate(self):
        record = {
            "schema_version": 1,
            "status": "processed",
            "receipt_sha256": self.digest,
            "candidate_commit": "a" * 40,
            "processed_at": "2026-11-28T00:00:00+00:00",
        }
        payload = json.dumps(record).encode()
        with patch("scripts.receipt_status.requests.Session",
                   return_value=Session({f"/processed/{self.digest}.json": Response(payload)})):
            result = inspect_receipt(self.path, "ccvvv/AutoSubHub", "published-subscriptions")
        self.assertEqual(result["status"], "processed")
        self.assertTrue(result["verified"])

    def test_matching_pending_remote_bytes_are_uploaded_pending(self):
        with patch("scripts.receipt_status.requests.Session",
                   return_value=Session({"/latest.json": Response(self.raw)})):
            result = inspect_receipt(self.path, "ccvvv/AutoSubHub", "published-subscriptions")
        self.assertEqual(result["status"], "uploaded_pending")
        self.assertTrue(result["verified"])

    def test_missing_remote_receipt_is_unverified_not_processed(self):
        missing = Response(status=404)
        history = Response(json.dumps([]).encode())
        with patch("scripts.receipt_status.requests.Session",
                   return_value=Session({
                       ".json": missing,
                       "per_page=100": history,
                   })):
            result = inspect_receipt(self.path, "ccvvv/AutoSubHub", "published-subscriptions")
        self.assertEqual(result["status"], "unverified")
        self.assertFalse(result["verified"])

    def test_legacy_processed_receipt_is_verified_from_consumption_commit_history(self):
        parent = "c" * 40
        history = [{
            "commit": {"message": "[skip ci] Consume successfully processed phone receipt"},
            "parents": [{"sha": parent}],
        }]
        session = Session({
            "per_page=100": Response(json.dumps(history).encode()),
            f"/{parent}/receipts/latest.json": Response(self.raw),
        })
        with patch("scripts.receipt_status.requests.Session", return_value=session):
            result = inspect_receipt(self.path, "ccvvv/AutoSubHub", "published-subscriptions")
        self.assertEqual(result["status"], "processed")
        self.assertTrue(result["verified"])
        self.assertTrue(result["legacy_history_verified"])

    def test_network_failure_does_not_claim_success(self):
        class BrokenSession(Session):
            def get(self, url, timeout):
                raise requests.ConnectionError("offline")
        with patch("scripts.receipt_status.requests.Session", return_value=BrokenSession({})):
            with self.assertRaises(requests.ConnectionError):
                inspect_receipt(self.path, "ccvvv/AutoSubHub", "published-subscriptions")


if __name__ == "__main__":
    unittest.main()
