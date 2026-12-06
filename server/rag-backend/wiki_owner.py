"""Request-local Confluence permissions for the opt-in owner PAT endpoints."""

import asyncio
from contextlib import asynccontextmanager
import re

from fastapi import HTTPException
import httpx


WIKI_ORIGIN = "https://www.wiki.ed.ac.uk"
PAT_HEADER = re.compile(r"Bearer ([\x21-\x7e]{1,2048})")
PAGE_ID = re.compile(r"[0-9]+")


def require_owner_enabled(owner_key):
    if not owner_key:
        raise HTTPException(404, "Owner PAT access is unavailable.")


def wiki_client(pat):
    return httpx.AsyncClient(
        base_url=WIKI_ORIGIN, timeout=10, follow_redirects=False, trust_env=False,
        headers={"Authorization": f"Bearer {pat}", "Accept": "application/json"},
    )


@asynccontextmanager
async def open_owner_wiki(authorization, owner_key):
    require_owner_enabled(owner_key)
    match = PAT_HEADER.fullmatch(authorization or "")
    if not match:
        raise HTTPException(401, "University wiki PAT required.")
    async with wiki_client(match[1]) as client:
        access = OwnerWiki(client)
        user = await access.get("/rest/api/user/current")
        if not user or user.get("type") not in ("known", "user"):
            raise HTTPException(401, "The wiki did not accept this PAT.")
        if user.get("userKey") != owner_key:
            raise HTTPException(403, "Owner PAT access is not granted to this account.")
        yield access


class OwnerWiki:
    def __init__(self, client):
        self.client = client
        self.limit = asyncio.Semaphore(6)
        self.requests = {}

    async def get(self, path, *, expand=""):
        try:
            async with self.limit:
                response = await self.client.get(path, params={"expand": expand} if expand else None)
            if response.status_code == 401 or response.is_redirect:
                raise HTTPException(401, "The wiki did not accept this PAT.")
            if response.status_code in (403, 404):
                return None
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError):
            raise HTTPException(502, "The wiki could not verify access.") from None
        if not isinstance(payload, dict):
            raise HTTPException(502, "The wiki could not verify access.")
        return payload

    async def content(self, source_id, *, kind):
        if not PAGE_ID.fullmatch(source_id):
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
