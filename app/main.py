"""Single-turn Slack router; restrict to a test channel."""
import asyncio
import json
import logging
import os
import time
from contextlib import asynccontextmanager, suppress
from pathlib import Path

import httpx
from app.completion_reporting import poll_job_reports, register_slack_job
from app.worker_control_dispatch import dispatch_bridge_control
from app.remote_control_client import RemoteControlClient
from app.core import Ignore
from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from app.core import (
    GENERIC_ERROR_TEXT, MAX_REPLY_CHARS, CallModel, Challenge, MissingConfig,
    Reply, Settings, Store, handle_event, valid_signature,
)

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger("swayz.bridge")
@asynccontextmanager
async def lifespan(_app: FastAPI):
    try:
        get_store()
    except Exception as exc:
        logger.critical("state database unavailable error=%s; check BRIDGE_DB_PATH and volume permissions", type(exc).__name__)
        raise
    reporter = None
    if completion_reporting_enabled():
        channel = Settings.from_env(os.environ).allowed_channel
        if channel:
            reporter = asyncio.create_task(
                poll_job_reports(get_store(), channel, make_remote_control_client, post_message)
            )
    try:
        yield
    finally:
        if reporter is not None:
            reporter.cancel()
            with suppress(asyncio.CancelledError):
                await reporter
        store = getattr(app.state, "store", None)
        if store is not None:
            store.close()
            del app.state.store


app = FastAPI(title="Swayz AI Bridge", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


def get_store() -> Store:
    store = getattr(app.state, "store", None)
    if store is None:
        store = Store(os.environ.get("BRIDGE_DB_PATH", "bridge.sqlite3"))
        app.state.store = store
    return store


def completion_reporting_enabled() -> bool:
    return all(os.environ.get(name) == "1" for name in (
        "SWAYZ_SLACK_COMPLETION_REPORTS_ENABLED",
        "SWAYZ_CONTROL_ROUTING_ENABLED",
        "SWAYZ_REMOTE_CONTROL_ENABLED",
    ))


def make_remote_control_client():
    key_file = Path(require_env("SWAYZ_CONTROL_AUTH_KEY_FILE"))
    if key_file.is_symlink() or not key_file.is_file():
        raise ValueError("Invalid worker key file")
    return RemoteControlClient(
        key=key_file.read_bytes(), ca_file=require_env("SWAYZ_CONTROL_CA_FILE")
    )


def require_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise MissingConfig(name)
    return value


def describe_error(exc: Exception) -> str:
    if isinstance(exc, MissingConfig):
        return f"missing env var {exc.name}"
    if isinstance(exc, httpx.HTTPStatusError):
        return f"{type(exc).__name__} status={exc.response.status_code}"
    return type(exc).__name__


async def generate(provider: str, prompt: str) -> str:
    instruction = "You are a concise assistant in a Slack test channel. Never claim to have performed external actions."
    async with httpx.AsyncClient(timeout=45) as client:
        if provider == "openai":
            response = await client.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": "Bearer " + require_env("OPENAI_API_KEY")},
                json={"model": require_env("OPENAI_MODEL"),
                      "messages": [{"role": "system", "content": instruction},
                                   {"role": "user", "content": prompt}],
                      "max_completion_tokens": 450},
            )
            response.raise_for_status()
            return response.json()["choices"][0]["message"]["content"] or "(empty response)"
        if provider != "anthropic":
            raise ValueError("Unknown provider")
        response = await client.post(
            "https://api.anthropic.com/v1/messages",
            headers={"x-api-key": require_env("ANTHROPIC_API_KEY"), "anthropic-version": "2023-06-01"},
            json={"model": require_env("ANTHROPIC_MODEL"), "max_tokens": 450,
                  "system": instruction, "messages": [{"role": "user", "content": prompt}]},
        )
        response.raise_for_status()
        return "".join(part["text"] for part in response.json()["content"] if part["type"] == "text")


async def post_message(channel: str, thread_ts: str, text: str, *, plain_text: bool = False) -> bool:
    if plain_text and len(text) > MAX_REPLY_CHARS:
        raise ValueError("Review patch exceeds the Slack reply limit")
    payload = {"channel": channel, "thread_ts": thread_ts, "text": text[:MAX_REPLY_CHARS]}
    if plain_text:
        payload.update(mrkdwn=False, parse="none", unfurl_links=False, unfurl_media=False)
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.post(
                "https://slack.com/api/chat.postMessage",
                headers={"Authorization": "Bearer " + require_env("SLACK_BOT_TOKEN")},
                json=payload,
            )
            response.raise_for_status()
            result = response.json()
            if not result.get("ok"):
                error_code = str(result.get("error", "unknown"))
                logger.error("slack rejected message error=%s", error_code[:64])
                return False
            return True
    except Exception as exc:
        logger.error("slack post failed error=%s", describe_error(exc))
        return False


