"""Read-only development failure diagnostics; never authorises execution.

Container output is untrusted, including apparent unittest summaries. Only
the journal state and exit code are authoritative under the installed writer
contract; output patterns are diagnostic hints, never proof of a coding
failure. No raw output is emitted by this module.
"""
import argparse
import hashlib
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path

JOB = re.compile(r"slack-[a-f0-9]{24}")
SUMMARY = re.compile(r"(?m)^Ran ([1-9][0-9]{0,5}) tests? in [0-9.]+s$")
FAILED = re.compile(r"(?m)^FAILED \(([^\r\n]{1,100})\)$")
ASSERTION = re.compile(r"(?m)^AssertionError(?::|$)")
IMPORT = re.compile(r"(?m)^(?:ModuleNotFoundError|ImportError):")
FAILURE = re.compile(r"(?m)^FAIL: ")
ERROR = re.compile(r"(?m)^ERROR: ")


def diagnose(state, exit_code, excerpt):
    if state not in ("passed", "failed", "blocked"):
        return "nonterminal"
    if state == "blocked":
        return "blocked_manual_review"
    if state == "passed":
        return "passed" if type(exit_code) is int and exit_code == 0 else "inconsistent"
    if type(exit_code) is not int or exit_code <= 0:
        return "unknown_failure"
    if not isinstance(excerpt, str) or len(excerpt) >= 12000:
        return "missing_or_truncated_output"
    if exit_code != 1 or not SUMMARY.search(excerpt) or not FAILED.search(excerpt):
        return "unknown_failure"
    if IMPORT.search(excerpt):
        return "possible_dependency_failure"
    if ERROR.search(excerpt):
        return "possible_test_exception"
    if FAILURE.search(excerpt) and ASSERTION.search(excerpt):
        return "possible_assertion_failure"
    if FAILURE.search(excerpt):
        return "possible_test_failure"
    return "unknown_failure"


def read_evidence(db, job_id):
    if not isinstance(job_id, str) or not JOB.fullmatch(job_id):
        raise ValueError("Invalid Slack job identity")
    row = db.execute("SELECT state,exit_code,result_excerpt,updated_utc FROM worker_jobs WHERE job_id=?",
                     (job_id,)).fetchone()
    if row is None:
        return {"job_id":job_id,"category":"not_found","correction_authorised":False}
    state, exit_code, excerpt, updated = row
    digest = hashlib.sha256(json.dumps([job_id,state,exit_code,excerpt,updated],
                                     ensure_ascii=True,separators=(",",":")).encode("ascii")).hexdigest()
    return {"job_id":job_id,"state":state,"exit_code":exit_code,"updated_utc":updated,
            "evidence_sha256":digest,"category":diagnose(state,exit_code,excerpt),
            "output_chars":len(excerpt) if isinstance(excerpt,str) else None,
            "cleanup_inferred_from_state":state in ("passed","failed"),
            "cleanup_independently_verified":False,
            "correction_authorised":False,
            "diagnostic_only":True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("journal", type=Path)
    parser.add_argument("job_id")
    args = parser.parse_args()
    with closing(sqlite3.connect(args.journal.resolve().as_uri()+"?mode=ro",uri=True,timeout=5)) as db:
        db.execute("PRAGMA query_only=ON")
        print(json.dumps(read_evidence(db,args.job_id),sort_keys=True))


if __name__ == "__main__":
    main()
