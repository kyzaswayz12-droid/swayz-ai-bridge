import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock

from app.completion_reporting import register_slack_job, report_due_jobs
from app.core import Store


class CompletionReportingTests(unittest.IsolatedAsyncioTestCase):
    async def test_unknown_worker_detail_stays_out_of_slack(self):
        for detail in ({"stage": "grant", "code": "<@U1>"}, {"stage": "private text", "code": "timeout"}):
            with self.subTest(detail=detail):
                store = Store()
                self.addCleanup(store.close)
                job = register_slack_job(store, "C1", "123.2", "123.1")
                client, post = Mock(), AsyncMock(return_value=True)
                client.request.return_value = {"state": "provider_dispatch_failed", "failure_detail": detail}
                await report_due_jobs(store, "C1", client, post, 1000)
                post.assert_awaited_once_with("C1", "123.1", f"Job {job}: GPT–Claude provider run failed.")

    async def test_passed_development_job_posts_the_full_patch_in_the_original_thread(self):
        store = Store()
        self.addCleanup(store.close)
        job = register_slack_job(store, "C1", "123.2", "123.1")
        revision = "a" * 40
        patch = "--- a/label.py\n+++ b/label.py\n@@ -1 +1 @@\n-return value\n+return value.strip()\n"
        client = Mock()
        client.request.side_effect = [
            {"state": "held"},
            {"state": "passed", "cleanup_verified": True, "review_patch": {"base_sha": revision, "patch": patch}},
        ]
        post = AsyncMock(return_value=True)
        await report_due_jobs(store, "C1", client, post, 1000)
        post.assert_not_awaited()
        await report_due_jobs(store, "C1", client, post, 1015)
        post.assert_awaited_once_with(
            "C1", "123.1", f"Job {job}: passed. Cleanup: verified.\n\nReview patch for {revision}\n\n{patch}",
            plain_text=True,
        )

    async def test_held_job_reports_once_to_original_thread_after_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            db = str(Path(directory) / "bridge.sqlite3")
            store = Store(db)
            channel, event_ts, thread_ts = "C1", "123.2", "123.1"
            job_id = register_slack_job(store, channel, event_ts, thread_ts)
            client = Mock()
            client.request.side_effect = [
                {"state": "held"},
                {"state": "passed", "cleanup_verified": True},
            ]
            post = AsyncMock(return_value=True)
            try:
                await report_due_jobs(store, channel, client, post, 1000)
                post.assert_not_awaited()
                await report_due_jobs(store, channel, client, post, 1015)
            finally:
                store.close()
            reopened = Store(db)
            try:
                register_slack_job(reopened, channel, event_ts, thread_ts)
                await report_due_jobs(reopened, channel, client, post, 1030)
            finally:
                reopened.close()
            post.assert_awaited_once_with(channel, thread_ts, f"Job {job_id}: passed. Cleanup: verified.")

    async def test_ambiguous_delivery_stays_claimed(self):
        store = Store()
        try:
            register_slack_job(store, "C1", "123.1", "123.1")
            client = Mock()
            client.request.return_value = {"state": "blocked"}
            post = AsyncMock(return_value=False)
            await report_due_jobs(store, "C1", client, post, 1000)
            await report_due_jobs(store, "C1", client, post, 1015)
            post.assert_awaited_once()
            self.assertIn("Cleanup: unavailable.", post.call_args.args[2])
        finally:
            store.close()

    async def test_concurrent_polls_only_post_once(self):
        store = Store()
        try:
            register_slack_job(store, "C1", "123.1", "123.1")
            client = Mock()
            client.request.return_value = {"state": "passed"}
            post = AsyncMock(return_value=True)
            await asyncio.gather(
                report_due_jobs(store, "C1", client, post, 1000),
                report_due_jobs(store, "C1", client, post, 1000),
            )
            post.assert_awaited_once()
        finally:
            store.close()

    async def test_provider_failure_is_reported_to_original_thread_once(self):
        for state, message in (
            ("provider_dispatch_failed", "GPT–Claude provider run failed."),
            ("review_rejected", "Claude rejected the proposal."),
            ("snapshot_preparation_failed", "Reviewed test could not be prepared."),
        ):
            with self.subTest(state=state):
                store = Store()
                try:
                    job = register_slack_job(store, "C1", "123.2", "123.1")
                    client = Mock()
                    client.request.return_value = {"state": state}
                    post = AsyncMock(return_value=True)
                    await report_due_jobs(store, "C1", client, post, 1000)
                    await report_due_jobs(store, "C1", client, post, 1015)
                    post.assert_awaited_once_with("C1", "123.1", f"Job {job}: {message}")
                finally:
                    store.close()