async def process_message(channel: str, thread_ts: str, provider: str, prompt: str) -> None:
    try:
        text = await generate(provider, prompt)
    except Exception as exc:
        logger.error("model call failed provider=%s error=%s", provider, describe_error(exc))
        text = GENERIC_ERROR_TEXT
    await post_message(channel, thread_ts, text)


async def process_worker_control(payload, settings, store, now, validated_action):
    """Execute after Slack acknowledgement; do not block its HTTP response."""
    try:
        client = make_remote_control_client()
        action = await asyncio.to_thread(dispatch_bridge_control, payload, settings, store, now,
                                         remote_client=client, validated_action=validated_action)
    except Exception as exc:
        logger.exception("worker control background failure error=%s", describe_error(exc))
        action = Reply(validated_action.channel, validated_action.thread_ts,
                       "Swayz control unavailable; action NOT confirmed.")
    if isinstance(action, Reply):
        await post_message(action.channel, action.thread_ts, action.text)


async def process_arm_decision(body,timestamp,signature,channel,thread,now):
    from app.arm_release_transport import submit_decision
    try:
        result=await asyncio.to_thread(submit_decision,body,timestamp,signature,env=os.environ,now=now)
        message=("Release approval recorded; independent installation signature required. Nothing installed."
                 if result["state"]=="approved_pending_independent_signature" else "Release rejected. Nothing installed.")
    except Exception:
        message="ARM release decision NOT confirmed. No installation authorised by this response."
    await post_message(channel,thread,message,plain_text=True)


@app.get("/health")
async def health():
    return {"ok": True}


@app.post("/slack/events")
async def slack_events(request: Request, background_tasks: BackgroundTasks):
    body = await request.body()
    if not valid_signature(body, request.headers.get("x-slack-request-timestamp", ""),
                           request.headers.get("x-slack-signature", ""),
                           os.environ.get("SLACK_SIGNING_SECRET", "")):
        raise HTTPException(status_code=401, detail="Invalid Slack signature")
    try:
        payload = json.loads(body)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid JSON")
    if isinstance(payload, dict) and payload.get("type") == "url_verification":
        return {"challenge": str(payload.get("challenge", ""))}
    event=payload.get("event") if isinstance(payload,dict) else None
    text=event.get("text") if isinstance(event,dict) else None
    if isinstance(text,str) and text.strip().lower().startswith("swayz release"):
        # Never fall through to generic model or worker commands.
        if (os.environ.get("SWAYZ_ARM_SLACK_ENABLED")=="1"
                and payload.get("team_id")==os.environ.get("SWAYZ_ARM_TEAM")
                and event.get("type")=="message" and not event.get("bot_id") and not event.get("subtype")
                and event.get("user")==os.environ.get("SWAYZ_ARM_OWNER")
                and event.get("channel")==os.environ.get("SWAYZ_ARM_CHANNEL")
                and isinstance(event.get("ts"),str)):
            background_tasks.add_task(process_arm_decision,body,
                request.headers.get("x-slack-request-timestamp",""),
                request.headers.get("x-slack-signature",""),event["channel"],event["ts"],int(time.time()))
        return {"ok":True}
    settings = Settings.from_env(os.environ)
    store = get_store()
    now = time.time()
    if os.environ.get("SWAYZ_CONTROL_ROUTING_ENABLED") == "1":
        if os.environ.get("SWAYZ_REMOTE_CONTROL_ENABLED") == "1" and isinstance(payload, dict):
            event = payload.get("event")
            if isinstance(event, dict) and isinstance(event.get("text"), str) and event["text"].strip().lower().startswith("swayz "):
                validated = dispatch_bridge_control(payload, settings, store, now)
                if isinstance(validated, Reply):
                    operation = event["text"].split()[1].lower()
                    if (completion_reporting_enabled()
                            and (operation == "stage" or (operation == "approve"
                                 and os.environ.get("SWAYZ_SLACK_APPROVAL_INTAKE_ENABLED") == "1")
                                 or (operation == "run"
                                 and os.environ.get("SWAYZ_SLACK_DEVELOPMENT_INTAKE_ENABLED") == "1"))):
                        register_slack_job(store, validated.channel, event["ts"], validated.thread_ts)
                    background_tasks.add_task(process_worker_control, payload, settings, store, now, validated)
                return {"ok": True}
        control_action = dispatch_bridge_control(payload, settings, store, now)
        if isinstance(control_action, Reply):
            background_tasks.add_task(post_message, control_action.channel,
                                      control_action.thread_ts, control_action.text)
            return {"ok": True}
        if isinstance(control_action, Ignore) and control_action.reason != "not_control":
            return {"ok": True}
    action = handle_event(payload, settings, store, now)
    if isinstance(action, Challenge):
        return {"challenge": action.value}
    if isinstance(action, Reply):
        background_tasks.add_task(post_message, action.channel, action.thread_ts, action.text)
    elif isinstance(action, CallModel):
        background_tasks.add_task(process_message, action.channel, action.thread_ts, action.provider, action.prompt)
    else:
        logger.debug("ignored event reason=%s", action.reason)
    return {"ok": True}
