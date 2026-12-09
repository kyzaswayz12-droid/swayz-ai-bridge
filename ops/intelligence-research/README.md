# Independent intelligence research — proposed units only

Do not install or enable these units until PR #118 and its dependency chain have been reviewed, the selected commit pinned, and the operator has expressly authorised research activation. No installer is supplied. Existing paper-evidence, learner, rotation and frozen portfolio units are not to be restarted or modified.

## Preflight
- Confirm source and observer databases are distinct from the research destination, readable, and use matching decision identities. Confirm available disk, RAM, time synchronisation and existing service health.
- Run the synthetic benchmark in an isolated environment, first one scope and then a representative workload. Record peak RSS, wall/CPU time, capture and settlement throughput and database size. The proposed limits are provisional, not validated host capacity.
- Verify the proposed units with systemd-analyze verify on the target OS. Review the interpreter, pinned checkout, permissions and dependency versions. Do not use the existing paper evidence installer.
- Check the approval paths do not exist before staging units. Approval files are operator-controlled local gates, not cryptographically authenticated grants.

## Staged activation (requires separate operator approval)
1. Capture only: approve capture and enable only its proposed timer. No model decisions, settlement or training. Measure actual late capture rate, source write contention, CPU/RAM and disk growth. Fifteen seconds is a delay after completion, not a guaranteed fixed cadence.
2. Settlement: only after capture validation, approve settlement and enable its timer. Verify captured/settled/pending/mismatch counts and original fee provenance. Do not reinterpret missing outcomes as zero returns.
3. Training: only after workload testing and sufficient evidence, approve training and enable its timer. Keep the 120 independent windows, 28 UTC dates and 60 new windows refit floor. A scheduled run may legitimately publish zero models. Do not change registered promotion requirements.
4. Prospective model choices are deliberately disabled in the supplied capture unit. Separate review and authorisation must precede adding --choices. No order execution, promotion or capital allocation authority.

## Isolation and recovery
- Units have no network, restricted filesystem writes, CPU quotas and memory/time ceilings. These are defence in depth, not a guarantee of zero contention. Capture and settlement use separate short-lived processes; SQLite writer contention can still cause a failed invocation.
- To stop research, disable/stop ONLY the three proposed research timers and stop their services; revoke their local approval files. Do not delete evidence or reset the cursor. Preserve logs and database, record the pinned revision, inspect integrity and failure cause before restart. Any interruption may create missed capture windows; never backfill these as prospective observations.
- If training exceeds limits, preserve the last published model and review the failure. A forced termination may leave an orphan snapshot directory; inspect and clean only after confirming no research trainer is running. Do not delete the research database.
- Disk-backed snapshot limit is 256 MiB; reaching it requires a reviewed storage/retention design. Overall ledger growth, WAL size, host load and capture lateness need monitoring. This document does not supply a production readiness guarantee.
- Account fee tiers remain unverified; all economics are simulated. None of these units authorises trading or changes to the frozen experiments.


## Read-only health report
After approved capture initialization, run the independent diagnostic from the pinned research checkout using the approved interpreter:

```sh
/opt/swayz/continuous-learning/.venv/bin/python -B -m trading.scenarios.intelligence_health /var/lib/swayz-intelligence/research.sqlite
```

This prints JSON only; it does not start workers, change evidence or send Slack messages. Include the snapshot timestamp, supported admission counts, capture fraction, minimum lead time, pending and overdue outcomes, published model count and allocated database bytes in a separate research section of daily reports. A null fraction means no supported admissions observed; it is not a zero capture rate. A stale observation is not proof of a dead process. Check service liveness and host resources independently. The capture log count reconciliation is not a full integrity audit. Allocated bytes exclude sidecar files; measure those separately. Missing or incompatible research databases must be reported as unavailable, not as zero activity. No report grants authority to promote or trade.

## Continuity fault response
A latched source fault suspends capture, settlement and publication. Stop only the proposed research services and timers; preserve the research ledger, source backup, logs and revision. Investigate source restoration and anchor discrepancy before any new approval. No automatic reset is supported. Do not edit the fault table, rewind the cursor or backfill missed evidence. Any fresh research epoch requires separate approval and a distinct ledger; retain the faulted ledger for review. Training already in progress may finish computation but the publication interlock rejects it once the fault is recorded.
