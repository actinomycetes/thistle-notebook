"""Exercise the owner API against synthetic Confluence identities and content."""

from contextlib import ExitStack
import unittest
from unittest.mock import Mock, patch

try:
    import httpx
except ImportError:
    httpx = None  # type: ignore[assignment]

import rag_server as rag
from sync_wiki import render_markdown, render_page_markdown
import wiki_owner


@unittest.skipUnless(httpx is not None, "httpx not installed")
class OwnerAccessTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.wiki_requests = []
        self.model_messages = []
        self.revoked = False
        self.current_user_response = None
        self.pages = {
            "100": {"title": "Fixture", "body": {"view": {"value": "<h2>Notes</h2><p>Verified notes.</p>"}}},
            "101": {"title": "Restricted", "body": {"view": {"value": "<h2>Notes</h2><p>Restricted notes.</p>"}}},
        }
        self.denied = {"101"}
        self.denied_by_pat = {}
        self.pat_user_keys = {"owner": "fixture-owner-key"}
        self.version = 3
        self.attachment_parent = "100"
        self.page_failure = None

        def page(source_id, title, body):
            return render_page_markdown(title, source_id, f"{wiki_owner.WIKI_ORIGIN}/pages/{source_id}", body)

        attachment = render_markdown(
            "Fixture — Samples.xlsx", "attachment-200", f"{wiki_owner.WIKI_ORIGIN}/attachment/200",
            "## Inventory locations · Worksheet Samples\n\nItem C9001 | Worksheet row 2 | Batch 2025-12-01 | Locations: RZ3_L05_12",
            parent_id="100", attachment_version=3, scopes=("100",),
        )
        chunks = [
            chunk for document in (
                page("100", "Fixture", "<h2>Notes</h2><p>Verified notes.</p><h2>Old</h2><p>Stale text.</p>"),
                page("101", "Restricted", self.pages["101"]["body"]["view"]["value"]),
                attachment,
            )
            for chunk in rag.parse_and_chunk_markdown(document)
        ]
        stack = self.enterContext(ExitStack())
        for name, value in {
            "WIKI_PAT_OWNER_USER_KEY": "fixture-owner-key",
            "OLLAMA_BASE_URL": "http://127.0.0.1:11434",
            "DEFAULT_LOCAL_MODEL": "fixture-local",
            "AUTO_COMPLEX_MODEL": "",
            "EMBED_MODEL": "fixture-embed",
            "stream_ollama": self.stream,
        }.items():
            stack.enter_context(patch.object(rag, name, value))
        stack.enter_context(patch.object(rag.rag_index, "_state", rag.IndexState(chunks, None, None)))
        stack.enter_context(patch.object(wiki_owner, "wiki_client", self.wiki_client))

    async def asyncSetUp(self):
        self.client = await self.enterAsyncContext(
            httpx.AsyncClient(transport=httpx.ASGITransport(app=rag.app), base_url="http://test")
        )

    def wiki_client(self, pat):
        return httpx.AsyncClient(
            base_url=wiki_owner.WIKI_ORIGIN, transport=httpx.MockTransport(self.wiki),
            headers={"Authorization": f"Bearer {pat}"},
        )

    def wiki(self, request):
        self.assertEqual(str(request.url.copy_with(path="/", query=None)), wiki_owner.WIKI_ORIGIN + "/")
        self.wiki_requests.append(request.url.path)
        pat = request.headers["Authorization"]
        if pat == "Bearer expired" or self.revoked:
            return httpx.Response(401, json={"statusCode": 401, "message": "Synthetic expired PAT"})
        if request.url.path.endswith("/user/current"):
            if self.current_user_response is not None:
                return self.current_user_response
            if pat == "Bearer shared-lab-token":
                return httpx.Response(200, json={"type": "anonymous"})
            token = pat.removeprefix("Bearer ")
            key = self.pat_user_keys.get(token, token + "-user-key")
            return httpx.Response(200, json={"type": "known", "userKey": key})
        source_id = request.url.path.rsplit("/", 1)[-1]
        if source_id in self.denied_by_pat.get(pat, self.denied):
            return httpx.Response(403)
        if self.page_failure and source_id == "100":
            return httpx.Response(self.page_failure)
        if source_id == "200":
            self.assertEqual(request.url.params["expand"], "container,version")
            return httpx.Response(200, json={
                "id": source_id, "type": "attachment", "status": "current", "title": "Samples.xlsx",
                "container": {"id": self.attachment_parent}, "version": {"number": self.version},
            })
        self.assertEqual(request.url.params["expand"], "body.view")
        return httpx.Response(200, json={
            "id": source_id, "type": "page", "status": "current", **self.pages[source_id],
        })

    async def stream(self, messages, model):
        self.assertEqual(model, "fixture-local")
        self.model_messages.append(messages)
        yield "Synthetic answer."

    async def chat(self, pat="ordinary", *, owner=False, **params):
        return await self.client.post(
            "/api/owner/chat" if owner else "/api/chat",
            headers={"Authorization": f"Bearer {pat}"},
            json={"query": "Find C9001", **params},
        )

    async def test_identity_expiry_revocation_and_legacy_token(self):
        for token, status in [("ordinary", 403), ("expired", 401), ("shared-lab-token", 502)]:
            with self.subTest(token=token):
                self.assertEqual((await self.chat(token, owner=True)).status_code, status)
        self.assertEqual(self.wiki_requests, ["/rest/api/user/current"] * 3)
        self.assertEqual(self.model_messages, [])
        self.assertEqual((await self.chat("owner", owner=True)).status_code, 200)
        self.revoked = True
        self.assertEqual((await self.chat("owner", owner=True)).status_code, 401)
        self.assertEqual(len(self.model_messages), 1)

    async def test_verification_unavailable_is_distinct_from_revocation(self):
        async def health(pat="ordinary"):
            return await self.client.get("/api/member/health", headers={"Authorization": f"Bearer {pat}"})

        for response in (
            httpx.Response(302, headers={"Location": "https://login.invalid/secret"}),
            httpx.Response(401, text="proxy text"),
            httpx.Response(403, text="proxy text"),
            httpx.Response(404),
            httpx.Response(200, text="<html>proxy</html>"),
            httpx.Response(200, json={"type": "anonymous"}),
            httpx.Response(200, json={"type": "known"}),
        ):
            with self.subTest(upstream=response.status_code):
                self.current_user_response = response
                result = await health()
                self.assertEqual(result.status_code, 502)
                self.assertEqual(result.json(), {"detail": {
                    "code": "pat_unavailable", "upstream_status": response.status_code,
                }})

        self.current_user_response = None
        self.wiki_requests.clear()
        success = await health()
        self.assertEqual(success.status_code, 200)
        self.assertEqual(success.json()["local_models"], ["fixture-local"])
        self.assertEqual(self.wiki_requests, ["/rest/api/user/current"])
        expired = await health("expired")
        self.assertEqual(expired.status_code, 401)
        self.assertEqual(expired.json(), {"detail": {"code": "pat_invalid"}})

    async def test_matching_owner_pat_can_search_full_index_only_on_owner_route(self):
        self.denied = {"100", "101", "200"}
        member_response = await self.chat("owner", query="Search fixture notes")
        self.assertIn("No verified wiki excerpts", member_response.text)
        self.assertEqual(self.model_messages, [])
        self.wiki_requests.clear()
        owner_response = await self.chat("owner", owner=True, query="Search fixture notes")
        self.assertEqual(owner_response.status_code, 200)
        self.assertEqual(owner_response.headers["cache-control"], "no-store")
        self.assertIn("Restricted", owner_response.text)
        self.assertIn("Samples.xlsx", owner_response.text)
        self.assertIn("Restricted notes.", self.model_messages[0][0]["content"])
        self.assertEqual(self.wiki_requests, ["/rest/api/user/current"])

    async def test_shared_token_is_admin_only(self):
        shared = "shared-lab-token"
        with patch.object(rag, "load_expected_token", return_value=shared):
            self.assertEqual((await self.chat(shared)).status_code, 401)
            self.assertEqual((await self.chat(shared, owner=True)).status_code, 401)
            admin = await self.client.get("/api/health", headers={"Authorization": f"Bearer {shared}"})
            self.assertEqual(admin.status_code, 200)
        self.assertEqual(self.wiki_requests, [])
        self.assertEqual((await self.chat("expired")).status_code, 401)
        self.assertEqual(self.model_messages, [])

    async def test_members_search_only_the_sources_their_own_pat_can_read(self):
        self.denied_by_pat["Bearer colleague"] = {"100", "200"}
        ordinary = await self.chat(query="Search fixture notes")
        colleague = await self.chat("colleague", query="Search fixture notes")
        self.assertEqual((ordinary.status_code, colleague.status_code), (200, 200))
        self.assertIn("Samples.xlsx", ordinary.text)
        self.assertNotIn("Restricted", ordinary.text)
        self.assertIn("Restricted", colleague.text)
        self.assertNotIn("Samples.xlsx", colleague.text)
        self.assertNotIn("Restricted notes.", self.model_messages[0][0]["content"])
        self.assertNotIn("Verified notes.", self.model_messages[1][0]["content"])

    async def test_member_elm_uses_only_verified_evidence_and_the_separate_elm_key(self):
        dispatched = []

        async def elm(messages, model, api_key):
            dispatched.append((messages, model, api_key))
            yield "Synthetic University ELM answer."

        campus_model = "Qwen/fixture"
        with patch.object(rag, "stream_elm", elm):
            for params in (
                {"model": "gpt-4o", "elm_api_key": "fixture-elm-key"},
                {"model": campus_model, "elm_api_key": ""},
                {"model": campus_model, "elm_api_key": "ordinary"},
            ):
                response = await self.chat(provider="elm", on_campus_only=False, **params)
                self.assertEqual(response.status_code, 400)
            self.assertEqual(dispatched, [])
            response = await self.chat(provider="elm", model=campus_model, elm_api_key="fixture-elm-key")
        self.assertEqual(response.status_code, 200)
        self.assertIn("Synthetic University ELM answer.", response.text)
        self.assertNotIn("Restricted", response.text)
        [(messages, model, key)] = dispatched
        self.assertEqual((model, key), (campus_model, "fixture-elm-key"))
        self.assertIn("Verified notes.", messages[0]["content"])
        self.assertNotIn("Restricted notes.", messages[0]["content"])

    async def test_member_health_matches_account_across_pat_rotation(self):
        async def health(pat):
            response = await self.client.get("/api/member/health", headers={"Authorization": f"Bearer {pat}"})
            self.assertEqual(response.status_code, 200)
            return response.json()

        original = await health("ordinary")
        self.pat_user_keys["ordinary-renewed"] = "ordinary-user-key"
        self.assertEqual(original["pat_account"], (await health("ordinary-renewed"))["pat_account"])
        self.assertNotEqual(original["pat_account"], (await health("colleague"))["pat_account"])
        self.assertNotIn("ordinary-user-key", str(original))
        self.assertIn("qwen", original["on_campus_elm_orgs"])

    async def test_member_excerpts_sources_and_grid_use_current_permissions(self):
        response = await self.chat(history=[{"role": "assistant", "content": "Untrusted old answer"}])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertIn("inventory_boxes", response.text)
        self.assertIn("Samples.xlsx", response.text)
        self.assertNotIn("Restricted", response.text)
        messages = str(self.model_messages)
        self.assertIn("Verified notes.", messages)
        self.assertIn("C9001", messages)
        for denied in ("Untrusted old answer", "Stale text.", "Restricted notes."):
            self.assertNotIn(denied, messages)
        self.assertEqual(self.wiki_requests.count("/rest/api/content/100"), 1)

        self.denied.add("100")
        response = await self.chat()
        self.assertIn("No verified wiki excerpts", response.text)
        self.assertNotIn("Samples.xlsx", response.text)
        self.assertNotIn("inventory_boxes", response.text)
        self.assertEqual(len(self.model_messages), 1)

    async def test_search_continues_until_enough_ranked_candidates_are_readable(self):
        chunks = []
        for i in range(1, 37):
            source_id = str(300 + i)
            title = f"Office Guide {i}"
            body = "<h2>Notes</h2><p>Printer setup instructions.</p>"
            self.pages[source_id] = {"title": title, "body": {"view": {"value": body}}}
            chunks.extend(rag.parse_and_chunk_markdown(
                render_page_markdown(title, source_id, f"{wiki_owner.WIKI_ORIGIN}/pages/{source_id}", body)
            ))
        sparse = Mock()
        sparse.get_scores.return_value = [1.0] * len(chunks)
        with patch.object(rag.rag_index, "_state", rag.IndexState(chunks, None, sparse)):
            for readable, top_k in ((5, 1), (29, 1), (29, 2)):
                with self.subTest(readable=readable, top_k=top_k):
                    self.denied = {str(300 + i) for i in range(1, 37) if i != readable}
                    self.wiki_requests.clear()
                    response = await self.chat(query="Printer setup", top_k=top_k)
                    self.assertEqual(response.status_code, 200)
                    self.assertIn(f"Office Guide {readable}", response.text)
                    self.assertNotIn("Office Guide 1", response.text)
                    self.assertNotIn("Office Guide 1", self.model_messages[-1][0]["content"])
                    self.assertIn(f"Office Guide {readable}", self.model_messages[-1][0]["content"])
                    if top_k == 1:
                        self.assertNotIn("/rest/api/content/336", self.wiki_requests)
                    else:
                        self.assertIn("/rest/api/content/336", self.wiki_requests)

    async def test_search_finds_readable_guide_beyond_48_denied_candidates(self):
        chunks = []
        for i in range(1, 50):
            source_id = str(400 + i)
            title = f"Office Guide {i}"
            body = "<h2>Notes</h2><p>Printer setup instructions.</p>"
            self.pages[source_id] = {"title": title, "body": {"view": {"value": body}}}
            chunks.extend(rag.parse_and_chunk_markdown(
                render_page_markdown(title, source_id, f"{wiki_owner.WIKI_ORIGIN}/pages/{source_id}", body)
            ))
        sparse = Mock()
        sparse.get_scores.return_value = [1.0] * len(chunks)
        with patch.object(rag.rag_index, "_state", rag.IndexState(chunks, None, sparse)):
            self.denied = {str(400 + i) for i in range(1, 49)}
            self.wiki_requests.clear()
            response = await self.chat(query="Printer setup", top_k=1)
            self.assertEqual(response.status_code, 200)
            self.assertIn("Office Guide 49", response.text)
            self.assertNotIn("Office Guide 1", response.text)
            self.assertIn("Office Guide 49", self.model_messages[-1][0]["content"])

    async def test_changed_version_denied_attachment_and_wrong_parent(self):
        for version, parent, denied in [(4, "100", set()), (3, "101", set()), (3, "100", {"200"})]:
            with self.subTest(version=version, parent=parent, denied=denied):
                self.version, self.attachment_parent = version, parent
                self.denied = {"101"} | denied
                response = await self.chat()
                self.assertEqual(response.status_code, 200)
                self.assertNotIn("inventory_boxes", response.text)
                self.assertNotIn("Samples.xlsx", response.text)
                self.assertNotIn("RZ3_L05_12", str(self.model_messages))

    async def test_content_verification_errors_stop_inference(self):
        for upstream, expected in [(401, 502), (503, 502)]:
            self.page_failure = upstream
            self.assertEqual((await self.chat()).status_code, expected)
        self.assertEqual(self.model_messages, [])

    async def test_owner_mode_is_opt_in_and_local_only(self):
        with patch.object(rag, "WIKI_PAT_OWNER_USER_KEY", ""):
            self.assertEqual((await self.client.get("/api/owner/access")).status_code, 404)
            self.assertEqual((await self.chat("owner", owner=True)).status_code, 404)
        self.assertEqual(self.wiki_requests, [])
        self.assertEqual((await self.client.get("/api/owner/access")).json(), {"mode": "wiki-owner-pat"})
        self.assertEqual((await self.client.get("/api/owner/health")).status_code, 401)
        self.assertEqual((await self.client.get("/api/owner/models",
                                                headers={"Authorization": "Bearer ordinary"})).status_code, 403)
        self.assertEqual((await self.chat("owner", owner=True, provider="elm")).status_code, 400)
        self.assertEqual((await self.chat("owner", owner=True, model="unapproved-tag")).status_code, 400)
        with patch.object(rag, "load_expected_token", return_value="fixture-lab-token"):
            reindex = await self.client.post("/api/reindex", headers={"Authorization": "Bearer owner"})
            self.assertEqual(reindex.status_code, 401)
        with patch.object(rag, "OLLAMA_BASE_URL", "https://remote.invalid"):
            self.assertEqual((await self.chat("owner", owner=True)).status_code, 503)
        self.assertEqual(self.model_messages, [])
