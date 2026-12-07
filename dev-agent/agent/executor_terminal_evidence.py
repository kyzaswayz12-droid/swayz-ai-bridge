"""Host-side terminal evidence envelope; not correction authority.

A protected executor signing key is required. The envelope authenticates
host-reported lifecycle facts, not the semantic truth of container output.
It does not establish paid-budget reconciliation or authorise a retry.
"""
import hashlib
import hmac
import json
import re

DOMAIN = b"SWAYZ-EXECUTOR-TERMINAL-V1\0"
JOB = re.compile(r"[A-Za-z0-9_-]{1,64}")
SHA = re.compile(r"[a-f0-9]{64}")
COMMIT = re.compile(r"[a-f0-9]{40}")
IMAGE = re.compile(r"sha256:[a-f0-9]{64}")
FIELDS = {"job_id","manifest_sha256","commit_sha","image_digest","state",
          "cleanup_verified","docker_executed","request_sha256"}


def canonical(document):
    if not isinstance(document,dict) or set(document) not in (FIELDS,FIELDS | {"exit_code","output_sha256"}):
        raise ValueError("Invalid terminal evidence fields")
    for field,pattern in (("job_id",JOB),("manifest_sha256",SHA),("commit_sha",COMMIT),
                          ("image_digest",IMAGE),("request_sha256",SHA)):
        if not isinstance(document[field],str) or not pattern.fullmatch(document[field]):
            raise ValueError("Invalid terminal evidence identity")
    if (document["state"] not in ("passed","failed","blocked")
            or type(document["cleanup_verified"]) is not bool
            or type(document["docker_executed"]) is not bool):
        raise ValueError("Invalid terminal evidence outcome")
    if document["state"] in ("passed","failed") and not (
            document["cleanup_verified"] and document["docker_executed"]):
        raise ValueError("Inconsistent terminal evidence outcome")
    if "exit_code" in document:
        code=document["exit_code"]
        if ((code is not None and (type(code) is not int or not -255<=code<=255))
                or (document["state"]=="passed" and code!=0)
                or (document["state"]=="failed" and (code is None or code==0))
                or not isinstance(document["output_sha256"],str)
                or not SHA.fullmatch(document["output_sha256"])):
            raise ValueError("Invalid diagnostic binding")
    return json.dumps(document,sort_keys=True,separators=(",",":"),ensure_ascii=True).encode("ascii")


def sign_terminal(document, key):
    if not isinstance(key,bytes) or len(key)<32:
        raise ValueError("Protected signing key required")
    raw=canonical(document)
    return {"document":json.loads(raw),"signature":hmac.new(key,DOMAIN+raw,hashlib.sha256).hexdigest()}


def verify_terminal(envelope, key, *, job_id, manifest_sha256, commit_sha,
                    image_digest, request_sha256):
    if not isinstance(envelope,dict) or set(envelope)!={"document","signature"}:
        raise ValueError("Invalid terminal envelope")
    document=envelope["document"]
    expected=sign_terminal(document,key)
    signature=envelope["signature"]
    if not isinstance(signature,str) or not SHA.fullmatch(signature) or not hmac.compare_digest(expected["signature"],signature):
        raise PermissionError("Invalid terminal signature")
    if (document["job_id"],document["manifest_sha256"],document["commit_sha"],
        document["image_digest"],document["request_sha256"]) != (
        job_id,manifest_sha256,commit_sha,image_digest,request_sha256):
        raise PermissionError("Terminal evidence identity mismatch")
    return {**document,"host_signature_verified":True,
            "failure_cause_verified":False,"budget_reconciled":False,
            "correction_authorised":False}
