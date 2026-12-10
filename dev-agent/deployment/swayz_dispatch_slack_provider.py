"""Run a reviewed offline test from one scoped Slack approval."""
import argparse
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent.development_provider_context import (
    DevelopmentContextTooLarge, context_digest, encode_development_context, validate_development_paths,
)
from agent.protected_admission_writer import require_engaged_stop
from agent.slack_provider_dispatch import ProviderCommandFailure, ProviderDispatch, dispatch_once, find_approval
from agent.slack_provider_status import FAILURES, publish_failure
from agent.one_shot_activation import run_one_supervised_handoff
from agent.slack_offline_permit import assert_slack_armed, issue_offline_permit
from agent.snapshot_reverification import verify_snapshot_before_execution
from deployment.swayz_one_shot_window import CONFIG, INBOX, JOBS, JOURNAL, KEY, QUEUE, STOP, admit_held_task, protected_json
from deployment.swayz_prepare_reviewed_provider_job import HELD_DB, METADATA_ROOT, SNAPSHOT_ROOT, prepare


POLICY = Path("/etc/swayz-collaboration/slack-provider-dispatch.json")
CORRECTION_PREFLIGHT = Path("/etc/swayz-collaboration/correction-preflight.json")
CORRECTION_INBOX = Path("/var/lib/swayzcontrol/state/correction-receipts.db")
CLAIMS = Path("/opt/swayz/activation-stage/slack-provider-claims")
PROVIDER_ROOT = Path("/opt/swayz/provider-only")
PROOF = "swayz-provider-stop-proof.service"
PYTHON = "/usr/bin/python3"
SYSTEMCTL = "/usr/bin/systemctl"
RUNUSER = "/usr/sbin/runuser"
# Process-local restriction, never written into the recurring policy.
_exact_file = None


def read_policy():
    if not os.path.lexists(POLICY):
        return None
    policy = protected_json(trusted_root_file(POLICY))
    fields = {"enabled", "approval_db", "control_auth_key", "owner", "channel", "base_sha",
              "grant_script_sha256", "worker_script_sha256", "image_digest", "stop_generation", "armed_at"}
    if (not isinstance(policy, dict) or set(policy) - {"development"} != fields
            or type(policy["enabled"]) is not bool):
        raise PermissionError("Invalid dispatcher policy")
    if _exact_file is not None:
        if policy["enabled"] or "development" not in policy:
            raise PermissionError("Exact mode requires disabled recurring dispatch")
        policy = {**policy, "enabled": True, "development": dict(policy["development"])}
        if _exact_file not in policy["development"]["editable_files"]:
            raise PermissionError("Exact file is outside approved scope")
        policy["development"]["editable_files"] = [_exact_file]
    elif not policy["enabled"]:
        return None
    if (any(not isinstance(policy[k], str) for k in fields - {"enabled", "stop_generation", "armed_at"})
            or any(type(policy[k]) is not int or policy[k] < 0 for k in ("stop_generation", "armed_at"))
            or not re.fullmatch(r"[a-f0-9]{40}", policy["base_sha"])
            or not re.fullmatch(r"sha256:[a-f0-9]{64}", policy["image_digest"])):
        raise PermissionError("Invalid dispatcher policy identity")
    if "development" in policy:
        validate_development_policy(policy["development"])
    return policy


def validate_development_policy(profile):
    fields = {"repository", "base_sha", "baseline_files", "source_files", "editable_files"}
    if (not isinstance(profile, dict) or set(profile) != fields
            or not isinstance(profile["repository"], str) or not Path(profile["repository"]).is_absolute()
            or not isinstance(profile["base_sha"], str) or not re.fullmatch(r"[a-f0-9]{40}", profile["base_sha"])):
        raise PermissionError("Invalid development repository policy")
    for key, limit in (("baseline_files", 400), ("source_files", 12), ("editable_files", 12)):
        paths = profile[key]
        if not isinstance(paths, list) or not 1 <= len(paths) <= limit:
            raise PermissionError("Invalid development file scope")
        validate_development_paths(paths)
        if len(set(paths)) != len(paths):
            raise PermissionError("Duplicate development policy path")
    if not set(profile["source_files"]).issubset(profile["baseline_files"]):
        raise PermissionError("Provider source must come from the pinned baseline")


