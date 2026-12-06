"""Loopback PAT activation pilot with synthetic data and temporary session credentials."""

from collections.abc import Awaitable, Callable
import json
from pathlib import Path
import re
import secrets
import time

try:
    import httpx
except ImportError:  # pragma: no cover - optional for stdlib-only unit tests
    httpx = None  # type: ignore[assignment]
from fastapi import Depends, FastAPI, Header, HTTPException, Response
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware


REPO = Path(__file__).resolve().parents[2]
WIKI = "https://www.wiki.ed.ac.uk"
PILOT_MODEL = "synthetic-fixture"
SESSION_SECONDS = 15 * 60
MAX_SESSIONS = 64
BEARER = re.compile(r"Bearer ([\x21-\x7e]{1,2048})")


async def verify_wiki_pat(token: str) -> bool:
    async with httpx.AsyncClient(timeout=10, follow_redirects=False, trust_env=False) as client:
        result = await client.get(f"{WIKI}/rest/api/user/current",
                                  headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
    if result.status_code in (401, 403) or result.is_redirect:
        return False
    result.raise_for_status()
    user = result.json()
    return (isinstance(user, dict) and user.get("type") in {"known", "user"}
            and bool(user.get("userKey") or user.get("username") or user.get("accountId")))


class PilotQuery(BaseModel):
    query: str = Field(min_length=1, max_length=8000)


def create_app(verify_pat: Callable[[str], Awaitable[bool]] = verify_wiki_pat) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
    sessions: dict[str, float] = {}

    def bearer(authorization: str | None) -> str:
        match = BEARER.fullmatch(authorization or "")
        if not match:
            raise HTTPException(401, "Bearer credential required.")
        return match[1]

    def require_session(authorization: str | None = Header(default=None)):
        session = bearer(authorization)
        if sessions.get(session, 0) <= time.monotonic():
            sessions.pop(session, None)
            raise HTTPException(401, "Verify your wiki PAT again.")
        return session

    @app.get("/api/pat")
    async def discovery(response: Response):
        response.headers["Cache-Control"] = "no-store"
        return {"mode": "wiki-pat-pilot"}

    @app.post("/api/pat/session")
    async def activate(response: Response, authorization: str | None = Header(default=None)):
        token = bearer(authorization)
        http_err = (httpx.HTTPError, ValueError) if httpx is not None else (ValueError,)
        try:
            verified = await verify_pat(token)
        except http_err:
            raise HTTPException(502, "The wiki could not verify this PAT.") from None
        if not verified:
            raise HTTPException(401, "The wiki rejected this PAT.")
        now = time.monotonic()
        for expired in [key for key, expiry in sessions.items() if expiry <= now]:
            sessions.pop(expired, None)
        while len(sessions) >= MAX_SESSIONS:
            oldest = min(sessions, key=sessions.__getitem__)
            sessions.pop(oldest, None)
        session = secrets.token_urlsafe(32)
        sessions[session] = now + SESSION_SECONDS
        response.headers["Cache-Control"] = "no-store"
        return {"session": session}

    @app.post("/api/pat/logout")
    async def logout(response: Response, session: str = Depends(require_session)):
        sessions.pop(session, None)
        response.headers["Cache-Control"] = "no-store"
        return {"status": "ok"}

    @app.get("/api/health", dependencies=[Depends(require_session)])
    async def health(response: Response):
        response.headers["Cache-Control"] = "no-store"
        return {"status": "ok", "indexed_chunks": 1, "reindexing": False, "default_local_model": PILOT_MODEL}

    @app.get("/api/models", dependencies=[Depends(require_session)])
    async def models(response: Response):
        response.headers["Cache-Control"] = "no-store"
        return {"local_models": [PILOT_MODEL], "default_local_model": PILOT_MODEL}

    @app.post("/api/chat", dependencies=[Depends(require_session)])
    async def chat(request: PilotQuery):
        def events():
            for event in (
                {"type": "sources", "model": PILOT_MODEL, "sources": []},
                {"type": "token", "content": "PAT verified. This is a synthetic answer from the Wiki Assist pilot."},
                {"type": "done"},
            ):
                yield f"data: {json.dumps(event)}\n\n"

        return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-store"})

    @app.get("/")
    @app.get("/index.html")
    async def notebook():
        return FileResponse(REPO / "index.html")

    for name in ("js", "css", "examples"):
        app.mount(f"/{name}", StaticFiles(directory=REPO / name), name=name)
    app.mount("/mobile", StaticFiles(directory=REPO / "mobile", html=True), name="mobile")
    return app


app = create_app()
