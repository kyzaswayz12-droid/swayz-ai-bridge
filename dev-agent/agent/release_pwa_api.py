"""Separate owner-origin API factory. Never mount on the Slack or worker listener.

The operator supplies a protected Enrollment factory. No online provisioning,
credential replacement, installation, or signing endpoint is exposed.
"""
import json
import time
from fastapi import FastAPI,Request,HTTPException
from fastapi.responses import JSONResponse

def create_owner_api(*,origin,enrollment_factory,enabled=False):
    if not isinstance(origin,str) or not origin.startswith("https://") or not callable(enrollment_factory):
        raise ValueError("Pinned owner API policy required")
    app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)

    @app.middleware("http")
    async def headers(request,call_next):
        response=await call_next(request)
        response.headers["Cache-Control"]="no-store"
        response.headers["X-Content-Type-Options"]="nosniff"
        response.headers["Referrer-Policy"]="no-referrer"
        response.headers["X-Frame-Options"]="DENY"
        response.headers["Content-Security-Policy"]="default-src 'self'; script-src 'self'; style-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        return response

    async def body(request,fields):
        if enabled is not True:
            raise HTTPException(403,"Owner API disabled")
        if request.headers.get("origin")!=origin or request.headers.get("sec-fetch-site") not in (None,"same-origin"):
            raise HTTPException(403,"Unexpected origin")
        if request.headers.get("content-type","").split(";")[0].strip().lower()!="application/json":
            raise HTTPException(415,"JSON required")
        data=bytearray()
        async for chunk in request.stream():
            if len(data)+len(chunk)>32768:
                raise HTTPException(413,"Request too large")
            data.extend(chunk)
        try:
            payload=json.loads(data)
        except ValueError:
            raise HTTPException(400,"Invalid JSON") from None
        if not isinstance(payload,dict) or set(payload)!=fields:
            raise HTTPException(400,"Invalid request fields")
        return payload

    @app.get("/api/owner/capabilities")
    async def capabilities():
        return {"enrollment_enabled":enabled is True,"approval_enabled":False,
                "execution_authorised":False}

    @app.post("/api/owner/enrollment/options")
    async def options(request:Request):
        payload=await body(request,{"setup_secret"})
        try:
            enrollment=enrollment_factory()
            try:
                return enrollment.options(payload["setup_secret"],now=int(time.time()))
            finally:
                enrollment.close()
        except Exception:
            raise HTTPException(403,"Enrolment unavailable or rejected") from None

    @app.post("/api/owner/enrollment/finish")
    async def finish(request:Request):
        payload=await body(request,{"setup_secret","credential"})
        try:
            enrollment=enrollment_factory()
            try:
                return enrollment.finish(payload["setup_secret"],payload["credential"],now=int(time.time()))
            finally:
                enrollment.close()
        except Exception:
            raise HTTPException(403,"Enrolment unavailable or rejected") from None

    return app