def select_development_context(approval, profile, stop_generation, baseline):
    task = approval.task.lower()
    words = set(re.findall(r"[a-z0-9]{3,}", task))
    sources = {path: baseline[path].decode("utf-8") for path in profile["source_files"]}

    def relevance(path):
        filename = Path(path).name.lower()
        path_words = set(re.findall(r"[a-z0-9]{3,}", path.lower()))
        identifiers = set(re.findall(r"[a-z0-9]{3,}", sources[path].lower()))
        return filename in task, len(words & path_words), len(words & identifiers)

    context = {
        "description": approval.task, "receipt_sha256": approval.receipt_sha256,
        "stop_generation": stop_generation, "source_files": {},
        "editable_files": profile["editable_files"],
    }
    for path in sorted(sources, key=relevance, reverse=True):
        context["source_files"][path] = sources[path]
        try:
            encode_development_context(context)
        except DevelopmentContextTooLarge:
            del context["source_files"][path]
            if relevance(path)[0]:
                raise
    context["editable_files"] = [
        path for path in context["editable_files"]
        if path not in baseline or path in context["source_files"]
    ]
    encode_development_context(context)
    return context


def load_development_baseline(profile):
    repo = Path(profile["repository"])
    if repo.resolve() != repo or not repo.is_dir():
        raise PermissionError("Protected repository checkout is required")
    for path in (repo, *repo.parents):
        info = path.stat()
        if info.st_uid != 0 or info.st_mode & 0o022:
            raise PermissionError("Development repository must be controlled by root")
    trusted_root_file(repo / ".git" / "config")
    git = ["/usr/bin/git", "--no-pager", "-C", str(repo)]
    env = {"PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
           "GIT_NO_REPLACE_OBJECTS": "1", "GIT_LITERAL_PATHSPECS": "1"}
    baseline = {}
    total = 0
    for path in profile["baseline_files"]:
        entry = subprocess.check_output([*git, "ls-tree", profile["base_sha"], "--", path],
                                        env=env, timeout=10)
        header, separator, name = entry.rstrip(b"\n").partition(b"\t")
        if not separator or name != path.encode("ascii") or not re.fullmatch(rb"100(?:644|755) blob [a-f0-9]{40}", header):
            raise PermissionError("Baseline entry is not a regular pinned Git file")
        blob = header.split()[-1].decode("ascii")
        size = int(subprocess.check_output([*git, "cat-file", "-s", blob], env=env, timeout=10))
        total += size
        if total > 4 * 1024 * 1024:
            raise PermissionError("Pinned Python baseline exceeds snapshot size limit")
        baseline[path] = subprocess.check_output([*git, "cat-file", "blob", blob], env=env, timeout=10)
    new_paths = sorted(set(profile["editable_files"]) - baseline.keys())
    if new_paths and subprocess.check_output([*git, "ls-tree", profile["base_sha"], "--", *new_paths],
                                              env=env, timeout=10):
        raise PermissionError("Existing editable files must be included in the pinned baseline")
    return baseline


def development_inputs(approval, policy):
    profile = policy["development"]
    baseline=load_development_baseline(profile)
    context = select_development_context(approval, profile, policy["stop_generation"], baseline)
    return attach_review_checks(policy, context), baseline


def trusted_root_file(path):
    path = Path(path)
    if not path.is_absolute() or path.resolve() != path or not path.is_file():
        raise PermissionError("Invalid trusted path")
    for part in (path, *path.parents):
        info = part.stat()
        if info.st_uid != 0 or stat.S_IMODE(info.st_mode) & 0o022:
            raise PermissionError("Trusted path writable by an unprivileged account")
    return path


def command_failure(stage, stderr):
    last_line = (stderr or "").rstrip("\n").rsplit("\n", 1)[-1]
    http_error = re.fullmatch(r"RuntimeError: Provider HTTP status ([1-5][0-9]{2})(?: \((openai|anthropic)\))?", last_line)
    if http_error:
        provider = {"openai": "openai", "anthropic": "claude"}.get(http_error[2], stage)
        return ProviderCommandFailure(provider, "http_" + http_error[1])
    transport_error = re.fullmatch(r"RuntimeError: Provider (timeout|network error) \((openai|anthropic)\)", last_line)
    if transport_error:
        provider = {"openai": "openai", "anthropic": "claude"}[transport_error[2]]
        code = {"timeout": "timeout", "network error": "network_error"}[transport_error[1]]
        return ProviderCommandFailure(provider, code)
    if last_line in ("PermissionError: Incomplete privileged proof", "PermissionError: Invalid signed stop proof"):
        return ProviderCommandFailure(stage, "stop_proof_rejected")
    if last_line in ("PermissionError: Invalid OpenAI proposal", "ValueError: Invalid OpenAI response"):
        return ProviderCommandFailure("openai", "invalid_data")
    if last_line == "ValueError: Incomplete Claude response; no review approval":
        return ProviderCommandFailure("claude", "incomplete_response")
    exception_name = last_line.partition(":")[0]
    code = {"PermissionError": "permission_denied", "ValueError": "invalid_data",
            "json.decoder.JSONDecodeError": "invalid_json", "TimeoutError": "timeout",
            "urllib.error.URLError": "network_error"}.get(exception_name, "process_failed")
    return ProviderCommandFailure(stage, code)


