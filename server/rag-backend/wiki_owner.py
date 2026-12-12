"""Request-local Confluence permissions for the member and owner PAT endpoints."""

import asyncio
from contextlib import asynccontextmanager
import hmac
import re

from fastapi import HTTPException
try:
    import httpx
except ImportError:  # pragma: no cover - optional for stdlib-only unit tests
    httpx = None  # type: ignore[assignment]


WIKI_ORIGIN = "https://www.wiki.ed.ac.uk"
PAT_HEADER = re.compile(r"Bearer ([\x21-\x7e]{1,2048})")
CURRENT_USER_PATH = "/rest/api/user/current"
PAGE_ID = re.compile(r"[0-9]+")
ATTACHMENT_ID = re.compile(r"[A-Za-z0-9_-]+")


def require_owner_enabled(owner_key):
    if not owner_key:
        raise HTTPException(404, "Owner PAT access is unavailable.")


def wiki_client(pat):
    if httpx is None:
        raise HTTPException(503, "Wiki PAT access requires httpx.")
    return httpx.AsyncClient(
        base_url=WIKI_ORIGIN, timeout=10, follow_redirects=False, trust_env=False,
        headers={"Authorization": f"Bearer {pat}", "Accept": "application/json"},
    )


def verification_unavailable(upstream_status=None):
    detail = {"code": "pat_unavailable"}
    if upstream_status is not None:
        detail["upstream_status"] = upstream_status
    return HTTPException(502, detail)


@asynccontextmanager
async def open_wiki(authorization, *, owner_key=None):
    match = PAT_HEADER.fullmatch(authorization or "")
    if not match:
        raise HTTPException(401, "University wiki PAT required.")
    async with wiki_client(match[1]) as client:
        access = OwnerWiki(client)
        try:
            user = await access.get(CURRENT_USER_PATH)
            if not user or user.get("type") not in ("known", "user"):
                raise verification_unavailable(200)
            actual_key = user.get("userKey")
            if not isinstance(actual_key, str) or not actual_key:
                raise verification_unavailable(200)
            if owner_key is not None and not hmac.compare_digest(actual_key.encode(), owner_key.encode()):
                raise HTTPException(403, {"code": "pat_owner_denied"})
            access.user_key = actual_key
            yield access
        finally:
            pending = [task for task in access.requests.values() if not task.done()]
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)


class OwnerWiki:
    def __init__(self, client):
        self.client = client
        self.limit = asyncio.Semaphore(6)
        self.requests = {}

    async def get(self, path, *, expand=""):
        http_err = (httpx.HTTPError, ValueError) if httpx is not None else (ValueError,)
        try:
            async with self.limit:
                response = await self.client.get(path, params={"expand": expand} if expand else None)
            status = response.status_code
            if path != CURRENT_USER_PATH and status in (403, 404):
                return None
            if path == CURRENT_USER_PATH and status == 401:
                try:
                    error = response.json()
                except ValueError:
                    error = None
                # A proxy can issue a bare 401. Require the wiki REST error envelope.
                if isinstance(error, dict) and error.get("statusCode") == 401 and isinstance(error.get("message"), str):
                    raise HTTPException(401, {"code": "pat_invalid"})
            if not 200 <= status < 300:
                raise verification_unavailable(status)
            try:
                payload = response.json()
            except ValueError:
                raise verification_unavailable(status) from None
        except http_err:
            raise verification_unavailable() from None
        if not isinstance(payload, dict):
            raise verification_unavailable(status)
        return payload

    async def content(self, source_id, *, kind):
        if kind == "page":
            if not PAGE_ID.fullmatch(source_id):
                return None
        elif kind == "attachment":
            if not ATTACHMENT_ID.fullmatch(source_id):
                return None
        else:
            return None
        key = (source_id, kind)
        if key not in self.requests:
            expand = "body.view" if kind == "page" else "container,version"
            self.requests[key] = asyncio.create_task(self.get(f"/rest/api/content/{source_id}", expand=expand))
        result = await self.requests[key]
        if (result and str(result.get("id")) == source_id and result.get("type") == kind
                and result.get("status") == "current"):
            return result
        return None
