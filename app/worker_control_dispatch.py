"""Pure Bridge-side control integration.

The bridge invokes this only after Slack HTTP signature verification.
The caller must enforce channel/user allowlists and durable deduplication.
No control service is enabled by importing this module.
"""
from .control import handle_control_event, CORRECTION_COMMAND
from .completion_reporting import PROVIDER_FAILURE_MESSAGES, failure_summary, slack_job_id
from .core import Ignore, Reply
import logging
import os

logger = logging.getLogger("swayz.bridge.control")


def format_upgrade_suggestions(result):
    fields = ("passed", "failed", "blocked")
    counts = result.get("recent_outcomes")
    enabled = result.get("development_enabled")
    if (result.get("action") != "suggest" or type(enabled) is not bool
            or not isinstance(counts, dict) or set(counts) != set(fields)
            or any(type(value) is not int or value < 0 for value in counts.values())
            or sum(counts.values()) > 20):
        raise ValueError("Invalid worker upgrade signals")

    total = sum(counts.values())
    summary = ", ".join(f"{counts[field]} {field}" for field in fields)
    suggestions = []
    if counts["blocked"]:
        suggestions.append("Report why each job was blocked. Add a regression test for the most common cause.")
    if counts["failed"]:
        suggestions.append("Include the first failing test and a redacted error summary in the original Slack thread.")
    if not enabled:
        suggestions.append("Enable the development route for one approved repository and verify a complete Slack job.")
    elif not counts["passed"]:
        suggestions.append("Run a known small offline change to establish a passing baseline before expanding the worker's scope.")
    if not suggestions:
        suggestions.append("Try one small feature in a dedicated, approved source-code profile and verify the returned diff.")
    if len(suggestions) < 3:
        suggestions.append("Attach a downloadable patch so larger changes are easier to review and apply.")
    return "\n".join([
        "Worker upgrade suggestions",
        f"Recent recorded Slack executions ({total} of up to 20): {summary}.",
        "",
        *(f"{number}. {suggestion}" for number, suggestion in enumerate(suggestions, 1)),
    ])


def dispatch_bridge_control(payload, settings, store, now, *, remote_client=None, validated_action=None):
    if remote_client is None:
        return handle_control_event(payload, settings, store, now)
    action = validated_action if validated_action is not None else handle_control_event(payload, settings, store, now)
    if not isinstance(action, Reply):
        return action
    parts = payload["event"]["text"].strip().split()
    operation = parts[1].lower()
    job_id = parts[2] if operation == "job" else None
    task = None
    if operation in ("develop", "stage"):
        task = payload["event"]["text"].strip().split(None, 2)[2].strip()
        event = payload["event"]
        job_id = slack_job_id(event["channel"], event["ts"])
    if operation == "job":
        operation = "job_status"
    try:
        correction = CORRECTION_COMMAND.fullmatch(payload["event"]["text"].strip())
        if correction:
            if os.environ.get("SWAYZ_SLACK_CORRECTION_INTAKE_ENABLED") != "1":
                return Reply(action.channel, action.thread_ts, "Slack correction approval intake is disabled.")
            event = payload["event"]
            child, fingerprint = correction.groups()
            approval = {"user":event["user"],"channel":event["channel"],
                        "event_ts":event["ts"],"request_sha256":fingerprint,
                        "scope":"development-correction-v1","max_usd_cents":5}
            result = remote_client.request("approve_correction", job_id=child, approval=approval)
            if (result.get("action"),result.get("job_id"),result.get("state"),
                    result.get("request_sha256"),result.get("execution_authorised")) != (
                    "approve_correction",child,"receipt_pending_privileged_verification",fingerprint,False):
                raise ValueError("Correction approval unconfirmed")
            if result["execution_authorised"] is not False:
                raise ValueError("Unexpected execution authority")
            store.register_job_report(child, action.channel, action.thread_ts)
            return Reply(action.channel, action.thread_ts,
                         f"Correction receipt received for {child}, USD 0.05 cap. Awaiting privileged verification. Execution remains disabled.")
        if operation in ("approve", "run"):
            development = operation == "run"
            feature_flag = ("SWAYZ_SLACK_DEVELOPMENT_INTAKE_ENABLED" if development
                            else "SWAYZ_SLACK_APPROVAL_INTAKE_ENABLED")
            if os.environ.get(feature_flag) != "1":
                return Reply(action.channel, action.thread_ts, "Slack approval intake is disabled.")
            event = payload["event"]
            job_id = slack_job_id(event["channel"], event["ts"])
            approval = {
                "channel": event["channel"], "user": event["user"],
                "event_ts": event["ts"], "thread_ts": action.thread_ts,
                "scope": "label-validator-v1", "max_usd_cents": 5,
            }
            remote_action = "approve_development" if development else "approve_label_validator"
            if development:
                approval["scope"] = "offline-development-v1"
                approval["task"] = event["text"].strip().split(None, 2)[2]
            result = remote_client.request(remote_action, job_id=job_id, approval=approval)
            if (result.get("action"), result.get("job_id"), result.get("state")) != (
                    remote_action, job_id, "held"):
                raise ValueError("Slack approval unconfirmed")
            label = "offline development" if development else "label-validator"
            message = f"Approval recorded for {job_id}: {label}, USD 0.05 cap. Held awaiting dispatcher."
        elif operation in ("develop", "stage"):
            result = remote_client.request(operation, job_id=job_id, task=task)
        else:
            result = remote_client.request(operation, job_id=job_id)
        if operation in ("approve", "run"):
            return Reply(action.channel, action.thread_ts, message)
        if operation == "stop":
            if result.get("action") != "stop" or result.get("stopped") is not True:
                raise ValueError("Stop unconfirmed")
            message = "Swayz control-service stop recorded; worker execution shutdown not yet verified."
        elif operation == "status":
            if result.get("action") != "status" or type(result.get("stopped")) is not bool:
                raise ValueError("Status unconfirmed")
            message = "Swayz control stop: ENGAGED (worker state unverified)" if result["stopped"] else "Swayz control stop: NOT ENGAGED (worker state unverified)"
        elif operation == "suggest":
            message = format_upgrade_suggestions(result)
        elif operation == "stage":
            if result.get("action") != "stage" or result.get("job_id") != job_id or result.get("state") != "held":
                raise ValueError("Held staging unconfirmed")
            message = "Development task held: " + job_id + " (not executable; emergency stop unchanged)."
        elif operation == "develop":
            if result.get("action") != "develop" or result.get("job_id") != job_id or result.get("state") != "queued":
                raise ValueError("Development admission unconfirmed")
            message = "Development task queued: " + job_id + " (execution disabled until authorised)."
        else:
            if result.get("action") != "job_status" or result.get("job_id") != job_id:
                raise ValueError("Job status unconfirmed")
            if result.get("state") not in ({"not_found", "held", "queued", "claimed", "done", "admitted", "running", "passed", "failed", "blocked"} | PROVIDER_FAILURE_MESSAGES.keys()):
                raise ValueError("Invalid job state")
            message = "Job " + job_id + ": " + result["state"]
            detail = failure_summary(result)
            if detail:
                message += "." + detail
    except Exception as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        logger.exception("remote control failed operation=%s job_id=%s error=%s status=%s",
                         operation, job_id, type(exc).__name__, status)
        message = ("Worker upgrade suggestions are unavailable."
                   if operation == "suggest" else "Swayz control unavailable; action NOT confirmed.")
    return Reply(action.channel, action.thread_ts, message)