def provider_command(args, confirmation, *, timeout, context=None):
    # The verified Slack receipt supplies the approval for these fixed legacy
    # entrypoints. No text from the Slack command becomes a shell command.
    payload = confirmation + "\n"
    if context is not None:
        payload += encode_development_context(context) + "\n"
    stage = "provider_worker" if "--execute-paid" in args else "grant"
    try:
        result = subprocess.run(
            args, input=payload, text=True, capture_output=True, check=True,
            cwd=PROVIDER_ROOT, timeout=timeout,
            env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "PYTHONPATH": str(PROVIDER_ROOT)},
        )
    except subprocess.CalledProcessError as error:
        failure = command_failure(stage, error.stderr)
        print(f"SLACK_PROVIDER_SUBPROCESS_FAILED stage={failure.stage} code={failure.code}", file=sys.stderr)
        raise failure from None
    except subprocess.TimeoutExpired:
        raise ProviderCommandFailure(stage, "timeout") from None
    except OSError:
        raise ProviderCommandFailure(stage, "process_failed") from None
    try:
        output = result.stdout
        document = json.loads(output[output.index("{"):])
        if not isinstance(document, dict):
            raise ValueError("Invalid subprocess result")
        return document
    except ValueError:
        raise ProviderCommandFailure(stage, "invalid_data") from None


def run_provider(approval, policy, *, context=None):
    if context is not None and "correction" in context:
        raise PermissionError("Correction requires dedicated admission; ordinary grant route forbidden")
    if read_policy() != policy or time.time() > approval.expires_at:
        raise PermissionError("Dispatcher disabled or Slack approval expired")
    job = approval.provider_job
    base_sha = policy["development"]["base_sha"] if context is not None else policy["base_sha"]
    grant = trusted_root_file(PROVIDER_ROOT / "deployment/swayz_provider_grant_operator.py")
    worker = trusted_root_file(PROVIDER_ROOT / "deployment/swayz_provider_worker_one_shot.py")
    for path, key in ((grant, "grant_script_sha256"), (worker, "worker_script_sha256")):
        if hashlib.sha256(path.read_bytes()).hexdigest() != policy[key]:
            raise PermissionError("Provider entrypoint does not match the pinned release")
    require_engaged_stop()
    assert_slack_armed(STOP, policy["stop_generation"])
    active = subprocess.run([SYSTEMCTL, "is-active", "--quiet", PROOF], timeout=10, check=False)
    if active.returncode != 3:
        raise PermissionError("Provider proof service must be inactive before dispatch")
    try:
        subprocess.run([SYSTEMCTL, "start", PROOF], timeout=20, check=True)
        if read_policy() != policy or time.time() > approval.expires_at:
            raise PermissionError("Dispatcher disabled or Slack approval expired")
        assert_slack_armed(STOP, policy["stop_generation"])
        identity = ["--job", job, "--base-sha", base_sha]
        if context is not None:
            identity.append("--development")
        issued = provider_command([PYTHON, "-B", str(grant), *identity, "--issue-and-publish"],
                                  "AUTHORISE PROVIDER GRANT " + job, timeout=20, context=context)
        if (issued.get("state"), issued.get("job_id"), issued.get("provider_calls")) != ("grant_published", job, 0):
            raise ProviderCommandFailure("grant", "invalid_data")
        if read_policy() != policy or time.time() > approval.expires_at:
            raise PermissionError("Dispatcher disabled or Slack approval expired before provider calls")
        assert_slack_armed(STOP, policy["stop_generation"])
        return provider_command([RUNUSER, "-u", "swayzdev", "--", PYTHON, "-B",
                                 str(worker), *identity, "--execute-paid"],
                                "AUTHORISE PAID GPT CLAUDE " + job, timeout=150, context=context)
    finally:
        subprocess.run([SYSTEMCTL, "stop", PROOF], timeout=20, check=True)


