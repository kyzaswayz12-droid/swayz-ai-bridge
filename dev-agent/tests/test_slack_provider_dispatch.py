import hashlib
import hmac
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock

from agent.slack_provider_dispatch import dispatch_once, find_approval


class SlackProviderDispatchTests(unittest.TestCase):
    key = b"x" * 32
    event_ts = "1795904170.669869"
    timestamp = 1795904171
    owner = "U123"
    channel = "C123"
    digest = "b" * 64

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.db = root / "approval.db"
        self.claims = root / "claims"
        self.claims.mkdir()
        self.job = "slack-" + hashlib.sha256(f"{self.channel}:{self.event_ts}".encode()).hexdigest()[:24]
        self.document = {
            "action": "approve_label_validator", "job_id": self.job, "nonce": "a" * 32,
            "timestamp": self.timestamp,
            "approval": {"channel": self.channel, "user": self.owner, "event_ts": self.event_ts,
                         "thread_ts": self.event_ts, "scope": "label-validator-v1", "max_usd_cents": 5},
        }
        with sqlite3.connect(self.db) as db:
            db.execute("CREATE TABLE slack_run_approvals (job_id TEXT PRIMARY KEY, signed_request BLOB, signature TEXT)")
        self.save()

    def save(self, *, auth_key=None):
        raw = json.dumps(self.document, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")
        signature = hmac.new(auth_key or self.key, b"SWAYZ-CONTROL-V1\0" + raw, hashlib.sha256).hexdigest()
        with sqlite3.connect(self.db) as db:
            db.execute("INSERT OR REPLACE INTO slack_run_approvals VALUES (?,?,?)", (self.job, raw, signature))

    def lookup(self, now=None, owner=None):
        return find_approval(self.db, key=self.key, owner=owner or self.owner, channel=self.channel,
                             claims=self.claims, now=now if now is not None else self.timestamp)

    def test_claim_precedes_provider_calls_and_cannot_be_replayed(self):
        approval = self.lookup()
        calls = []

        def provider(claimed):
            self.assertIsNone(self.lookup())
            self.assertRegex(claimed.provider_job, r"^swayzprovider20261128s[a-f0-9]{24}$")
            calls.append(claimed)
            return dict(job_id=claimed.provider_job, state="operator_review_required", provider_calls=2,
                        docker_executed=False, github_writes=0, proposal_sha256=self.digest)

        prepare = Mock(return_value={"job_id": self.job, "proposal_sha256": self.digest,
                                     "state": "awaiting_operator_approval", "metadata": "/root/test.json"})
        result = dispatch_once(approval, claims=self.claims, run_provider=provider, prepare_reviewed=prepare)
        prepare.assert_called_once_with(approval, self.digest)
        self.assertEqual(result["state"], "snapshot_ready")
        self.assertEqual((result["slack_job"], result["proposal_sha256"]), (self.job, self.digest))
        with self.assertRaises(FileExistsError):
            dispatch_once(approval, claims=self.claims, run_provider=provider, prepare_reviewed=prepare)
        self.assertEqual(calls, [approval])

    def test_expired_wrong_owner_and_forged_receipts_are_ignored(self):
        self.assertIsNone(self.lookup(now=self.timestamp + 121))
        self.assertIsNone(self.lookup(owner="U999"))
        self.save(auth_key=b"y" * 32)
        self.assertIsNone(self.lookup())

    def test_unknown_provider_outcome_is_terminal_for_dispatch(self):
        callback = Mock(side_effect=TimeoutError())
        with self.assertRaises(TimeoutError):
            dispatch_once(self.lookup(), claims=self.claims, run_provider=callback, prepare_reviewed=Mock())
        callback.assert_called_once()
        self.assertIsNone(self.lookup())
        saved = json.loads((self.claims / (self.job + ".result.json")).read_text())
        self.assertEqual(saved["state"], "provider_dispatch_failed")
        self.assertEqual(saved["failure_detail"], {"stage": "dispatch", "code": "timeout"})

    def test_provider_job_mismatch_is_rejected(self):
        approval = self.lookup()
        callback = Mock(return_value={"job_id": "wrong", "provider_calls": 2})
        with self.assertRaises(PermissionError):
            dispatch_once(approval, claims=self.claims, run_provider=callback, prepare_reviewed=Mock())
        self.assertIsNone(self.lookup())

    def test_rejected_review_is_never_staged(self):
        approval = self.lookup()
        prepare = Mock()
        result = dispatch_once(
            approval, claims=self.claims, prepare_reviewed=prepare,
            run_provider=lambda a: dict(job_id=a.provider_job, state="review_rejected", provider_calls=2,
                                        docker_executed=False, github_writes=0, proposal_sha256=self.digest),
        )
        prepare.assert_not_called()
        self.assertEqual(result["state"], "review_rejected")

    def test_offline_run_uses_the_exact_prepared_snapshot(self):
        approval = self.lookup()
        prepared = {"job_id": self.job, "proposal_sha256": self.digest,
                    "state": "awaiting_operator_approval", "metadata": "/root/test.json"}
        run = Mock(return_value={"state": "passed", "cleanup_verified": True})
        prepare = Mock(return_value=prepared)
        outcome = dispatch_once(
            approval, claims=self.claims, prepare_reviewed=prepare, execute_reviewed=run,
            run_provider=lambda a: dict(job_id=a.provider_job, state="operator_review_required", provider_calls=2,
                                        docker_executed=False, github_writes=0, proposal_sha256=self.digest),
        )
        run.assert_called_once_with(approval, prepared)
        self.assertEqual((outcome["state"], outcome["cleanup_verified"]), ("passed", True))
        self.assertIsNone(self.lookup())

    def test_rejection_does_not_run_the_offline_executor(self):
        approval = self.lookup()
        run = Mock()
        outcome = dispatch_once(
            approval, claims=self.claims, prepare_reviewed=Mock(), execute_reviewed=run,
            run_provider=lambda a: dict(job_id=a.provider_job, state="review_rejected", provider_calls=2,
                                        docker_executed=False, github_writes=0, proposal_sha256=self.digest),
        )
        run.assert_not_called()
        self.assertEqual(outcome["state"], "review_rejected")
