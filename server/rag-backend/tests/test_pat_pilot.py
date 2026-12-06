"""The PAT pilot exchanges a verified credential for a temporary fixture session."""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

try:
    import httpx
except ImportError:
    httpx = None  # type: ignore[assignment]

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pat_pilot


@unittest.skipUnless(httpx is not None, "httpx not installed")
class PatPilotTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_a_verified_unexpired_session_can_use_assist(self):
        supplied = []

        async def verify(pat):
            supplied.append(pat)
            return pat == "synthetic-valid-pat"

        app = pat_pilot.create_app(verify)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
            self.assertEqual((await client.get("/api/pat")).json(), {"mode": "wiki-pat-pilot"})
            for route in ("/api/health", "/api/models"):
                self.assertEqual((await client.get(route)).status_code, 401)
            self.assertEqual((await client.post("/api/chat", json={"query": "fixture"})).status_code, 401)
            self.assertEqual((await client.post("/api/pat/session")).status_code, 401)
            self.assertEqual((await client.post("/api/pat/session", headers={
                "Authorization": "Bearer synthetic-invalid",
            })).status_code, 401)
            verified = await client.post("/api/pat/session", headers={"Authorization": "Bearer synthetic-valid-pat"})
            self.assertEqual(verified.status_code, 200)
            self.assertEqual(verified.headers["cache-control"], "no-store")
            self.assertEqual(supplied, ["synthetic-invalid", "synthetic-valid-pat"])
            session = verified.json()["session"]
            self.assertNotEqual(session, supplied[-1])
            self.assertEqual((await client.get("/api/health", headers={
                "Authorization": "Bearer synthetic-valid-pat",
            })).status_code, 401)
            headers = {"Authorization": f"Bearer {session}"}
            self.assertEqual((await client.get("/api/health", headers=headers)).status_code, 200)
            result = await client.post("/api/chat", headers=headers, json={"query": "fixture", "provider": "elm"})
            self.assertIn("synthetic answer", result.text)
            self.assertEqual((await client.get("/server/rag-backend/.env.example")).status_code, 404)
            with patch.object(pat_pilot.time, "monotonic", return_value=pat_pilot.time.monotonic() + 901):
                self.assertEqual((await client.get("/api/health", headers=headers)).status_code, 401)

    async def test_unavailable_wiki_does_not_issue_a_session(self):
        async def verify(pat):
            raise httpx.ConnectError("fixture failure")

        app = pat_pilot.create_app(verify)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
            response = await client.post("/api/pat/session", headers={"Authorization": "Bearer synthetic-pat"})
            self.assertEqual(response.status_code, 502)
            self.assertNotIn("session", response.json())
