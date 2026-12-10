"""Exact one-shot approval selection; no live transports."""
import hashlib
import hmac
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from agent.slack_provider_dispatch import find_approval, dispatch_once
from deployment import swayz_dispatch_slack_provider as dispatcher


class ExactApprovalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db = self.root / "approval.db"
        self.key = b"k" * 32
        self.task = "Add risk regression tests"
        self.now = 1800000000
        with sqlite3.connect(self.db) as db:
            db.execute("CREATE TABLE slack_development_approvals(job_id TEXT PRIMARY KEY,signed_request BLOB,signature TEXT)")
        self.job = self.receipt(self.now - 10, self.task)
        self.other = self.receipt(self.now - 20, "Different task")

    def receipt(self, at, task):
        ts = str(at) + ".001"
        job = "slack-" + hashlib.sha256(("C123:" + ts).encode()).hexdigest()[:24]
        data = {"action":"approve_development","job_id":job,"nonce":"a"*32,"timestamp":at,
                "approval":{"user":"U123","channel":"C123","event_ts":ts,"thread_ts":ts,
                            "scope":"offline-development-v1","max_usd_cents":5,"task":task}}
        raw = json.dumps(data,sort_keys=True,separators=(",",":"),ensure_ascii=True).encode("ascii")
        sig = hmac.new(self.key,b"SWAYZ-CONTROL-V1\0"+raw,hashlib.sha256).hexdigest()
        with sqlite3.connect(self.db) as db:
            db.execute("INSERT INTO slack_development_approvals VALUES(?,?,?)",(job,raw,sig))
        return job

    def select(self, **overrides):
        args = dict(key=self.key,owner="U123",channel="C123",claims=self.root,now=self.now,
                    development=True,expected_job=self.job,expected_task=self.task)
        args.update(overrides)
        return find_approval(self.db,**args)

    def test_exact_selects_only_named_receipt(self):
        self.assertEqual(self.select().slack_job,self.job)
        self.assertIsNone(self.select(expected_job=self.other))
        self.assertIsNone(self.select(expected_job="slack-"+"f"*24))
        self.assertIsNone(self.select(expected_task="Other task"))

    def test_expired_future_wrong_owner_or_disarmed(self):
        self.assertIsNone(self.select(now=self.now+121))
        self.assertIsNone(self.select(now=self.now-11))
        self.assertIsNone(self.select(owner="U999"))
        self.assertIsNone(self.select(armed_at=self.now))

    def test_bad_signature_and_consumed(self):
        selected=self.select()
        calls=[]
        def fail(approval):
            calls.append(approval.slack_job)
            raise RuntimeError("fixture")
        with self.assertRaises(RuntimeError):
            dispatch_once(selected,claims=self.root,run_provider=fail,prepare_reviewed=None)
        self.assertEqual(calls,[self.job])
        self.assertIsNone(self.select())
        with self.assertRaises(FileExistsError):
            dispatch_once(selected,claims=self.root,run_provider=fail,prepare_reviewed=None)
        self.assertEqual(calls,[self.job])
        with sqlite3.connect(self.db) as db:
            db.execute("UPDATE slack_development_approvals SET signature=? WHERE job_id=?",("0"*64,self.other))
        self.assertIsNone(self.select(expected_job=self.other,expected_task="Different task"))

    def test_partial_arguments_fail_closed(self):
        with self.assertRaises(PermissionError):
            self.select(expected_task=None)
        with self.assertRaises(PermissionError):
            self.select(development=False)

    def test_entrypoint_requires_inactive_scheduler_and_resets_scope(self):
        with patch.object(dispatcher.os,"geteuid",return_value=0), patch.object(dispatcher.subprocess,"check_output",return_value=b"active\n"), patch.object(dispatcher,"main") as main:
            with self.assertRaises(PermissionError):
                dispatcher.run_exact(self.job,self.task,"tests/test_paper_risk_regression.py")
            main.assert_not_called()
        with patch.object(dispatcher.os,"geteuid",return_value=0), patch.object(dispatcher.subprocess,"check_output",return_value=b"inactive\n"), patch.object(dispatcher,"main",side_effect=RuntimeError("fixture")) as main:
            with self.assertRaises(RuntimeError):
                dispatcher.run_exact(self.job,self.task,"tests/test_paper_risk_regression.py")
            main.assert_called_once_with(expected_job=self.job,expected_task=self.task)
            self.assertIsNone(dispatcher._exact_file)