def run_correction_handoff(approval, policy, *, context, baseline, issue_grant,
                           run_signed_worker, prepare_reviewed, execute_reviewed):
    """Shared correction orchestration; never called by the preflight route.

    Production adapters must be privileged, pinned and independently approved.
    The ordinary dispatcher cannot reach this function through Slack input.
    """
    if ("correction" not in context or approval.task!=context["description"]
            or context["receipt_sha256"]!=approval.receipt_sha256
            or context["stop_generation"]!=policy["stop_generation"]
            or not re.fullmatch(r"swayzprovider[0-9]{8}c[a-f0-9]{24}",approval.provider_job)
            or approval.provider_job[-24:]!=approval.slack_job[-24:]
            or not isinstance(baseline,dict)
            or set(baseline)!=set(policy["development"]["baseline_files"])
            or not set(context["editable_files"])<=set(policy["development"]["editable_files"])
            or any(baseline.get(path)!=code.encode("utf-8") for path,code in context["source_files"].items())):
        raise PermissionError("Correction handoff scope mismatch")
    encode_development_context(context)
    def guard():
        if read_policy()!=policy or time.time()>approval.expires_at:
            raise PermissionError("Correction approval expired or policy changed")
        require_engaged_stop()
        assert_slack_armed(STOP,policy["stop_generation"])
    def provider(selected):
        guard()
        issued=issue_grant(selected,context)
        if (issued.get("state"),issued.get("job_id"),issued.get("provider_calls"))!=("grant_published",selected.provider_job,0):
            raise PermissionError("Correction grant not confirmed")
        guard()
        return run_signed_worker(selected,context)
    def snapshot(selected,fingerprint):
        guard()
        return prepare_reviewed(selected,fingerprint,context,baseline)
    def execute(selected,prepared):
        guard()
        return execute_reviewed(selected,prepared,context)
    guard()
    return dispatch_once(approval,claims=CLAIMS,run_provider=provider,
        prepare_reviewed=snapshot,execute_reviewed=execute)


def prepare_snapshot(approval, digest, policy, *, context=None, baseline=None):
    # The held queue belongs to swayzcontrol. Use its existing staging API
    # under that account so SQLite sidecar files keep their normal ownership.
    source = (
        "import sys; from datetime import datetime, timezone; "
        "from agent.held_task_staging import stage_held_task; "
        "stage_held_task(held_db=sys.argv[1], executable_db=sys.argv[2], job_id=sys.argv[3], "
        "task=sys.argv[4], now=datetime.now(timezone.utc))"
    )
    task = f"Run reviewed provider test {approval.provider_job} {digest}"
    subprocess.run(
        [RUNUSER, "-u", "swayzcontrol", "--", PYTHON, "-B", "-c", source,
         str(HELD_DB), QUEUE, approval.slack_job, task],
        cwd=Path(__file__).resolve().parents[1], timeout=20, check=True,
        env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin"}, capture_output=True,
    )
    return prepare(argparse.Namespace(
        job=approval.slack_job, provider_job=approval.provider_job,
        base_sha=policy["development"]["base_sha"] if context is not None else policy["base_sha"],
        reviewed_digest=digest, image_digest=policy["image_digest"],
    ), development_context=context, baseline_files=baseline)


