"""Report completed held jobs using the bridge's read-only status client."""
import argparse
import asyncio
import hashlib
import logging
import os
import re
import time

from .core import Settings, Store


logger = logging.getLogger("swayz.bridge.completion")
PROVIDER_FAILURE_MESSAGES = {
    "provider_dispatch_failed": "GPT–Claude provider run failed.",
    "review_rejected": "Claude rejected the proposal.",
    "snapshot_preparation_failed": "Reviewed test could not be prepared.",
    "offline_dispatch_failed": "Offline execution could not be completed.",
}
_TERMINAL = frozenset({"passed", "failed", "blocked"}) | PROVIDER_FAILURE_MESSAGES.keys()
_SLACK_TS = re.compile(r"[0-9]{1,15}\.[0-9]{1,9}")


def slack_job_id(channel, event_ts):
    return "slack-" + hashlib.sha256(f"{channel}:{event_ts}".encode()).hexdigest()[:24]


def register_slack_job(store, channel, event_ts, thread_ts):
    if not _SLACK_TS.fullmatch(event_ts) or not _SLACK_TS.fullmatch(thread_ts):
        raise ValueError("Invalid Slack timestamp")
    job_id = slack_job_id(channel, event_ts)
    store.register_job_report(job_id, channel, thread_ts)
    return job_id


async def report_due_jobs(store, channel, client, post_message, now):
    for job_id, thread_ts in store.pending_job_reports(channel, now):
        store.record_job_report_check(job_id, now)
        try:
            result = await asyncio.to_thread(client.request, "job_status", job_id=job_id)
        except Exception as exc:
            logger.warning("job status unavailable job=%s error=%s", job_id, type(exc).__name__)
            continue
        state = result["state"]
        if state not in _TERMINAL or not store.claim_job_report(job_id):
            continue
        verified = result.get("cleanup_verified")
        cleanup = "verified" if verified is True else "unverified" if verified is False else "unavailable"
        if state in PROVIDER_FAILURE_MESSAGES:
            message = f"Job {job_id}: {PROVIDER_FAILURE_MESSAGES[state]}"
        else:
            message = f"Job {job_id}: {state}. Cleanup: {cleanup}."
        review_patch = result.get("review_patch")
        options = {}
        if state == "passed" and verified is True and review_patch is not None:
            message += f"\n\nReview patch for {review_patch['base_sha']}\n\n{review_patch['patch']}"
            options["plain_text"] = True
        # Keep a durable claim across an ambiguous Slack delivery. A restart or
        # another poll must not repost a message Slack might already have accepted.
        if await post_message(channel, thread_ts, message, **options):
            store.mark_job_report_sent(job_id)
        else:
            logger.error("completion delivery needs reconciliation job=%s", job_id)


async def poll_job_reports(store, channel, make_client, post_message):
    while True:
        try:
            if store.pending_job_reports(channel, int(time.time())):
                await report_due_jobs(store, channel, make_client(), post_message, int(time.time()))
        except Exception as exc:
            logger.error("completion polling failed error=%s", type(exc).__name__)
        await asyncio.sleep(15)


def main():
    parser = argparse.ArgumentParser(description="Register an existing top-level Slack job for reporting")
    parser.add_argument("job_id")
    parser.add_argument("message_ts")
    args = parser.parse_args()
    channel = Settings.from_env(os.environ).allowed_channel
    if not channel or slack_job_id(channel, args.message_ts) != args.job_id:
        parser.error("Job ID does not match this bridge's allowed channel and Slack timestamp")
    store = Store(os.environ.get("BRIDGE_DB_PATH", "bridge.sqlite3"))
    try:
        register_slack_job(store, channel, args.message_ts, args.message_ts)
    finally:
        store.close()
    print("SLACK_JOB_REPORT_REGISTERED", args.job_id)


if __name__ == "__main__":
    main()
