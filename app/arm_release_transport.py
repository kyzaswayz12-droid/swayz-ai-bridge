"""ARM decision transport; never grants installation authority."""
import json
import re
import os
import stat
from pathlib import Path
import httpx
from .arm_release_control import decision_receipt

def read_key(path):
    p=Path(path)
    if not p.is_absolute() or p.resolve()!=p:
        raise PermissionError("Pinned receipt key required")
    fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as f:
        info=os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_mode&0o077 or not 32<=info.st_size<=128:
            raise PermissionError("Private receipt key required")
        return f.read(129)

def submit_decision(body,timestamp,signature,*,env,now):
    if env.get("SWAYZ_ARM_SLACK_ENABLED")!="1":
        raise PermissionError("ARM intake disabled")
    raw,sig=decision_receipt(body,timestamp,signature,slack_secret=env["SLACK_SIGNING_SECRET"],
        owner=env["SWAYZ_ARM_OWNER"],channel=env["SWAYZ_ARM_CHANNEL"],team=env["SWAYZ_ARM_TEAM"],
        key=read_key(env["SWAYZ_ARM_RECEIPT_KEY_FILE"]),now=now,enabled=True)
    ca=Path(env["SWAYZ_CONTROL_CA_FILE"])
    if not ca.is_absolute() or ca.resolve()!=ca or not ca.is_file() or ca.stat().st_mode&0o022:
        raise PermissionError("Protected CA required")
    with httpx.Client(verify=str(ca),trust_env=False,follow_redirects=False,timeout=5) as client:
        response=client.post("https://10.106.0.3:8443/arm/decision",content=raw,
            headers={"Content-Type":"application/json","X-Swayz-Arm-Signature":sig})
        response.raise_for_status()
        result=response.json()
    doc=json.loads(raw)
    expected="approved_pending_independent_signature" if doc["decision"]=="approve" else "rejected"
    if (not isinstance(result,dict) or set(result)!={"request_sha256","state","execution_authorised"}
            or result["request_sha256"]!=doc["request_sha256"] or result["state"]!=expected
            or result["execution_authorised"] is not False):
        raise PermissionError("Unconfirmed ARM receipt")
    return result
