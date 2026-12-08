"""Restricted Slack notification transport. No signing or installation authority."""
import json
import re
import http.client
from pathlib import Path
from .release_decision_service import private_file

def build_sender(env):
    if env.get("SWAYZ_ARM_NOTIFICATIONS_ENABLED")!="1":
        return None
    channel=env.get("SWAYZ_ARM_CHANNEL","")
    if not re.fullmatch(r"[CG][A-Z0-9]{2,31}",channel):
        raise PermissionError("Pinned channel required")
    path=private_file(env["SWAYZ_ARM_NOTIFICATION_TOKEN_FILE"])
    import os
    import stat
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as f:
        info=os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.geteuid() or info.st_mode&0o077:
            raise PermissionError("Private notification credential required")
        token=f.read(1025).decode("ascii").strip()
    if not re.fullmatch(r"xoxb-[A-Za-z0-9-]{10,1000}",token):
        raise PermissionError("Invalid notification credential")
    def send(destination,message):
        if destination!=channel or not isinstance(message,str) or not 1<=len(message)<=3500:
            raise PermissionError("Notification outside pinned scope")
        connection=http.client.HTTPSConnection("slack.com",443,timeout=5)
        try:
            body=json.dumps({"channel":channel,"text":message,"mrkdwn":False,
                "parse":"none","unfurl_links":False,"unfurl_media":False}).encode()
            connection.request("POST","/api/chat.postMessage",body=body,
                headers={"Authorization":"Bearer "+token,"Content-Type":"application/json"})
            response=connection.getresponse()
            data=response.read(16385)
            if response.status!=200 or len(data)>16384:
                return False
            result=json.loads(data)
            return (isinstance(result,dict) and result.get("ok") is True
                and result.get("channel")==channel and isinstance(result.get("ts"),str)
                and re.fullmatch(r"[0-9]{1,15}\.[0-9]{1,9}",result["ts"]) is not None)
        except (OSError,ValueError,http.client.HTTPException):
            return False
        finally:
            connection.close()
    return send

def deliver_pending(env,*,now):
    """One bounded delivery attempt. No timer or automatic activation."""
    from .release_notification_outbox import NotificationOutbox
    sender=build_sender(env)
    if sender is None:
        return {"state":"disabled"}
    path=private_file(env["SWAYZ_ARM_NOTIFICATION_DB"])
    import os
    if path.parent.stat().st_uid!=os.geteuid() or path.parent.stat().st_mode&0o077:
        raise PermissionError("Private outbox directory required")
    outbox=NotificationOutbox(path,channel=env["SWAYZ_ARM_CHANNEL"])
    try:
        return outbox.deliver_one(sender,now=now)
    finally:
        outbox.close()
