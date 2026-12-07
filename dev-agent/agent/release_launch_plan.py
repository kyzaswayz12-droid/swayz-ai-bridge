"""Fixed application launch plans, deliberately not executable by ARM yet."""
from pathlib import Path
from .release_launcher_policy import preflight

ENTRYPOINTS={"development-agent":"agent/worker_control_server.py",
             "slack-bridge":"app/main.py"}

def launch_plan(folder,*,host,target,commit,inventory):
    if target not in ENTRYPOINTS:
        raise PermissionError("Unapproved application")
    evidence=preflight(folder,host=host,target=target,commit=commit,
                       inventory=inventory,entrypoint=ENTRYPOINTS[target])
    # Isolated interpreter ignores caller PYTHONPATH; trusted bootstrap must
    # explicitly mount/import only the verified generation and pinned dependencies.
    module="agent.worker_control_server" if target=="development-agent" else "app.main"
    return {**evidence,"module":module,"working_directory":str(Path(folder)),
            "requires_tls":target=="development-agent",
            "requires_reviewed_runtime_environment":True,
            "execution_authorised":False}

def execute_plan(plan):
    raise PermissionError("Live launcher disabled pending host acceptance")
