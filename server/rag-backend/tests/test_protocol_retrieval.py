"""Synthetic tests for Protocols & Stock Solutions provenance and multi-reagent follow-up retrieval."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import rag_server as rag
import sync_wiki as sync
from wiki_protocols import (
    _clean_reagent_candidate,
    _extract_ordered_reagents,
    _is_attachment_chunk,
    build_protocol_index,
    protocol_hits,
    protocol_scope,
    protocol_scopes,
    resolve_protocol_context,
)


WIKI_BASE = "https://example.invalid/wiki"


def _build_synthetic_corpus():
    """Build a synthetic lab wiki corpus with Protocols, Stock Solutions, COSHH noise, databases, and guides."""
    chunks: list[dict[str, str]] = []

    # 1. Protocols root (id 500)
    chunks.extend(rag.parse_and_chunk_markdown(sync.render_markdown(
        "Protocols",
        "500",
        f"{WIKI_BASE}/spaces/TAG/pages/500/Protocols",
        "Central directory of standard lab procedures and reagent recipes.",
        protocol_scopes=("500",),
    )))

    # 2. Child of Protocols: Tissue Culture Stock Solutions (id 510)
    stock_body = "\n\n".join([
        "## 12-O-tetradecanoylphorbol-13-acetate/phorbol-12-myristate-13-acetate (TPA/PMA), 1 mM\n\n"
        "Add 1.6 mL DMSO to 1 mg TPA. Aliquot at -20C. For 200 uM working solution, dilute 100 uL stock in 400 uL DMSO.",

        "## Reagent-X2, 10 mM\n\n"
        "Dissolve 5 mg Reagent-X2 in 1.25 mL DMSO to prepare 10 mM stock. Aliquot 50 uL at -20C. Dilute 1:1000 for 10 uM working concentration.",

        "## Cortisol-H, 5 mg/mL\n\n"
        "Dissolve 25 mg Cortisol-H in 5 mL sterile ethanol. Filter sterilize (0.22 um) and store aliquots at -20C.",

        "## Lectin-L (LEC-L), 1 mg/mL\n\n"
        "Reconstitute 5 mg LEC-L in 5 mL sterile PBS to prepare 1 mg/mL stock. Aliquot 100 uL at -20C.",

        "## Caspase-Inh (QVD-X), 20 mM\n\n"
        "Dissolve 5 mg QVD-X in 485 uL DMSO for 20 mM stock solution. Store aliquots at -20C.",

        "## Café Acid, 10 mM\n\n"
        "Dissolve Café Acid in DMSO to 10 mM and store in dark aliquots at -20C.",

        "## Sodium butyrate (NaB), 1 M\n\n"
        "Dissolve 1.1 g sodium butyrate in 10 mL sterile water and filter sterilize.",

        "## Miscellaneous Additives\n\n"
        "For Cobalt-99 preparation, dissolve 2 mg Cobalt-99 in 1 mL sterile PBS and freeze at -20C.",
    ])
    chunks.extend(rag.parse_and_chunk_markdown(sync.render_markdown(
        "Tissue Culture Stock Solutions",
        "510",
        f"{WIKI_BASE}/spaces/TAG/pages/510/Tissue+Culture+Stock+Solutions",
        stock_body,
        parent_id="500",
        ancestor_ids=("500",),
        protocol_scopes=("510", "500"),
    )))

    # 3. Child of Protocols whose title does NOT contain the word "protocol" (id 520)
    chunks.extend(rag.parse_and_chunk_markdown(sync.render_markdown(
        "Cryopreservation Guide",
        "520",
        f"{WIKI_BASE}/spaces/TAG/pages/520/Cryopreservation+Guide",
        "## T-cell lines\n\nResuspend 5e6 T-cell lines in 1 mL 90% FBS + 10% DMSO, cool at -1C/min, transfer to LN2.",
        parent_id="500",
        ancestor_ids=("500",),
        protocol_scopes=("500",),
    )))

    # 4. Child of Protocols with a large handbook attachment (id 530) creating generic "protocol" / "working solutions" noise
    for page_num in range(1, 9):
        chunks.extend(rag.parse_and_chunk_markdown(sync.render_markdown(
            "Flow Cytometry General Protocols — Handbook.pdf",
            f"attachment-53{page_num}",
            f"{WIKI_BASE}/pages/viewpage.action?pageId=530&preview=%2F530%2F53{page_num}%2FHandbook.pdf",
            f"## Page {page_num}\n\nGeneral flow cytometry protocol notes on preparing working solutions and chemical fluorophore dilutions for staining.",
            parent_id="530",
            ancestor_ids=("500", "530"),
            protocol_scopes=("530", "500"),
        )))

    # 5. Health & Safety COSHH docs (id 600) with heavy overlap on "prepare working solutions chemical"
    for idx in range(1, 7):
        chunks.extend(rag.parse_and_chunk_markdown(sync.render_markdown(
            f"Health & Safety — COSHH 00{idx} Organic Solvents.docx",
            f"attachment-60{idx}",
            f"{WIKI_BASE}/pages/viewpage.action?pageId=600&preview=%2F600%2F60{idx}%2FCOSHH.docx",
            f"## Document\n\nCOSHH safety assessment {idx}: prepare working solutions of hazardous chemical reagents in a fume hood wearing PPE.",
            parent_id="600",
            ancestor_ids=("600",),
        )))

    # 6. Cell Database (id 700) with reactivation protocol attachment (NOT under Protocols)
    chunks.extend(rag.parse_and_chunk_markdown(sync.render_markdown(
        "Cell Database — Virus7_Propagation_Protocol.pdf",
        "attachment-701",
        f"{WIKI_BASE}/pages/viewpage.action?pageId=700&preview=%2F700%2F701%2FVirus7_Propagation_Protocol.pdf",
        "## Page 2\n\nReactivate TargetLine infected with Virus7 using cocktail stimulation: "
        "Round 1 adds Reagent-X2 (10 uM), Cortisol-H, and TPA. Round 2 adds LEC-L (3.75 ug/mL) and Cortisol-H.",
        parent_id="700",
        scopes=("700",),
        ancestor_ids=("700",),
    )))

    # 7. Order Request & Purchased Items (id 800) mentioning Reagent-X2 and LEC-L
    chunks.extend(rag.parse_and_chunk_markdown(sync.render_markdown(
        "Order Request & Purchased Items — ShoppingList.xlsx",
        "attachment-801",
        f"{WIKI_BASE}/pages/viewpage.action?pageId=800&preview=%2F800%2F801%2FShoppingList.xlsx",
        "## Worksheet 2026-Nov\n\nRow 2 | A (Item): Reagent-X2 | B (Supplier): VendorA | C (Storage): Freezer B2\n"
        "Row 3 | A (Item): LEC-L | B (Supplier): VendorB | C (Storage): Freezer B2",
        parent_id="800",
        scopes=("800",),
        ancestor_ids=("800",),
    )))

    # 8. Distracting dated assay notes, conference abstracts, and meeting notes
    for n in range(1, 6):
        chunks.extend(rag.parse_and_chunk_markdown(sync.render_markdown(
            f"2026-0{n}-10 Assay{n} Cryopreservation and Meeting Notes",
            f"85{n}",
            f"{WIKI_BASE}/spaces/TAG/pages/85{n}/Assay{n}",
            f"## Notes\n\nDiscussed cryopreservation of T-cell lines, Reagent-X2, and LEC-L results from meeting {n}.",
        )))

    # 9. Unrelated topic-switch target: Notebook Export Guide (id 900)
    chunks.extend(rag.parse_and_chunk_markdown(sync.render_markdown(
        "Notebook Export Guide",
        "900",
        f"{WIKI_BASE}/spaces/TAG/pages/900/Notebook+Export+Guide",
        "## Overview\n\nHow to export one notebook as PDF without any attachments from the settings menu.",
    )))
    chunks.extend(rag.parse_and_chunk_markdown(sync.render_markdown(
        "Café Export Guide",
        "901",
        f"{WIKI_BASE}/spaces/TAG/pages/901/Cafe+Export+Guide",
        "## Overview\n\nHow to describe Café theme templates for custom report layouts.",
    )))

    return chunks


class ProtocolAndStockSolutionTests(unittest.TestCase):
    def test_protocol_scopes_tagging_and_frontmatter_roundtrip(self):
        root = {"id": "500", "title": "Protocols"}
        stock = {"id": "510", "title": "Tissue Culture Stock Solutions", "ancestors": [root]}
        child = {"id": "520", "title": "Cryopreservation Guide", "ancestors": [root]}
        safety = {"id": "600", "title": "Health & Safety"}
        dated = {"id": "851", "title": "2026-01-10 Protocol Check"}
        cell_db = {"id": "700", "title": "Cell Database"}
        pages = {p["id"]: p for p in (root, stock, child, safety, dated, cell_db)}

        self.assertEqual(protocol_scopes(root, pages), ["500"])
        self.assertEqual(protocol_scopes(stock, pages), ["510", "500"])
        self.assertEqual(protocol_scopes(child, pages), ["500"])
        self.assertEqual(protocol_scopes(safety, pages), [])
        self.assertEqual(protocol_scopes(dated, pages), [])
        self.assertEqual(protocol_scopes(cell_db, pages), [])

        with TemporaryDirectory() as tmp:
            export_dir = Path(tmp)
            sync.reconcile_export_dir(
                export_dir,
                [
                    {
                        "id": "520",
                        "title": "Cryopreservation Guide",
                        "url": f"{WIKI_BASE}/spaces/TAG/pages/520/Cryopreservation+Guide",
                        "body_html": "<p>Freeze cells slowly.</p>",
                        "parent_id": "500",
                        "ancestor_ids": ["500"],
                        "protocol_scopes": ["500"],
                    }
                ],
                base_url=WIKI_BASE,
            )
            exported_md = (export_dir / "520_Cryopreservation_Guide.md").read_text(encoding="utf-8")
            self.assertIn('protocol_scopes: "500"', exported_md)
            parsed = rag.parse_and_chunk_markdown(exported_md)
            self.assertEqual(len(parsed), 1)
            self.assertEqual(parsed[0].get("protocol_scopes"), "500")
            self.assertEqual(parsed[0].get("parent_id"), "500")

    def test_pre_sync_ancestor_fallback_identifies_protocol_children(self):
        """Even before a fresh wiki sync writes protocol_scopes, parent_id/ancestor_ids under Protocols work."""
        root_md = sync.render_markdown(
            "Protocols",
            "500",
            f"{WIKI_BASE}/spaces/TAG/pages/500/Protocols",
            "Protocols landing page.",
        )
        child_md = sync.render_markdown(
            "Western Blotting",
            "521",
            f"{WIKI_BASE}/spaces/TAG/pages/521/Western+Blotting",
            "Run SDS-PAGE at 120V and transfer to PVDF membrane.",
            parent_id="500",
            ancestor_ids=("500",),
        )
        chunks = [
            *rag.parse_and_chunk_markdown(root_md),
            *rag.parse_and_chunk_markdown(child_md),
        ]
        p_index = build_protocol_index(chunks)
        self.assertEqual(p_index.protocol_chunks, frozenset({0, 1}))

    @unittest.skipUnless(rag.BM25Okapi is not None, "rank_bm25 not installed")
    def test_three_turn_protocol_and_multi_reagent_working_solutions_flow(self):
        chunks = _build_synthetic_corpus()
        state = rag.IndexState(chunks, None, rag.BM25Okapi([rag.tokenize_for_bm25(c["text"]) for c in chunks]))

        # Verify IndexState cached the grounded reagents once per generation
        p_index = state.protocol_index
        self.assertIsNotNone(p_index)
        for expected_key in ("tpa", "pma", "reagentx2", "cortisolh", "lecl", "lec", "qvdx", "caféacid", "sodiumbutyrate", "nab"):
            self.assertIn(expected_key, p_index.reagent_keys)
        self.assertNotIn("pdf", p_index.reagent_keys)
        self.assertNotIn("café", p_index.reagent_keys)
        self.assertNotIn("sodium", p_index.reagent_keys)

        async def run_chat(query: str, history=(), top_k: int = 8):
            async def fake_model(messages, **options):
                yield "OK"

            with patch.object(rag.rag_index, "_state", state), patch.object(rag, "stream_ollama", fake_model):
                response = await rag.chat(rag.ChatRequest(query=query, history=list(history), top_k=top_k))
                events = [
                    json.loads(part.removeprefix("data: "))
                    async for part in response.body_iterator
                    if part.startswith("data: ")
                ]
                return events[0]

        # Turn 1: Reactivation protocol (with typo "proto ol") must still retrieve the protocol in Cell Database
        # without unrelated Flow Cytometry handbook pages under Protocols crowding it out.
        t1_query = "Give me the proto ol to reactivate TargetLine infected with Virus7"
        ev1 = asyncio.run(run_chat(t1_query, top_k=4))
        t1_titles = [s["title"] for s in ev1["sources"]]
        self.assertIn("Cell Database — Virus7_Propagation_Protocol.pdf", t1_titles)

        # Turn 1b: Protocol query matching a child of Protocols without "Protocol" in its title
        ev_cryo = asyncio.run(run_chat("Give me the protocol for cryopreservation of T-cell lines", top_k=3))
        self.assertEqual(ev_cryo["sources"][0]["title"], "Cryopreservation Guide")

        # Simulate Turn 1 assistant protocol answer naming the cocktail reagents (plus PBS/RPMI)
        t1_assistant = (
            "### Preparation of Mock TargetLine Cells\n"
            "Wash with PBS and resuspend in RPMI1640 with QVD-X.\n\n"
            "### First Round of Cocktail Stimulation\n"
            "Add Reagent-X2, Cortisol-H, and TPA into the culture.\n\n"
            "### Second Round of Cocktail Stimulation\n"
            "Add LEC and Cortisol-H into the culture."
        )
        history_after_t1 = [
            rag.ChatMessage(role="user", content=t1_query),
            rag.ChatMessage(role="assistant", content=t1_assistant),
        ]

        # Turn 2: Working solutions follow-up (with typo "simulations" and no explicit chemical names)
        # MUST retrieve Tissue Culture Stock Solutions sections for ALL 4 active cocktail chemicals
        # (Reagent-X2, Cortisol-H, TPA, LEC-L) ahead of all 6 COSHH docs and handbook PDFs!
        t2_query = "How should I prepare working solutions for the chemical used for cocktail simulations?"
        ev2 = asyncio.run(run_chat(t2_query, history=history_after_t1, top_k=8))
        stock_sections_t2 = [
            s["section"]
            for s in ev2["sources"]
            if s["title"] == "Tissue Culture Stock Solutions"
        ]
        self.assertTrue(any("Reagent-X2" in sec for sec in stock_sections_t2), stock_sections_t2)
        self.assertTrue(any("Cortisol-H" in sec for sec in stock_sections_t2), stock_sections_t2)
        self.assertTrue(any("TPA/PMA" in sec for sec in stock_sections_t2), stock_sections_t2)
        self.assertTrue(any("LEC-L" in sec for sec in stock_sections_t2), stock_sections_t2)
        # COSHH docs must not occupy the top slots
        self.assertFalse(any("COSHH" in s["title"] for s in ev2["sources"][:4]), ev2["sources"])

        # Turn 3: Short continuation naming two chemicals ("how about Reagent-X2 and LEC?")
        # MUST inherit solution_prep mode and retrieve BOTH Reagent-X2 and LEC-L from Tissue Culture Stock Solutions!
        history_after_t2 = [
            *history_after_t1,
            rag.ChatMessage(role="user", content=t2_query),
            rag.ChatMessage(role="assistant", content="Here is how to prepare TPA from Tissue Culture Stock Solutions."),
        ]
        t3_query = "how about Reagent-X2 and LEC?"
        ev3 = asyncio.run(run_chat(t3_query, history=history_after_t2, top_k=6))
        stock_sections_t3 = [
            s["section"]
            for s in ev3["sources"][:3]
            if s["title"] == "Tissue Culture Stock Solutions"
        ]
        self.assertTrue(any("Reagent-X2" in sec for sec in stock_sections_t3), ev3["sources"])
        self.assertTrue(any("LEC-L" in sec for sec in stock_sections_t3), ev3["sources"])

        # Body-text fallback inside Tissue Culture Stock Solutions (Cobalt-99 is not a heading)
        ev_body = asyncio.run(run_chat("how about cobalt-99?", history=history_after_t2, top_k=4))
        self.assertEqual(ev_body["sources"][0]["title"], "Tissue Culture Stock Solutions")
        self.assertEqual(ev_body["sources"][0]["section"], "Miscellaneous Additives")

        # Topic switches after protocol / solution-prep turns MUST stay completely unscoped and unmodified
        for unrelated, expected_title in (
            ("How do I export a notebook?", "Notebook Export Guide"),
            ("How do I export one notebook without any attachments?", "Notebook Export Guide"),
            ("Please explain how to export a notebook as PDF.", "Notebook Export Guide"),
            ("Describe Café theme templates", "Café Export Guide"),
        ):
            with self.subTest(unrelated=unrelated):
                ctx = resolve_protocol_context(unrelated, history_after_t2, chunks, protocol_index=p_index)
                self.assertIsNone(ctx.mode)
                self.assertEqual(ctx.retrieval_query, unrelated)
                ev_u = asyncio.run(run_chat(unrelated, history=history_after_t2, top_k=1))
                self.assertEqual([s["title"] for s in ev_u["sources"]], [expected_title])

    @unittest.skipUnless(rag.BM25Okapi is not None, "rank_bm25 not installed")
    def test_stock_solution_vs_inventory_safety_and_explicit_links(self):
        chunks = _build_synthetic_corpus()
        state = rag.IndexState(chunks, None, rag.BM25Okapi([rag.tokenize_for_bm25(c["text"]) for c in chunks]))
        index = rag.HybridIndex()
        index._state = state

        # 1. "stock solution" must prioritize Tissue Culture Stock Solutions, NOT Order Request shopping list
        hits_stock_sol = asyncio.run(index.search("How do I prepare a 10 mM stock solution of Reagent-X2?", top_k=3))
        self.assertEqual(hits_stock_sol[0]["title"], "Tissue Culture Stock Solutions")
        self.assertIn("Reagent-X2", hits_stock_sol[0]["section"])

        # 2. Freezer storage query must yield to inventory (NOT hijacked by protocol mode)
        ctx_store = resolve_protocol_context(
            "Where is Reagent-X2 stored in the freezer?", (), chunks, protocol_index=state.protocol_index
        )
        self.assertIsNone(ctx_store.mode)
        hits_store = asyncio.run(index.search("Where is Reagent-X2 stored in the freezer?", top_k=2))
        self.assertEqual(hits_store[0]["title"], "Order Request & Purchased Items — ShoppingList.xlsx")

        # 3. Explicit safety/COSHH question keeps COSHH docs un-demoted
        ctx_safe = resolve_protocol_context(
            "What are the COSHH safety precautions for working solutions?",
            (),
            chunks,
            protocol_index=state.protocol_index,
        )
        self.assertTrue(ctx_safe.include_safety)
        hits_safe = asyncio.run(index.search("What are the COSHH safety precautions for working solutions?", top_k=4))
        self.assertTrue(any("COSHH" in h["title"] for h in hits_safe), hits_safe)

        # 4. Explicit URL to Tissue Culture Stock Solutions scopes cleanly; unresolved URL does not fall back
        valid_url_q = f"Check {WIKI_BASE}/spaces/TAG/pages/510/Tissue+Culture+Stock+Solutions for Reagent-X2"
        ctx_valid = resolve_protocol_context(valid_url_q, (), chunks, protocol_index=state.protocol_index)
        self.assertEqual(ctx_valid.mode, "solution_prep")
        self.assertEqual(ctx_valid.scope, frozenset({"510"}))
        hits_valid = asyncio.run(index.search(valid_url_q, top_k=2))
        self.assertEqual(hits_valid[0]["title"], "Tissue Culture Stock Solutions")
        self.assertIn("Reagent-X2", hits_valid[0]["section"])

        broken_url_q = f"Check {WIKI_BASE}/pages/999 for Reagent-X2"
        ctx_broken = resolve_protocol_context(broken_url_q, (), chunks, protocol_index=state.protocol_index)
        self.assertIsNone(ctx_broken.mode)

        # 5. Unicode NFKC matching (decomposed Cafe\u0301 Acid matches Café Acid) and multiword Sodium butyrate
        for q, expected_sec in (
            ("How do I reconstitute Cafe\u0301 Acid?", "Café Acid"),
            ("How do I prepare sodium butyrate working solution?", "Sodium butyrate"),
        ):
            with self.subTest(q=q):
                hits_u = asyncio.run(index.search(q, top_k=2))
                self.assertEqual(hits_u[0]["title"], "Tissue Culture Stock Solutions")
                self.assertIn(expected_sec, hits_u[0]["section"])

        # 6. Switching from an earlier inventory turn to "How do I prepare a 10 mM stock of Reagent-X2?"
        #    must NOT stay trapped in the prior inventory database scope.
        inv_history = [
            rag.ChatMessage(role="user", content="Find Reagent-X2 in Order Request & Purchased Items"),
            rag.ChatMessage(role="assistant", content="Reagent-X2 is listed in Order Request & Purchased Items."),
        ]

        async def run_switch():
            async def fake_model(messages, **options):
                yield "OK"

            with patch.object(rag.rag_index, "_state", state), patch.object(rag, "stream_ollama", fake_model):
                response = await rag.chat(
                    rag.ChatRequest(
                        query="How do I prepare a 10 mM stock of Reagent-X2?",
                        history=inv_history,
                        top_k=2,
                    )
                )
                events = [
                    json.loads(part.removeprefix("data: "))
                    async for part in response.body_iterator
                    if part.startswith("data: ")
                ]
                return events[0]

        ev_sw = asyncio.run(run_switch())
        self.assertEqual(ev_sw["sources"][0]["title"], "Tissue Culture Stock Solutions")
        self.assertIn("Reagent-X2", ev_sw["sources"][0]["section"])

    def test_table_formatted_stock_solutions_page_extracts_reagents(self):
        table_md = sync.render_markdown(
            "Buffers & Solutions",
            "550",
            f"{WIKI_BASE}/spaces/TAG/pages/550/Buffers+and+Solutions",
            "## Reagent Table\n\n"
            "- **Reagent**: Compound-Z7 | **Stock**: 50 mM in DMSO | **Storage**: -20C\n"
            "- **Reagent**: Inducer-M (IND-M) | **Stock**: 1 mg/mL in water | **Storage**: 4C",
            protocol_scopes=("550",),
        )
        chunks = rag.parse_and_chunk_markdown(table_md)
        p_index = build_protocol_index(chunks)
        self.assertIn("compoundz7", p_index.reagent_keys)
        self.assertIn("inducerm", p_index.reagent_keys)
        self.assertIn("indm", p_index.reagent_keys)
        self.assertIn("ind", p_index.reagent_keys)

    def test_crawl_with_attachments_propagates_protocol_scopes_to_children_and_attachments(self):
        class FakeResp:
            def __init__(self, payload, headers=None):
                self.payload = payload
                self.status = 200
                self.ok = True
                self.headers = headers or {}

            def json(self):
                return self.payload

            def body(self):
                return self.payload

            def dispose(self):
                pass

        class FakeApi:
            def get(self, url, *, max_redirects=0, max_retries=0, timeout=None):
                if "/rest/api/content?" in url:
                    return FakeResp({
                        "results": [
                            {"id": "500", "title": "Protocols", "ancestors": [], "body": {"view": {"value": "<p>Root</p>"}}},
                            {
                                "id": "510",
                                "title": "Tissue Culture Stock Solutions",
                                "ancestors": [{"id": "500", "title": "Protocols"}],
                                "body": {"view": {"value": "<p>Stocks</p>"}},
                            },
                            {
                                "id": "520",
                                "title": "Cell Freezing",
                                "ancestors": [{"id": "500", "title": "Protocols"}],
                                "body": {"view": {"value": "<p>Freezing</p>"}},
                            },
                        ],
                        "_links": {},
                    })
                if "/520/child/attachment" in url:
                    return FakeResp({
                        "results": [{"id": "99", "title": "FreezingSteps.txt", "_links": {"download": "/wiki/dl/99"}}],
                        "_links": {},
                    })
                if "/child/attachment" in url:
                    return FakeResp({"results": [], "_links": {}})
                if url.endswith("/wiki/dl/99"):
                    return FakeResp(b"Cool cells at -1C per minute before LN2 transfer.")
                raise AssertionError(url)

        docs = sync.crawl_with_attachments(FakeApi(), WIKI_BASE, "TAG", limit=50)
        by_id = {str(d["id"]): d for d in docs}
        self.assertEqual(by_id["500"]["protocol_scopes"], ["500"])
        self.assertEqual(by_id["510"]["protocol_scopes"], ["510", "500"])
        self.assertEqual(by_id["520"]["protocol_scopes"], ["500"])
        self.assertEqual(by_id["attachment-99"]["protocol_scopes"], ["500"])
        self.assertEqual(by_id["attachment-99"]["ancestor_ids"], ["500", "520"])

    @unittest.skipUnless(rag.BM25Okapi is not None, "rank_bm25 not installed")
    def test_non_protocol_ancestor_link_does_not_activate_protocol_retrieval(self):
        """Linking to an ordinary ancestor above Protocols (Office Home -> Protocols -> Printer Setup) must not activate protocol mode."""
        for mode_label, include_protocol_scopes in (("exported", True), ("legacy_ancestors_only", False)):
            with self.subTest(index_mode=mode_label):
                chunks = [
                    *rag.parse_and_chunk_markdown(sync.render_markdown(
                        "Office Home",
                        "100",
                        "https://example.test/pages/100",
                        "Welcome to the main office landing page and shared calendar.",
                    )),
                    *rag.parse_and_chunk_markdown(sync.render_markdown(
                        "Payroll Calendar",
                        "101",
                        "https://example.test/pages/101",
                        "Monthly payroll cut-off dates and summary schedule.",
                    )),
                    *rag.parse_and_chunk_markdown(sync.render_markdown(
                        "Protocols",
                        "500",
                        "https://example.test/pages/500",
                        "Standard operating procedures index.",
                        parent_id="100",
                        ancestor_ids=("100",),
                        protocol_scopes=("500",) if include_protocol_scopes else (),
                    )),
                    *rag.parse_and_chunk_markdown(sync.render_markdown(
                        "Printer Setup",
                        "501",
                        "https://example.test/pages/501",
                        "Connect the label printer via USB and calibrate paper alignment.",
                        parent_id="500",
                        ancestor_ids=("100", "500"),
                        protocol_scopes=("500",) if include_protocol_scopes else (),
                    )),
                    *rag.parse_and_chunk_markdown(sync.render_markdown(
                        "Printer Setup — Guide.pdf",
                        "attachment-501",
                        "https://example.test/pages/viewpage.action?pageId=501&preview=%2F501%2F501%2FGuide.pdf",
                        "## Page 1\n\nStep-by-step label printer driver installation.",
                        parent_id="501",
                        ancestor_ids=("100", "500", "501"),
                        protocol_scopes=("500",) if include_protocol_scopes else (),
                    )),
                ]
                state = rag.IndexState(chunks, None, rag.BM25Okapi([rag.tokenize_for_bm25(c["text"]) for c in chunks]))
                p_index = state.protocol_index
                self.assertNotIn(0, p_index.protocol_chunks)
                self.assertNotIn(1, p_index.protocol_chunks)
                self.assertEqual(p_index.protocol_chunks, frozenset({2, 3, 4}))

                # Ordinary indexed ancestor (100) must NOT activate protocol retrieval
                q_home = "Summarize https://example.test/pages/100"
                ctx_home = resolve_protocol_context(q_home, (), chunks, protocol_index=p_index)
                self.assertIsNone(ctx_home.mode)
                self.assertIsNone(ctx_home.scope)
                self.assertEqual(ctx_home.retrieval_query, q_home)

                # Protocol child (501) activates protocol scope 501 (and matches its page + attachment)
                ctx_child = resolve_protocol_context(
                    "Summarize https://example.test/pages/501", (), chunks, protocol_index=p_index
                )
                self.assertEqual(ctx_child.mode, "protocol")
                self.assertEqual(ctx_child.scope, frozenset({"501"}))

                # Protocols root (500) activates protocol scope 500
                ctx_root = resolve_protocol_context(
                    "Summarize https://example.test/pages/500", (), chunks, protocol_index=p_index
                )
                self.assertEqual(ctx_root.mode, "protocol")
                self.assertEqual(ctx_root.scope, frozenset({"500"}))

                # Unknown page (999) gives no protocol mode
                ctx_unknown = resolve_protocol_context(
                    "Summarize https://example.test/pages/999", (), chunks, protocol_index=p_index
                )
                self.assertIsNone(ctx_unknown.mode)

                # End-to-end search & /api/chat using default top_k=8 must return ONLY Printer Setup + Guide.pdf
                # (fewer than top_k, with zero unrelated pages like Office Home or Payroll Calendar)
                index = rag.HybridIndex()
                index._state = state
                hits_501 = asyncio.run(index.search("Summarize https://example.test/pages/501"))
                self.assertEqual([h["title"] for h in hits_501], ["Printer Setup", "Printer Setup — Guide.pdf"])

                async def run_chat_default(query: str):
                    async def fake_model(messages, **options):
                        yield "OK"

                    with patch.object(rag.rag_index, "_state", state), patch.object(rag, "stream_ollama", fake_model):
                        response = await rag.chat(rag.ChatRequest(query=query))
                        events = [
                            json.loads(part.removeprefix("data: "))
                            async for part in response.body_iterator
                            if part.startswith("data: ")
                        ]
                        return events[0]

                ev_501 = asyncio.run(run_chat_default("Summarize https://example.test/pages/501"))
                self.assertEqual(
                    [s["title"] for s in ev_501["sources"]],
                    ["Printer Setup", "Printer Setup — Guide.pdf"],
                )

    def test_nested_excluded_pages_and_attachments_stay_out_of_protocol_pool(self):
        """Dated notes, inventory databases, and Health & Safety nested under Protocols (plus children/attachments) are excluded consistently."""
        home = {"id": "100", "title": "Office Home", "ancestors": []}
        proto = {"id": "500", "title": "Protocols", "ancestors": [home]}
        printer = {"id": "501", "title": "Printer Setup", "ancestors": [home, proto]}
        dated = {"id": "502", "title": "2026-01-10 Printer Check", "ancestors": [home, proto]}
        dated_child = {"id": "5021", "title": "Follow-up Log", "ancestors": [home, proto, dated]}
        cell_db = {"id": "503", "title": "Cell Database", "ancestors": [home, proto]}
        cell_child = {"id": "5031", "title": "Reference Lines", "ancestors": [home, proto, cell_db]}
        safety = {"id": "504", "title": "Health & Safety", "ancestors": [home, proto]}
        safety_child = {"id": "5041", "title": "PPE Checklist", "ancestors": [home, proto, safety]}
        all_pages = [home, proto, printer, dated, dated_child, cell_db, cell_child, safety, safety_child]
        pages_by_id = {p["id"]: p for p in all_pages}

        # 1. Export-time protocol_scopes excludes nested dated, inventory, and Health & Safety pages and their descendants
        self.assertEqual(protocol_scopes(home, pages_by_id), [])
        self.assertEqual(protocol_scopes(proto, pages_by_id), ["500"])
        self.assertEqual(protocol_scopes(printer, pages_by_id), ["500"])
        for excluded_page in (dated, dated_child, cell_db, cell_child, safety, safety_child):
            with self.subTest(export_excluded=excluded_page["title"]):
                self.assertEqual(protocol_scopes(excluded_page, pages_by_id), [])

        # 2. crawl_with_attachments propagates empty protocol_scopes to attachments of nested excluded pages
        class FakeResp:
            def __init__(self, payload):
                self.payload = payload
                self.status = 200
                self.ok = True
                self.headers = {}

            def json(self):
                return self.payload

            def body(self):
                return self.payload

            def dispose(self):
                pass

        att_map = {
            "501": ("61", "PrinterGuide.txt", b"Calibrate printer before use."),
            "502": ("62", "CheckLog.txt", b"Checked printer alignment on Jan 10."),
            "503": ("63", "CellList.txt", b"Row 1 | ID: C9001 | Name: AlphaLine"),
            "504": ("64", "COSHH.txt", b"Wear gloves and goggles in the wet lab."),
        }

        class FakeApi:
            def get(self, url, *, max_redirects=0, max_retries=0, timeout=None):
                if "/rest/api/content?" in url:
                    return FakeResp({
                        "results": [
                            {**p, "body": {"view": {"value": f"<p>{p['title']} body</p>"}}}
                            for p in all_pages
                        ],
                        "_links": {},
                    })
                for pid, (aid, fname, _) in att_map.items():
                    if f"/{pid}/child/attachment" in url:
                        return FakeResp({
                            "results": [{"id": aid, "title": fname, "_links": {"download": f"/wiki/dl/{aid}"}}],
                            "_links": {},
                        })
                    if url.endswith(f"/wiki/dl/{aid}"):
                        return FakeResp(att_map[pid][2])
                if "/child/attachment" in url:
                    return FakeResp({"results": [], "_links": {}})
                raise AssertionError(url)

        docs = sync.crawl_with_attachments(FakeApi(), WIKI_BASE, "TAG", limit=50)
        by_id = {str(d["id"]): d for d in docs}
        self.assertEqual(by_id["501"]["protocol_scopes"], ["500"])
        self.assertEqual(by_id["attachment-61"]["protocol_scopes"], ["500"])
        for excluded_id in ("502", "5021", "attachment-62", "503", "5031", "attachment-63", "504", "5041", "attachment-64"):
            with self.subTest(crawled_excluded=excluded_id):
                self.assertEqual(by_id[excluded_id]["protocol_scopes"], [])
        # Inventory database & its child/attachment still keep inventory_scopes
        self.assertEqual(by_id["503"]["inventory_scopes"], ["503"])
        self.assertEqual(by_id["5031"]["inventory_scopes"], ["503"])
        self.assertEqual(by_id["attachment-63"]["inventory_scopes"], ["503"])

        # 3. Runtime build_protocol_index excludes all nested excluded pages/children/attachments
        #    BOTH on fresh exported markdown AND on legacy exports (no protocol_scopes / stale scope 500)
        for label, force_legacy in (("exported_roundtrip", False), ("legacy_and_stale_scopes", True)):
            with self.subTest(index_variant=label):
                chunks = []
                for doc in docs:
                    body = doc.get("attachment_text", f"{doc['title']} content")
                    p_scopes = ("500",) if (force_legacy and "500" in doc.get("ancestor_ids", ())) else doc.get("protocol_scopes", ())
                    if force_legacy and doc["id"] in ("500", "501", "attachment-61"):
                        p_scopes = ()
                    md = sync.render_markdown(
                        doc["title"],
                        str(doc["id"]),
                        doc.get("url") or f"{WIKI_BASE}/pages/{doc['id']}",
                        body,
                        parent_id=doc.get("parent_id", ""),
                        scopes=doc.get("inventory_scopes", ()),
                        ancestor_ids=doc.get("ancestor_ids", ()),
                        protocol_scopes=p_scopes,
                    )
                    chunks.extend(rag.parse_and_chunk_markdown(md))

                p_index = build_protocol_index(chunks)
                included_ids = {chunks[i].get("source_id") for i in p_index.protocol_chunks}
                self.assertIn("501", included_ids)
                self.assertIn("attachment-61", included_ids)
                for excluded_id in ("100", "502", "5021", "attachment-62", "503", "5031", "attachment-63", "504", "5041", "attachment-64"):
                    self.assertNotIn(excluded_id, included_ids)

                # Safety root, its child, and its attachment are tracked in safety_chunks
                safety_ids = {chunks[i].get("source_id") for i in p_index.safety_chunks}
                self.assertTrue({"504", "5041", "attachment-64"}.issubset(safety_ids), safety_ids)

                # Linking directly to any nested excluded page or ordinary ancestor must NOT trigger protocol mode
                for non_proto_id in ("100", "502", "503", "504"):
                    ctx = resolve_protocol_context(
                        f"Summarize {WIKI_BASE}/pages/{non_proto_id}", (), chunks, protocol_index=p_index
                    )
                    self.assertIsNone(ctx.mode, f"page {non_proto_id} should not activate protocol mode")


class _StubBM25:
    """Minimal pure-Python token overlap scorer for running HybridIndex.search tests without rank_bm25."""

    def __init__(self, tokenized_docs: list[list[str]]):
        self._docs = [set(doc) for doc in tokenized_docs]

    def get_scores(self, query_tokens: list[str]) -> list[float]:
        q = set(query_tokens)
        return [float(len(doc & q)) for doc in self._docs]


class ProtocolRetrievalHardeningTests(unittest.TestCase):
    def test_protocol_scope_gates_named_title_on_intent_and_skips_attachments(self):
        chunks = _build_synthetic_corpus()
        p_index = build_protocol_index(chunks)

        # Non-protocol, inventory, safety, and dated-note queries mentioning a protocol title must NOT scope to it
        for q in (
            "Where are Cryopreservation Guide samples stored in the freezer?",
            "2026-01-10 Cryopreservation Guide meeting notes",
            "What are the COSHH hazards for Cryopreservation Guide?",
            "Who edited Cryopreservation Guide last week?",
            "Flow Cytometry General Protocols — Handbook.pdf",
        ):
            with self.subTest(q=q):
                self.assertIsNone(protocol_scope(q, chunks, p_index))

        # Explicit protocol or stock-solution intent naming a native page still scopes cleanly
        self.assertEqual(
            protocol_scope("Show me the protocol in Cryopreservation Guide", chunks, p_index),
            frozenset({"520"}),
        )
        self.assertEqual(
            protocol_scope("Check Tissue Culture Stock Solutions for TPA", chunks, p_index),
            frozenset({"510"}),
        )

    def test_concentration_stripping_zero_dead_keys_and_unicode_bm25_tokenizer(self):
        # Trailing %, % (w/v), pH parentheticals, and leading concentrations (1 M, 10x, 500 mM)
        cases = [
            ("Sodium azide, 10%", "sodiumazide"),
            ("SDS, 10% (w/v)", "sds"),
            ("1 M Tris-HCl (pH 8.0)", "trishcl"),
            ("10x PBS", "pbs"),
            ("500 mM EDTA", "edta"),
            ("3',5'-cAMP, 10 mM", "35camp"),
        ]
        for raw, expected_key in cases:
            with self.subTest(raw=raw):
                pairs = _clean_reagent_candidate(raw)
                keys = [k for k, _ in pairs]
                self.assertIn(expected_key, keys, pairs)

        # Zero dead keys: every indexed key from a punctuated heading is reachable via _extract_ordered_reagents
        md = sync.render_markdown(
            "Buffers & Solutions",
            "560",
            f"{WIKI_BASE}/pages/560",
            "## 3',5'-cAMP, 10 mM\n\nDissolve in water.\n\n## 1 M Tris-HCl (pH 8.0)\n\nAdjust pH with HCl.",
            protocol_scopes=("560",),
        )
        p_index = build_protocol_index(rag.parse_and_chunk_markdown(md))
        self.assertIn("35camp", _extract_ordered_reagents("Prepare 3',5'-cAMP working solution", p_index))
        self.assertIn("trishcl", _extract_ordered_reagents("Prepare Tris-HCl buffer", p_index))

        # BM25 tokenizer preserves Unicode chemical formulas, Greek letters, accents, dashes, and folds micro signs
        toks = rag.tokenize_for_bm25("Prepare 10 µM MgCl₂, 5 μL IFN-β, Café Acid, Reagent–X2")
        for expected in ("um", "mgcl2", "ul", "ifn-β", "ifn", "β", "ifnβ", "café", "reagent-x2", "reagentx2"):
            self.assertIn(expected, toks, toks)

    def test_solvent_backref_component_isolation_and_followup_guardrails(self):
        chunks = _build_synthetic_corpus()
        # Add Sodium azide, 10% to Tissue Culture Stock Solutions to verify "sodium butyrate" doesn't pull it
        chunks.extend(rag.parse_and_chunk_markdown(sync.render_markdown(
            "Tissue Culture Stock Solutions",
            "510",
            f"{WIKI_BASE}/spaces/TAG/pages/510/Tissue+Culture+Stock+Solutions",
            "## Sodium azide, 10%\n\nDissolve 1 g sodium azide in 10 mL water for 10% preservative stock.",
            parent_id="500",
            ancestor_ids=("500",),
            protocol_scopes=("510", "500"),
        )))
        p_index = build_protocol_index(chunks)
        self.assertIn("sodiumazide", p_index.reagent_keys)

        # 1. Back-reference query mentioning generic solvent/temperature (PBS, -20C) still pulls history reagents
        history = [
            rag.ChatMessage(role="user", content="Give me the protocol for cocktail stimulation"),
            rag.ChatMessage(
                role="assistant",
                content="### Cocktail Stimulation\nAdd Reagent-X2, Cortisol-H, and TPA to the cells.",
            ),
        ]
        ctx_backref = resolve_protocol_context(
            "How should I prepare those cocktail working solutions in PBS at -20C?",
            history,
            chunks,
            protocol_index=p_index,
        )
        self.assertEqual(ctx_backref.mode, "solution_prep")
        self.assertIn("reagentx2", ctx_backref.target_reagents)
        self.assertIn("tpa", ctx_backref.target_reagents)

        # 2. "sodium butyrate" must NOT promote "Sodium azide, 10%" via stray "sodium" token
        ctx_nab = resolve_protocol_context(
            "How do I prepare sodium butyrate working solution?", (), chunks, protocol_index=p_index
        )
        hits_nab = protocol_hits(
            ctx_nab.retrieval_query, chunks, [1.0] * len(chunks), [], 4, protocol_index=p_index, context=ctx_nab
        )
        hit_sections = [chunks[i]["section"] for i in hits_nab]
        self.assertTrue(any("Sodium butyrate" in s for s in hit_sections), hit_sections)
        self.assertFalse(any("Sodium azide" in s for s in hit_sections), hit_sections)

        # 3. Self-contained explanations and purchase queries after solution_prep do NOT stay trapped in follow-up mode
        prep_hist = [
            rag.ChatMessage(role="user", content="How do I prepare Reagent-X2 stock solution?"),
            rag.ChatMessage(role="assistant", content="Dissolve 5 mg Reagent-X2 in 1.25 mL DMSO."),
        ]
        for non_followup in (
            "Explain how Reagent-X2 inhibits its pathway",
            "Who ordered Reagent-X2 and what is the catalog number?",
        ):
            with self.subTest(non_followup=non_followup):
                ctx_nf = resolve_protocol_context(non_followup, prep_hist, chunks, protocol_index=p_index)
                self.assertIsNone(ctx_nf.mode)

    def test_coshh_ranks_first_and_combined_unscoped_reservations_leave_general_slots(self):
        chunks = _build_synthetic_corpus()
        bm25 = _StubBM25([rag.tokenize_for_bm25(c["text"]) for c in chunks])
        state = rag.IndexState(chunks, None, bm25)
        index = rag.HybridIndex()
        index._state = state

        # Explicit COSHH safety query about working solutions must rank COSHH #1 (not displaced by stock solutions)
        hits_coshh = asyncio.run(index.search("What are the COSHH safety precautions for working solutions?", top_k=4))
        self.assertIn("COSHH", hits_coshh[0]["title"])

        # Unscoped query triggering both inventory and protocol reservations still leaves room for general RRF
        chunks_mix = [
            *chunks,
            *rag.parse_and_chunk_markdown(sync.render_markdown(
                "General Lab Guidance",
                "950",
                f"{WIKI_BASE}/pages/950",
                "## Overview\n\nDetailed guidance on Reagent-X2 storage and protocol preparation workflow.",
            )),
        ]
        bm25_mix = _StubBM25([rag.tokenize_for_bm25(c["text"]) for c in chunks_mix])
        state_mix = rag.IndexState(chunks_mix, None, bm25_mix)
        index_mix = rag.HybridIndex()
        index_mix._state = state_mix
        hits_mix = asyncio.run(
            index_mix.search(
                "What protocol and freezer box are used for Reagent-X2 preparation workflow?",
                top_k=4,
            )
        )
        self.assertEqual(len(hits_mix), 4)
        self.assertTrue(any(h["title"] == "General Lab Guidance" for h in hits_mix), [h["title"] for h in hits_mix])

    def test_markdown_pipe_tables_alias_dedup_topic_switch_scope_release_and_chat_handoff(self):
        # 1. Markdown pipe table + bold lead-in with pipe + native page with em-dash title
        md_page1 = sync.render_markdown(
            "Lab — Buffers & Solutions",
            "570",
            f"{WIKI_BASE}/pages/570",
            "## Stock Table\n\n"
            "| Reagent | Stock | Storage |\n"
            "| --- | --- | --- |\n"
            "| Alpha-Comp (ALC) | 10 mM | -20C |\n"
            "| Beta-Comp (BTC) | 5 mg/mL | 4C |\n\n"
            "**Gamma-Comp**: 20 mM | Store at -20C",
            protocol_scopes=("570",),
        )
        md_page2 = sync.render_markdown(
            "Secondary Stock Solutions",
            "571",
            f"{WIKI_BASE}/pages/571",
            "## Delta-Comp, 50 mM\n\nDissolve Delta-Comp in DMSO.",
            protocol_scopes=("571",),
        )
        md_inv = sync.render_markdown(
            "Order Request & Purchased Items — Orders.xlsx",
            "attachment-899",
            f"{WIKI_BASE}/pages/800",
            "## Worksheet Sheet1\n\nRow 2 | A (Item): Delta-Comp | B (Vendor): VendorX",
            parent_id="800",
            scopes=("800",),
        )
        chunks = [
            *rag.parse_and_chunk_markdown(md_page1),
            *rag.parse_and_chunk_markdown(md_page2),
            *rag.parse_and_chunk_markdown(md_inv),
        ]
        p_index = build_protocol_index(chunks)
        for key in ("alphacomp", "alc", "betacomp", "btc", "gammacomp", "deltacomp"):
            self.assertIn(key, p_index.reagent_keys)

        # Native page with " — " in its title is NOT an attachment
        self.assertFalse(_is_attachment_chunk(chunks[0]))
        self.assertTrue(_is_attachment_chunk(chunks[-1]))

        # 2. Alias dedup keeps BOTH Alpha-Comp and Beta-Comp from the same table chunk,
        #    while deduplicating Alpha-Comp + ALC preferring shorter display ("ALC").
        hist_same_chunk = [
            rag.ChatMessage(role="user", content="Give me the stimulation protocol"),
            rag.ChatMessage(role="assistant", content="Use Alpha-Comp (ALC) together with Beta-Comp."),
        ]
        ctx_same = resolve_protocol_context(
            "How should I prepare those working solutions?", hist_same_chunk, chunks, protocol_index=p_index
        )
        self.assertEqual(len(ctx_same.target_reagents), 2, ctx_same.target_reagents)
        self.assertIn("alc", ctx_same.target_reagents)
        self.assertIn("betacomp", ctx_same.target_reagents)

        # 3. History walk stops across a non-protocol topic switch
        hist_switched = [
            rag.ChatMessage(role="user", content="Give me the stimulation protocol"),
            rag.ChatMessage(role="assistant", content="Use Alpha-Comp and Beta-Comp."),
            rag.ChatMessage(role="user", content="How do I export a notebook as PDF?"),
            rag.ChatMessage(role="assistant", content="Open settings and click Export PDF."),
        ]
        ctx_sw = resolve_protocol_context(
            "How should I prepare working solutions?", hist_switched, chunks, protocol_index=p_index
        )
        self.assertEqual(ctx_sw.target_reagents, ())

        # 4. Inherited single-page scope clears when follow-up names reagent from another stock page
        hist_scoped = [
            rag.ChatMessage(role="user", content=f"Check {WIKI_BASE}/pages/570 for Alpha-Comp"),
            rag.ChatMessage(role="assistant", content="Alpha-Comp is 10 mM."),
        ]
        ctx_cross = resolve_protocol_context("How about Delta-Comp?", hist_scoped, chunks, protocol_index=p_index)
        self.assertEqual(ctx_cross.mode, "solution_prep")
        self.assertIsNone(ctx_cross.scope)
        self.assertEqual(ctx_cross.target_reagents, ("deltacomp",))

        # 5. chat_response releases stale inventory scope for SOLUTION_PREP_ACTION + grounded reagent ("resuspend Delta-Comp")
        bm25 = _StubBM25([rag.tokenize_for_bm25(c["text"]) for c in chunks])
        state = rag.IndexState(chunks, None, bm25)
        inv_hist = [
            rag.ChatMessage(role="user", content="Find Delta-Comp in Order Request & Purchased Items"),
            rag.ChatMessage(role="assistant", content="Delta-Comp was ordered from VendorX."),
        ]

        async def run_resuspend():
            async def fake_model(messages, **options):
                yield "OK"

            with patch.object(rag.rag_index, "_state", state), patch.object(rag, "stream_ollama", fake_model):
                response = await rag.chat(
                    rag.ChatRequest(query="How do I resuspend Delta-Comp?", history=inv_hist, top_k=2)
                )
                events = [
                    json.loads(part.removeprefix("data: "))
                    async for part in response.body_iterator
                    if part.startswith("data: ")
                ]
                return events[0]

        ev_res = asyncio.run(run_resuspend())
        self.assertEqual(ev_res["sources"][0]["title"], "Secondary Stock Solutions")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
