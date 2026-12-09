# Economics archive release and trial gate

Scope: independent BTC-USD sampled-book archive only. No live trading,
settlement, model training, collector changes, source writes or frozen
experiment changes. Do not install or enable anything until separately
authorised after the existing capture trial.

## Release staging and preflight (not activation)

1. Identify the exact reviewed 40-character commit with passing Python,
   Docker, endurance and systemd CI. Do not substitute a branch name.
2. In a new root-owned, non-group/world-writable staging directory, extract
   the pinned Git tree. Do not modify the active capture release or its symlink.
3. From a trusted checkout of the same reviewed commit, run
   ops/economics-research/build_release_manifest.py with the trusted Git
   repository path, new staged directory and pinned revision. It checks
   staged file bytes against Git blob IDs and emits the manifest SHA256.
   Record that digest independently of the staged directory. Never use
   a manifest generated solely from unverified deployed files.
4. Check staging directory ownership, parent directory permissions and
   dependency environment. Use Python -B to avoid writing bytecode into the
   release. Validate the staged systemd units on the actual host.
5. Run intelligence_economics_preflight with the staged directory, pinned
   revision and independently recorded manifest digest. Require
   preflight_checks_passed. This is necessary but not sufficient: it does
   not establish host capacity or confer activation authority.
6. Run the isolated synthetic endurance benchmark under proposed CPU,
   memory and runtime limits using a transient unit only if authorised.
   Compare the original services' health before and after. Proposed limits
   are 50% of one core, 512 MiB and 25 seconds for each actual archive tick.
   The endurance benchmark itself needs a separately sized runtime limit.

## Independent approval and arming

Only after explicit approval: install the dedicated economics units and use
root-owned approval files approved-archive (commit SHA) and
approved-manifest-sha256 (independently verified manifest SHA256) in
/etc/swayz-economics. The first approved invocation on an empty economics
archive records the upstream highwater and start time in immutable trial
metadata and returns armed; subsequent invocations capture new records.
Never reuse an unrelated or unarmed archive, reset the cursor, or erase a
fault to obtain a passing result. Do not change the upstream capture timer.

## Proposed archive-only acceptance thresholds

- At least 24 elapsed hours after arming.
- At least 100 eligible post-arm BTC starter opportunities with entry due.
- At least 95% correctly registered before their entry deadlines, measured
  against the upstream captured-input population, including unscanned inputs.
- At least 100 distinct required marks still available in the source at
  assessment; at least 95% retained and matching. The mark denominator is
  conditional on verified registrations and surviving source marks; disclose
  missing/expired source marks and do not claim complete market coverage.
- Zero mismatched evidence, orphaned registrations, upstream or worker faults.
- Independently inspect journal, timer liveness, timeouts, memory peaks,
  CPU consumption, archive growth, free space and original service health.
  Require no unexpected failures, OOM, resource-limit breach or deterioration
  of original services. Host judgement is separate from data acceptance.
- Use a consistent assessment boundary and run the read-only
  intelligence_economics_acceptance CLI with --ended UTC epoch seconds;
  it derives start and initial cursor from the armed archive. Do not assess
  an active in-flight cycle as a completed trial; obtain a quiescent boundary
  through an authorised stop of the economics timer only if required.

A passing archive assessment does not prove source completeness, actual
fills, profitability, operational model training or readiness for live trading.

## Fault or stop

Disable only the economics archive timer and stop only its service, if
authorised. Preserve the archive, trial record, journal, FAULT and IN_FLIGHT
markers; revoke independent economics approvals. Review before a new,
separately authorised epoch. No automatic fault resets. Emergency stop
prevents subsequent invocation; stop the service to interrupt an active tick.
