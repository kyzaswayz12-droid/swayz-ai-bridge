"""Explicit worker-control server entrypoint.

No listener starts on import. Deployment requires operator opt-in, private
binding, TLS and a protected service account without Docker group access.
"""
import os
from .worker_control_runtime import load_control_runtime_config
from .worker_control_service import WorkerControlService
from .worker_control_http import create_control_app
from .worker_control_tls import verify_control_tls_identity


def main():
    config = load_control_runtime_config(os.environ)
    verify_control_tls_identity(config.tls_cert, config.tls_key, expected_ip=config.bind_host)
    import uvicorn
    task_db = os.environ.get("SWAYZ_DEVELOPMENT_TASK_DB")
    job_db = os.environ.get("SWAYZ_DEVELOPMENT_JOB_DB")
    if bool(task_db) != bool(job_db):
        raise PermissionError("Both development ledgers must be configured together")
    held_db = os.environ.get("SWAYZ_HELD_TASK_DB")
    if held_db and not task_db:
        raise PermissionError("Held staging requires configured development ledgers")
    approval_db = os.environ.get("SWAYZ_SLACK_APPROVAL_DB")
    approval_owner = os.environ.get("SWAYZ_SLACK_APPROVAL_OWNER_ID")
    approval_channel = os.environ.get("SWAYZ_SLACK_APPROVAL_CHANNEL_ID")
    if any((approval_db, approval_owner, approval_channel)) and not all((approval_db, approval_owner, approval_channel)):
        raise PermissionError("Slack approval intake requires a database, owner and channel")
    correction_db = None
    if os.environ.get("SWAYZ_SLACK_CORRECTION_INTAKE_ENABLED") == "1":
        correction_db = os.environ.get("SWAYZ_CORRECTION_DB")
        if not correction_db:
            raise PermissionError("Correction intake requires pre-provisioned ledger")
    service = WorkerControlService(
        config.replay_db, config.stop_db, config.journal_db, config.auth_key,
        task_db=task_db, job_db=job_db, held_db=held_db,
        approval_db=approval_db, approval_owner=approval_owner, approval_channel=approval_channel,
        development_approvals_enabled=os.environ.get("SWAYZ_SLACK_DEVELOPMENT_INTAKE_ENABLED") == "1",
        correction_db=correction_db)
    from .release_decision_service import build_decision_handler
    app = create_control_app(service, arm_decision_handler=build_decision_handler(os.environ))
    try:
        uvicorn.run(app, host=config.bind_host, port=config.port,
                    ssl_certfile=config.tls_cert, ssl_keyfile=config.tls_key,
                    proxy_headers=False, access_log=False)
    finally:
        service.close()


if __name__ == "__main__":
    main()
