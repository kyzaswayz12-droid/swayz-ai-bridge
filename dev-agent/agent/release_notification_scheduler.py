"""Bounded notification delivery under a separate unprivileged account."""
import os
import pwd
import json
import time
from pathlib import Path
from .release_stage_service import read_fixed
from .release_slack_delivery import deliver_pending

ACCOUNT="swayzarmnotify"
CONFIG=Path("/etc/swayz-arm/notification-policy.json")
TOKEN="/run/credentials/swayz-arm-notify.service/slack-token"
DB="/var/lib/swayz-arm-notify/outbox.sqlite3"

def run():
    uid=os.geteuid()
    if uid==0 or uid!=pwd.getpwnam(ACCOUNT).pw_uid:
        raise PermissionError("Dedicated notification account required")
    policy=json.loads(read_fixed(CONFIG,4096))
    if set(policy)!={"enabled","channel"}:
        raise PermissionError("Exact notification policy required")
    if policy["enabled"] is not True:
        return {"state":"disabled"}
    return deliver_pending({"SWAYZ_ARM_NOTIFICATIONS_ENABLED":"1",
        "SWAYZ_ARM_CHANNEL":policy["channel"],"SWAYZ_ARM_NOTIFICATION_TOKEN_FILE":TOKEN,
        "SWAYZ_ARM_NOTIFICATION_DB":DB},now=int(time.time())) or {"state":"idle"}