def diagnostic_scope_digest(policy, context):
    profile = policy["development"]
    scope = {
        "repository": profile["repository"],
        "base_sha": profile["base_sha"],
        "baseline_files": sorted(profile["baseline_files"]),
        "source_files": sorted(context["source_files"]),
        "editable_files": sorted(context["editable_files"]),
        "image_digest": policy["image_digest"],
    }
    return hashlib.sha256(json.dumps(scope, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def attach_review_checks(policy, context):
    """Read only protected, exactly scoped observation codes; never raw logs."""
    import sqlite3
    from contextlib import closing
    from agent.development_lesson_memory import LESSONS
    memory = CLAIMS / "development-observations.sqlite3"
    if not os.path.lexists(memory):
        return context
    try:
        trusted_root_file(memory)
        if memory.stat().st_mode & 0o077:
            raise PermissionError("Private diagnostic memory required")
        with closing(sqlite3.connect(memory.as_uri()+"?mode=ro", uri=True, timeout=5)) as db:
            db.execute("PRAGMA query_only=ON")
            rows = db.execute("SELECT DISTINCT category FROM development_observations WHERE base_sha=? AND scope_sha256=? ORDER BY category",
                              (policy["development"]["base_sha"], diagnostic_scope_digest(policy, context))).fetchall()
        checks = [LESSONS[row[0]] for row in rows if row[0] in LESSONS]
        if checks:
            enriched = {**context, "review_checks":checks}
            encode_development_context(enriched)
            return enriched
    except (OSError, ValueError, sqlite3.Error):
        print("DEVELOPMENT_REVIEW_CHECKS_UNAVAILABLE", file=sys.stderr)
    return context


def record_development_diagnostic(approval, policy, context):
    """Called only after verified snapshot admission and attempted execution.

    Scope comes from the authenticated dispatch, not model output. Journal
    diagnostics remain unverified hints and cannot grant another attempt.
    The private claims directory is protected by the root dispatcher lock.
    """
    if context is None or approval.task is None:
        return
    from agent.development_diagnostic_cycle import observe_job
    profile = policy["development"]
    digest = diagnostic_scope_digest(policy, context)
    memory = CLAIMS / "development-observations.sqlite3"
    if os.path.lexists(memory):
        trusted_root_file(memory)
        if memory.stat().st_mode & 0o077:
            raise PermissionError("Private diagnostic memory required")
    old_mask = os.umask(0o077)
    try:
        return observe_job(JOURNAL, memory, job_id=approval.slack_job,
                           base_sha=profile["base_sha"], scope_sha256=digest)
    finally:
        os.umask(old_mask)


def execute_snapshot(approval, prepared, policy, *, context=None):
    if read_policy() != policy:
        raise PermissionError("Dispatcher policy changed")
    job = approval.slack_job
    metadata_path = METADATA_ROOT / (job + ".metadata.json")
    if prepared["metadata"] != str(metadata_path):
        raise PermissionError("Unexpected protected metadata path")
    metadata = protected_json(metadata_path)
    manifest = prepared["manifest_sha256"]
    snapshot = SNAPSHOT_ROOT / job
    expected = prepared["expected_hashes"]
    base_sha = policy["base_sha"]
    if context is None:
        valid_scope = set(expected) == {"tests/test_job_label.py"}
    else:
        profile = policy["development"]
        base_sha = profile["base_sha"]
        baseline = set(profile["baseline_files"])
        valid_scope = (baseline <= set(expected) <= baseline | set(context["editable_files"])
                       and prepared.get("development_context_sha256") == context_digest(encode_development_context(context)))
    if not valid_scope or metadata != {
        "job_id": job, "commit_sha": base_sha, "manifest_sha256": manifest,
        "snapshot": str(snapshot), "snapshot_root": str(SNAPSHOT_ROOT),
        "expected_hashes": expected, "image_digest": policy["image_digest"],
    }:
        raise PermissionError("Offline metadata differs from the reviewed test")
    config = protected_json(CONFIG)
    approved_images = frozenset(config["approved_image_digests"])
    if config["job_db"] != JOBS or config["signing_key_file"] != KEY or policy["image_digest"] not in approved_images:
        raise PermissionError("Executor policy changed")
    verify_snapshot_before_execution(str(snapshot), expected)
    with issue_offline_permit(STOP, job_id=job, manifest=manifest, generation=policy["stop_generation"]):
        admit_held_task(job, scoped_manifest=manifest)
        try:
            return run_one_supervised_handoff(
                job_id=job, commit_sha=base_sha, manifest_sha256=manifest,
                snapshot=str(snapshot), snapshot_root=str(SNAPSHOT_ROOT), expected_hashes=expected,
                image_digest=policy["image_digest"], approved_images=approved_images,
                queue_db=QUEUE, job_db=JOBS, journal_db=JOURNAL, stop_db=STOP,
                signing_key_file=KEY, request_directory=INBOX, scoped=True,
            )
        finally:
            # Diagnostics cannot change the original execution outcome or
            # trigger another provider call. Never log raw exception text.
            try:
                record_development_diagnostic(approval, policy, context)
            except Exception:
                print("DEVELOPMENT_DIAGNOSTIC_UNAVAILABLE", file=sys.stderr)


def publish_tested_correction(approval, *, request, original_context, corrective_context, baseline):
    """Read protected execution artifacts, verify and publish a correction result."""
    from deployment.swayz_prepare_correction import read_document,private_file,ROOT,PLANS
    from agent.verified_correction_retention import verify_tested_outcome,digest
    from agent.authenticated_failure_record import collect_failure
    from agent.correction_outcomes import CorrectionOutcome,record_outcome
    from agent.correction_policy import CorrectionLedger
    from agent.slack_provider_status import publish_correction_outcome
    import sqlite3
    from contextlib import closing
    child=approval.slack_job
    if os.geteuid()!=0 or not re.fullmatch(r"slack-[a-f0-9]{24}",child):
        raise PermissionError("Root correction verification required")
    proposal=read_document(METADATA_ROOT/(child+".proposal.json"))
    manifest=read_document(METADATA_ROOT/(child+".manifest.json"))
    stored_context=read_document(METADATA_ROOT/(child+".context.json"))
    if stored_context!=corrective_context or manifest["provider_job"]!=approval.provider_job:
        raise PermissionError("Stored correction identity mismatch")
    execution=read_document(ROOT/"requests"/(child+".json"))
    terminal=read_document(ROOT/(child+".terminal.json"),8192)
    key=private_file(Path(KEY),4096)
    tested=verify_tested_outcome(request=request,original_context=original_context,
        corrective_context=corrective_context,proposal=proposal,baseline=baseline,
        manifest=manifest,executor_request=execution,terminal_envelope=terminal,
        executor_key=key,receipt_sha256=approval.receipt_sha256)
    identity={"job_id":child,"manifest_sha256":digest(manifest),
              "commit_sha":request["base_sha"],"image_digest":execution["image_digest"],
              "request_sha256":digest(execution)}
    with closing(sqlite3.connect(Path(JOURNAL).as_uri()+"?mode=ro",uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        record=db.execute("SELECT state,exit_code,result_excerpt FROM worker_jobs WHERE job_id=?",(child,)).fetchone()
    evidence=collect_failure(terminal,key,identity=identity,journal_record=record)
    if evidence["diagnostic_output_authenticated"] is not True:
        raise PermissionError("Signed diagnostic output required")
    private_file(PLANS,16*1024*1024)
    ledger=CorrectionLedger(PLANS)
    try:
        record_outcome(ledger,CorrectionOutcome(child,request["request_sha256"],
            approval.receipt_sha256,tested["proposal_sha256"],tested["terminal_sha256"],
            evidence["state"],evidence["exit_code"],evidence["cleanup_verified"]))
    finally:
        ledger.close()
    publish_correction_outcome(child,state=evidence["state"],
                               cleanup_verified=evidence["cleanup_verified"],tested=tested)
    return {"state":evidence["state"],"cleanup_verified":evidence["cleanup_verified"]}


def execute_activated_correction(policy):
    """Called only under the ordinary root dispatcher lock."""
    from deployment.swayz_prepare_correction import (
        ACTIVATION,read_document,require_activation,_prepare_approved,admit_approved)
    from agent.correction_policy import JOB
    from agent.slack_provider_status import publish_correction_outcome,read_correction_outcome
    if not os.path.lexists(ACTIVATION):
        return None
    gate=read_document(ACTIVATION,4096)
    child=gate.get("child_job")
    if not isinstance(child,str) or not JOB.fullmatch(child):
        raise PermissionError("Invalid correction activation")
    now=datetime.now(timezone.utc)
    require_activation(child,gate["request_sha256"],policy,now)
    if os.path.lexists(CLAIMS/(child+".claim.json")):
        raise PermissionError("Correction already claimed; reconcile without retry")
    prepared=_prepare_approved(child,policy=policy,inbox=CORRECTION_INBOX,now=now)
    if prepared["request_sha256"]!=gate["request_sha256"]:
        raise PermissionError("Activated correction request differs")
    context=prepared["context"]
    baseline=load_development_baseline(policy["development"])
    approval=ProviderDispatch(child,prepared["provider_job"],prepared["receipt_sha256"],
                              min(prepared["expires_at"],gate["expires_at"]),context["description"])
    worker=trusted_root_file(PROVIDER_ROOT/"deployment/swayz_provider_worker_one_shot.py")
    if hashlib.sha256(worker.read_bytes()).hexdigest()!=policy["worker_script_sha256"]:
        raise PermissionError("Provider worker release changed")
    def guard():
        require_activation(child,prepared["request_sha256"],policy,datetime.now(timezone.utc))
    def issue(selected,exact_context):
        guard()
        return admit_approved(child,policy=policy,inbox=CORRECTION_INBOX,
                              now=datetime.now(timezone.utc),expected=prepared)
    def provider(selected,exact_context):
        guard()
        active=subprocess.run([SYSTEMCTL,"is-active","--quiet",PROOF],timeout=10,check=False)
        if active.returncode!=3:
            raise PermissionError("Provider proof service must be inactive")
        try:
            subprocess.run([SYSTEMCTL,"start",PROOF],timeout=20,check=True)
            guard()
            return provider_command([RUNUSER,"-u","swayzdev","--",PYTHON,"-B",str(worker),
                "--job",selected.provider_job,"--base-sha",policy["development"]["base_sha"],
                "--development","--execute-paid"],"AUTHORISE PAID GPT CLAUDE "+selected.provider_job,
                timeout=150,context=exact_context)
        finally:
            subprocess.run([SYSTEMCTL,"stop",PROOF],timeout=20,check=True)
    def snapshot(selected,fingerprint,exact_context,pinned_baseline):
        guard()
        return prepare_snapshot(selected,fingerprint,policy,context=exact_context,baseline=pinned_baseline)
    def execute(selected,reviewed,exact_context):
        guard()
        result=execute_snapshot(selected,reviewed,policy,context=exact_context)
        if result.get("state") not in ("passed","failed") or result.get("cleanup_verified") is not True:
            raise PermissionError("Completed authenticated retest required")
        verified=publish_tested_correction(selected,request=prepared["request"],
            original_context=prepared["original_context"],corrective_context=exact_context,baseline=baseline)
        if verified!=result:
            raise PermissionError("Retest result differs from protected evidence")
        return verified
    try:
        return run_correction_handoff(approval,policy,context=context,baseline=baseline,
            issue_grant=issue,run_signed_worker=provider,prepare_reviewed=snapshot,execute_reviewed=execute)
    finally:
        result_path=CLAIMS/(child+".result.json")
        if result_path.is_file() and read_correction_outcome(child) is None:
            result=protected_json(result_path)
            if result["state"] in FAILURES:
                publish_correction_outcome(child,state=result["state"])


def inspect_pending_correction(policy):
    """Optional root-owned preflight route, no provider or executor calls.

    The separate configuration pins one child. It does not arm paid work.
    Existing ordinary dispatch is unchanged when the file is absent.
    """
    if not os.path.lexists(CORRECTION_PREFLIGHT):
        return None
    from deployment.swayz_prepare_correction import inspect_approved,read_document
    from agent.correction_policy import JOB
    configuration=read_document(CORRECTION_PREFLIGHT,4096)
    if (set(configuration)!={"child_job","mode"}
            or configuration["mode"]!="preflight_only"
            or not isinstance(configuration["child_job"],str)
            or not JOB.fullmatch(configuration["child_job"])):
        raise PermissionError("Invalid correction preflight policy")
    if "development" not in policy or read_policy()!=policy:
        raise PermissionError("Correction development policy unavailable")
    child=configuration["child_job"]
    result=inspect_approved(child,policy=policy,inbox=CORRECTION_INBOX,now=datetime.now(timezone.utc))
    if (result.get("child_job")!=child or result.get("state")!="verified_approval_preflight_only"
            or result.get("execution_authorised") is not False or result.get("provider_calls")!=0):
        raise PermissionError("Correction preflight not confirmed")
    return result


def main(*, expected_job=None, expected_task=None):
    exact = expected_job is not None or expected_task is not None
    if exact != (_exact_file is not None):
        raise PermissionError("Exact admission context required")
    if os.geteuid() != 0:
        raise PermissionError("Root-controlled dispatcher required")
    policy = read_policy()
    if policy is None:
        return
    if CLAIMS.resolve() != CLAIMS or not CLAIMS.is_dir() or CLAIMS.stat().st_uid != 0 or CLAIMS.stat().st_mode & 0o077:
        raise PermissionError("Private root-owned claim directory required")
    if policy["image_digest"] not in protected_json(CONFIG)["approved_image_digests"]:
        raise PermissionError("Executor image is not approved")
    key = trusted_root_file(policy["control_auth_key"]).read_bytes()
    if len(key) < 32:
        raise PermissionError("Invalid control key")
    fd = os.open(CLAIMS / ".dispatch.lock", os.O_CREAT | os.O_NOFOLLOW | os.O_RDWR, 0o600)
    with os.fdopen(fd, "rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if exact:
            if os.path.lexists(CORRECTION_PREFLIGHT) or os.path.lexists(Path("/etc/swayz-collaboration/correction-activation.json")):
                raise PermissionError("Separate correction configuration present")
            assert_slack_armed(STOP, policy["stop_generation"])
            approval = find_approval(policy["approval_db"], key=key, owner=policy["owner"],
                                     channel=policy["channel"], claims=CLAIMS, now=int(time.time()),
                                     armed_at=policy["armed_at"], development=True,
                                     expected_job=expected_job, expected_task=expected_task)
            if approval is None or approval.slack_job != expected_job or approval.task != expected_task:
                raise PermissionError("Exact fresh unspent approval unavailable")
        else:
            approval = None
        correction = None if exact else execute_activated_correction(policy)
        if correction is not None:
            print(json.dumps(correction,sort_keys=True))
            return
        correction = None if exact else inspect_pending_correction(policy)
        if correction is not None:
            print(json.dumps(correction,sort_keys=True))
            return
        if not exact:
            approval = find_approval(policy["approval_db"], key=key, owner=policy["owner"],
                                     channel=policy["channel"], claims=CLAIMS, now=int(time.time()),
                                     armed_at=policy["armed_at"])
        if not exact and approval is None and "development" in policy:
            approval = find_approval(policy["approval_db"], key=key, owner=policy["owner"],
                                     channel=policy["channel"], claims=CLAIMS, now=int(time.time()),
                                     armed_at=policy["armed_at"], development=True)
        if approval is not None:
            context = baseline = None

            def provider(selected):
                nonlocal context, baseline
                if selected.task is not None:
                    context, baseline = development_inputs(selected, policy)
                if exact and (context is None or context["editable_files"] != [_exact_file]):
                    raise PermissionError("Exact editable file unavailable")
                return run_provider(selected, policy, context=context)

            result_path = CLAIMS / (approval.slack_job + ".result.json")
            try:
                outcome = dispatch_once(
                    approval, claims=CLAIMS, run_provider=provider,
                    prepare_reviewed=lambda a, digest: prepare_snapshot(a, digest, policy, context=context, baseline=baseline),
                    execute_reviewed=lambda a, prepared: execute_snapshot(a, prepared, policy, context=context),
                )
            finally:
                if result_path.is_file():
                    result = protected_json(result_path)
                    if result["state"] in FAILURES:
                        publish_failure(approval.slack_job, result["state"], result.get("failure_detail"))
            print(json.dumps(outcome, sort_keys=True))


def run_exact(job, task, editable_file):
    """Explicit root one-shot; normal policy stays disabled, no fallback."""
    global _exact_file
    if _exact_file is not None or os.geteuid() != 0:
        raise PermissionError("Independent root operator required")
    from agent.slack_provider_dispatch import SLACK_JOB
    if (not isinstance(job, str) or not SLACK_JOB.fullmatch(job)
            or not isinstance(task, str) or not 1 <= len(task) <= 400 or task.strip() != task
            or not isinstance(editable_file, str)):
        raise PermissionError("Exact job, task and file required")
    validate_development_paths([editable_file])
    # Recurring timer and service must be inactive. Never start them here.
    for unit in ("swayz-slack-provider-dispatch.timer", "swayz-slack-provider-dispatch.service"):
        state = subprocess.check_output([SYSTEMCTL, "show", "--no-pager", unit,
                                         "-p", "ActiveState", "--value"], timeout=10).decode().strip()
        if state != "inactive":
            raise PermissionError("Recurring dispatcher must remain inactive")
    _exact_file = editable_file
    try:
        main(expected_job=job, expected_task=task)
    finally:
        _exact_file = None


if __name__ == "__main__":
    try:
        parser = argparse.ArgumentParser()
        parser.add_argument("--exact-job")
        parser.add_argument("--task")
        parser.add_argument("--editable-file")
        args = parser.parse_args()
        if any(x is not None for x in (args.exact_job, args.task, args.editable_file)):
            run_exact(args.exact_job, args.task, args.editable_file)
        else:
            main()
    except Exception as error:
        # Legacy subprocess output can include provider details. Log only the error class.
        print("SLACK_PROVIDER_DISPATCH_FAILED", type(error).__name__, file=sys.stderr)
        raise SystemExit(1) from None
