# Capture-only research release checklist

Status: proposed; not an approval, installation or release tag.
Scope: independent prospective capture only. No settlement, fitting, choices,
reporter installation, policy changes, frozen experiment changes or trading.

## 1. Reviewed revision
- Record the exact full commit SHA, not a moving branch name.
- Review PR 87, PR 89 and PR 118, including their ancestor relationships and
  differences from the running learner revision. PR 88's frozen experiment
  must remain untouched. A green stacked PR is not proof of compatibility
  with the deployed revision or permission to merge.
- Record all four successful CI run IDs for the selected head and review warnings.
- Confirm the checkout is clean, owned by the administrator and not writable
  by research processes. Inspect the selected revision's six proposed units.
- Record the approved interpreter, Python/SQLite/dependency versions and
  exact source and destination paths. No use of the existing observer installer.

## 2. Read-only host preflight
From an already available, reviewed checkout, run with the approved interpreter:
```sh
git rev-parse HEAD
git status --porcelain
/opt/swayz/continuous-learning/.venv/bin/python -B -m trading.scenarios.intelligence_preflight ops/intelligence-research
```
Do not fetch, install, create approvals or start units as part of this check.
Record output and independently inspect current learner and observer service
health, clock synchronisation, filesystem capacity and resource headroom.
A schema-compatible result alone does not establish source identity.
Verify that there are no existing research approval markers or unexpected
research services. Review actual systemd-analyze diagnostics, not merely its
exit code. Benchmark in an isolated environment with measured CPU/RAM and
disk impact. Stop the release review on unavailable or inconsistent results.

## 3. Separately authorised capture trial
Only after explicit operator approval for the pinned revision, stage the
reviewed capture unit and timer alone. Keep settlement and training units
disabled; do not add --choices. Preserve the existing reporting configuration.
Record the original source highwater returned by the arm invocation and its
actual UTC start time in the operator evidence log. If arming fails, do not
infer or reconstruct the initial cursor. Use a fresh independent research
ledger for the first epoch; never overwrite any existing evidence.
Record the trial end time, source identity and worker logs, including failures.
Monitor source write errors, actual timer cadence, process resource usage and
database/sidecar growth against the preflight baseline. Any unexpected existing
learner degradation, fault or unauthorized activity stops the trial.

## 4. Acceptance evidence
Run the read-only intelligence_acceptance module with the original source,
research ledger, initial cursor and observed UTC start/end (Unix seconds).
Use a consistent source snapshot or stop only research capture at the trial
boundary. Do not stop the existing learner. Record the read-only assessment
output. The proposed minimum is 24 hours, 100 eligible source decisions,
95% verified captures, zero evidence mismatches or continuity faults and
zero non-capture activity. Investigate source completeness and independently
verify service liveness and resource consumption; the assessment cannot
prove these. Missing evidence is not a pass. A passing assessment is not
approval to enable settlement or training.

## 5. Stop and recover
Stop only the research capture timer/service, revoke only its approval marker,
preserve the ledger, logs and selected revision. Never reset a fault or cursor,
delete historical evidence or backfill prospective timestamps. Follow the
continuity-fault procedure in README.md. Subsequent settlement, training,
choices and reporter changes each require separate approval and review.

## Required operator record
Record: approved commit SHA; CI run IDs; dependency review; host preflight;
baseline service and resource observations; capture-only authorization;
initial cursor and actual arm time; end time; source identity; capture
assessment; health logs; shutdown result; independent review decision.
Unfilled fields are outstanding requirements, not inferred successes.
