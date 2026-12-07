"""Offline, append-only diagnostic memory. Not a source of execution authority.

Only bounded diagnostic codes and hashes are retained; no generated code, raw
logs, instructions or secrets. Entries are observations, not verified fixes.
A future trusted integration must authenticate provenance before promotion.
"""
import re
import sqlite3
from dataclasses import dataclass

HEX = re.compile(r"[a-f0-9]{64}")
COMMIT = re.compile(r"[a-f0-9]{40}")
JOB = re.compile(r"slack-[a-f0-9]{24}")
LESSONS = {
    "possible_assertion_failure": "check_assertion_and_interacting_conditions",
    "possible_test_exception": "inspect_fixture_and_exception",
    "possible_dependency_failure": "inspect_pinned_dependencies",
    "possible_test_failure": "inspect_test_expectations",
}


@dataclass(frozen=True)
class Observation:
    job_id: str
    evidence_sha256: str
    base_sha: str
    scope_sha256: str
    category: str


class DevelopmentLessonMemory:
    def __init__(self, path):
        self.db = sqlite3.connect(path, isolation_level=None, timeout=5)
        self.db.execute("""CREATE TABLE IF NOT EXISTS development_observations(
          job_id TEXT PRIMARY KEY, evidence_sha256 TEXT NOT NULL UNIQUE,
          base_sha TEXT NOT NULL, scope_sha256 TEXT NOT NULL,
          category TEXT NOT NULL)""")

    def close(self):
        self.db.close()

    def remember(self, observation):
        if not isinstance(observation, Observation):
            raise ValueError("Observation required")
        o = observation
        if not all(isinstance(v,str) and pattern.fullmatch(v) for v,pattern in (
            (o.job_id,JOB),(o.evidence_sha256,HEX),(o.base_sha,COMMIT),(o.scope_sha256,HEX)
        )) or o.category not in LESSONS:
            raise ValueError("Unsupported observation")
        values = (o.job_id,o.evidence_sha256,o.base_sha,o.scope_sha256,o.category)
        self.db.execute("BEGIN IMMEDIATE")
        try:
            prior = self.db.execute("SELECT * FROM development_observations WHERE job_id=? OR evidence_sha256=?",
                                    (o.job_id,o.evidence_sha256)).fetchall()
            if prior and prior != [values]:
                raise PermissionError("Conflicting observation identity")
            if not prior:
                self.db.execute("INSERT INTO development_observations VALUES(?,?,?,?,?)",values)
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        return not prior

    def hints(self, *, base_sha, scope_sha256):
        if not isinstance(base_sha,str) or not COMMIT.fullmatch(base_sha) or not isinstance(scope_sha256,str) or not HEX.fullmatch(scope_sha256):
            raise ValueError("Exact repository scope required")
        rows = self.db.execute("""SELECT category, COUNT(*) FROM development_observations
          WHERE base_sha=? AND scope_sha256=? GROUP BY category ORDER BY category""",
          (base_sha,scope_sha256)).fetchall()
        return [{"category":category,"observations":count,"review_check":LESSONS[category],
                 "verified_fix":False,"execution_authorised":False}
                for category,count in rows]
