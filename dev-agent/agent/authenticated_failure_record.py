"""Root-side evidence collection. Diagnostic text remains untrusted.

No correction authority is created here. In particular, a signed nonzero
exit status is not proof of an assertion failure or reconciled billing.
"""
import hashlib
import json
from .executor_terminal_evidence import verify_terminal
from .development_failure_evidence import diagnose


def canonical_digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(",",":"),
                                     ensure_ascii=True).encode("ascii")).hexdigest()


def collect_failure(envelope,key,*,identity,journal_record):
    terminal=verify_terminal(envelope,key,**identity)
    if not isinstance(journal_record,(tuple,list)) or len(journal_record)!=3:
        raise ValueError("Terminal journal record required")
    state,exit_code,excerpt=journal_record
    if state!=terminal["state"] or not isinstance(excerpt,str) or len(excerpt)>12000:
        raise PermissionError("Journal and signed terminal state disagree")
    if state=="passed" and (type(exit_code) is not int or exit_code!=0):
        raise PermissionError("Inconsistent successful exit")
    if state=="failed" and (type(exit_code) is not int or not 0<exit_code<=255):
        raise PermissionError("Inconsistent failed exit")
    bound="exit_code" in terminal and "output_sha256" in terminal
    if bound and (terminal["exit_code"]!=exit_code or terminal["output_sha256"]!=hashlib.sha256(excerpt.encode("utf-8")).hexdigest()):
        raise PermissionError("Signed diagnostic record mismatch")
    category=diagnose(state,exit_code,excerpt)
    return {"job_id":identity["job_id"],"state":state,"exit_code":exit_code,
            "cleanup_verified":terminal["cleanup_verified"],
            "terminal_sha256":canonical_digest(envelope),
            "journal_sha256":canonical_digest([identity["job_id"],state,exit_code,excerpt]),
            "diagnostic_category":category,
            "diagnostic_output_authenticated":bound,
            "failure_cause_verified":False,"budget_reconciled":False,
            "correction_authorised":False}
