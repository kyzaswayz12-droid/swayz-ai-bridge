"""Pure Slack ARM ingress. No network, installation or signing authority."""
import hashlib
import hmac
import json
import re
from .core import valid_signature

DOMAIN=b"SWAYZ-ARM-SLACK-DECISION-V1\0"
COMMAND=re.compile(r"swayz release (approve|reject) ([a-f0-9]{64})")

def decision_receipt(body,slack_timestamp,slack_signature,*,slack_secret,owner,channel,team,key,now,enabled=False):
    if enabled is not True:
        raise PermissionError("ARM Slack intake disabled")
    if (type(now) is not int or not isinstance(body,bytes) or len(body)>16384
            or not isinstance(key,bytes) or len(key)<32
            or not isinstance(owner,str) or not re.fullmatch(r"[UW][A-Z0-9]{2,31}",owner)
            or not isinstance(channel,str) or not re.fullmatch(r"[CG][A-Z0-9]{2,31}",channel)
            or not isinstance(team,str) or not re.fullmatch(r"T[A-Z0-9]{2,31}",team)):
        raise PermissionError("Pinned Slack ingress configuration required")
    if not valid_signature(body,slack_timestamp,slack_signature,slack_secret,now=now):
        raise PermissionError("Invalid Slack signature")
    payload=json.loads(body)
    if not isinstance(payload,dict) or payload.get("type")!="event_callback" or payload.get("team_id")!=team:
        raise PermissionError("Unexpected Slack workspace")
    event=payload.get("event")
    if (not isinstance(event,dict) or event.get("type")!="message" or event.get("bot_id")
            or event.get("subtype") or event.get("user")!=owner or event.get("channel")!=channel):
        raise PermissionError("Unexpected Slack identity")
    ts=event.get("ts")
    if not isinstance(ts,str) or not re.fullmatch(r"[0-9]{1,15}\.[0-9]{1,9}",ts):
        raise PermissionError("Invalid event timestamp")
    if not 0<=now-int(ts.split(".")[0])<=60:
        raise PermissionError("Stale Slack event")
    text=event.get("text")
    match=COMMAND.fullmatch(text) if isinstance(text,str) else None
    if not match:
        raise PermissionError("Exact release decision required")
    decision,request=match.groups()
    # Deterministic event nonce prevents generating multiple identities on retry.
    nonce=hashlib.sha256((team+":"+channel+":"+ts).encode("ascii")).hexdigest()
    document={"request_sha256":request,"decision":decision,"owner":owner,
              "channel":channel,"event_ts":ts,"nonce":nonce,"timestamp":now}
    raw=json.dumps(document,sort_keys=True,separators=(",",":"),ensure_ascii=True).encode("ascii")
    return raw,hmac.new(key,DOMAIN+raw,hashlib.sha256).hexdigest()
