"""Opt-in worker control HTTP application factory.

TLS termination and private binding are deployment responsibilities.
Never deploy this app on a public listener or without verified TLS.
"""
from fastapi import FastAPI, Header, HTTPException, Request
from .worker_control_service import WorkerControlService


def create_control_app(service: WorkerControlService, *, arm_decision_handler=None):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.post("/control")
    async def control(request: Request, x_swayz_signature: str = Header(default="")):
        if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            raise HTTPException(415, "Unsupported media type")
        if request.headers.get("content-length", "").isdigit() and int(request.headers["content-length"]) > 1024:
            raise HTTPException(413, "Request too large")
        raw = await request.body()
        if len(raw) > 1024:
            raise HTTPException(413, "Request too large")
        try:
            return service.handle(raw, x_swayz_signature)
        except (PermissionError, ValueError):
            raise HTTPException(403, "Control request rejected")
        except Exception:
            raise HTTPException(503, "Control service unavailable")

    @app.post("/arm/decision")
    async def arm_decision(request: Request, x_swayz_arm_signature: str = Header(default="")):
        if arm_decision_handler is None:
            raise HTTPException(403, "ARM intake disabled")
        if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            raise HTTPException(415, "Unsupported media type")
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw)+len(chunk)>2048:
                raise HTTPException(413, "Request too large")
            raw.extend(chunk)
        try:
            return arm_decision_handler(bytes(raw),x_swayz_arm_signature)
        except (PermissionError,ValueError):
            raise HTTPException(403, "ARM decision rejected")
        except Exception:
            raise HTTPException(503, "ARM decision unavailable")

    return app
