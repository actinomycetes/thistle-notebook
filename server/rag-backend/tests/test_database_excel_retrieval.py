"""Synthetic tests for Plasmid & Cell Database Excel-first retrieval, catalog lookups, and attachment links."""

from __future__ import annotations

import asyncio
from contextlib import ExitStack
import json
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch

try:
    import httpx
except ImportError:  # pragma: no cover - optional dependency in minimal test environments
    httpx = None

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import rag_server as rag
import sync_wiki as sync

try:
    import wiki_owner
except ImportError:  # pragma: no cover - optional dependency when httpx is absent
    wiki_owner = None

from wiki_inventory import (
    BatchRows,
    ITEM_ID,
    has_explicit_workbook_request,
    inventory_hits,
    inventory_scope,
    is_catalog_lookup,
    resolve_inventory_context,
    workbook_scope,
)


WIKI_BASE = "https://example.invalid/wiki"


def _build_database_corpus():
    chunks: list[dict[str, str]] = []

    # Ordinary non-inventory home ancestor (100)
    chunks.extend(rag.parse_and_chunk_markdown(sync.render_markdown(
        "Office Home",
        "100",
        f"{WIKI_BASE}/pages/100",
        "Lab wiki landing page and announcements.",
    )))
    chunks.extend(rag.parse_and_chunk_markdown(sync.render_markdown(
        "Office Home — Notes.xlsx",
        "attachment-101",
        f"{WIKI_BASE}/pages/viewpage.action?pageId=100&preview=%2F100%2F101%2FNotes.xlsx",
        "## Worksheet Summary\n\nRow 2 | A (Topic): Schedule | B (Owner): Admin",
        parent_id="100",
        ancestor_ids=("100",),
    )))

    # Plasmid Database (500) + Excel workbook + PDF map
    chunks.extend(rag.parse_and_chunk_markdown(sync.render_markdown(
        "Plasmid Database",
        "500",
        f"{WIKI_BASE}/spaces/TAG/pages/500/Plasmid+Database",
        "Master catalog of lab plasmids and bacterial glycerol stocks.",
        parent_id="100",
        scopes=("500",),
        ancestor_ids=("100",),
    )))
    chunks.extend(rag.parse_and_chunk_markdown(sync.render_markdown(
        "Plasmid Database — Plasmid_Bacteria_Catalog.xlsx",
        "attachment-501",
        f"{WIKI_BASE}/pages/viewpage.action?pageId=500&preview=%2F500%2F501%2FPlasmid_Bacteria_Catalog.xlsx",
        "## Worksheet Plasmids\n\n"
        "Row 2 | A (Plasmid ID): pLV-701 | B (Name): pLV-GFP-Reporter | C (Resistance): Ampicillin | "
        "D (Bacterial strain): Stbl3 | E (Backbone): pLenti | F (Box): Box 4\n"
        "Row 3 | A (Plasmid ID): pTT-802 | B (Name): pTT-Luc-Control | C (Resistance): Kanamycin | "
        "D (Bacterial strain): DH5a | E (Backbone): pUC19 | F (Box): Box 7\n"
        "Row 4 | A (No.): 42 | B (Document format): PDF",
        parent_id="500",
        scopes=("500",),
        ancestor_ids=("100", "500"),
    )))
    chunks.extend(rag.parse_and_chunk_markdown(sync.render_markdown(
        "Plasmid Database — Cloning_Notes.pdf",
        "attachment-502",
        f"{WIKI_BASE}/pages/viewpage.action?pageId=500&preview=%2F500%2F502%2FCloning_Notes.pdf",
        "## Page 1\n\nBackground notes mentioning pLV-701 pLV-701 pLV-701 cloning strategy and troubleshooting.",
        parent_id="500",
        scopes=("500",),
        ancestor_ids=("100", "500"),
    )))

    # Cell Database (700) + master Excel sheet (with multiple chunks) + heavy research PDFs
    chunks.extend(rag.parse_and_chunk_markdown(sync.render_markdown(
        "Cell Database",
        "700",
        f"{WIKI_BASE}/spaces/TAG/pages/700/Cell+Database",
        "Master catalog of lab cell lines and liquid nitrogen stocks.",
        parent_id="100",
        scopes=("700",),
        ancestor_ids=("100",),
    )))
    chunks.extend(rag.parse_and_chunk_markdown(sync.render_markdown(
        "Cell Database — Lab Cell List.xlsx",
        "attachment-701",
        f"{WIKI_BASE}/pages/viewpage.action?pageId=700&preview=%2F700%2F701%2FLab+Cell+List.xlsx",
        "## Worksheet Line_A\n\n"
        "Row 2 | A (Cell #): C9101 | B (Cell Line): Line-A7 | C (Medium): RPMI1640 10% FBS | "
        "D (Notes): Transduced with pLV-701 in pilot test | E (Stored locations): RZ4-L02-11\n\n"
        "## Worksheet Line_A_Derivatives_1\n\n"
        "Row 10 | A (Cell #): C9110 | B (Cell Line): Line-A7_KO1 | C (Description): Line-A7 knockout clone 1\n\n"
        "## Worksheet Line_A_Derivatives_2\n\n"
        "Row 11 | A (Cell #): C9111 | B (Cell Line): Line-A7_KO2 | C (Description): Line-A7 knockout clone 2\n\n"
        "## Worksheet Line_B\n\n"
        "Row 20 | A (Cell #): C9202 | B (Cell Line): Line-B9 | C (Medium): DMEM 10% FBS | "
        "D (Stored locations): RZ4-L03-22",
        parent_id="700",
        scopes=("700",),
        ancestor_ids=("100", "700"),
    )))
    for page_num in range(1, 7):
        chunks.extend(rag.parse_and_chunk_markdown(sync.render_markdown(
            "Cell Database — Propagation_of_Line-A7.pdf",
            f"attachment-71{page_num}",
            f"{WIKI_BASE}/pages/viewpage.action?pageId=700&preview=%2F700%2F71{page_num}%2FPropagation_of_Line-A7.pdf",
            f"## Page {page_num}\n\nDetailed study of Line-A7 cells: Line-A7 Line-A7 Line-A7 propagation protocol and passage kinetics.",
            parent_id="700",
            scopes=("700",),
            ancestor_ids=("100", "700"),
        )))

    # Order Request & Purchased Items (800) mentioning pLV-701
    chunks.extend(rag.parse_and_chunk_markdown(sync.render_markdown(
        "Order Request & Purchased Items — ShoppingList.xlsx",
        "attachment-801",
        f"{WIKI_BASE}/pages/viewpage.action?pageId=800&preview=%2F800%2F801%2FShoppingList.xlsx",
        "## Worksheet 2026-Nov\n\nRow 2 | A (Item): pLV-701 | B (Notes): Ordered primer set for pLV-701",
        parent_id="800",
        scopes=("800",),
        ancestor_ids=("100", "800"),
    )))

    # Unrelated topic-switch target
    chunks.extend(rag.parse_and_chunk_markdown(sync.render_markdown(
        "Notebook Export Guide",
        "900",
        f"{WIKI_BASE}/pages/900",
        "## Overview\n\nHow to export a notebook as PDF without any attachments.",
    )))

    return chunks


@unittest.skipUnless(rag.BM25Okapi is not None, "rank_bm25 not installed")
class DatabaseExcelRetrievalTests(unittest.TestCase):
    def test_excel_sheets_outrank_attached_pdfs_and_respect_domain(self):
        chunks = _build_database_corpus()
        state = rag.IndexState(chunks, None, rag.BM25Okapi([rag.tokenize_for_bm25(c["text"]) for c in chunks]))
        index = rag.HybridIndex()
        index._state = state

        # Verify expanded plasmid/bacteria/cell Excel headers are cached in inventory_entities
        for key in ("plv701", "plvgfpreporter", "stbl3", "plenti", "ptt802", "dh5a", "linea7", "lineb9"):
            self.assertIn(key, state.inventory_entities)
        self.assertNotIn("pdf", state.inventory_entities)
        self.assertNotIn("42", state.inventory_entities)

        # 1. Cell catalog query without "database"/"stored"/"freezer" still prioritizes Lab Cell List.xlsx over 6 PDF pages
        hits_cell = asyncio.run(index.search("Do we have Line-A7 cells?", top_k=4))
        self.assertEqual(hits_cell[0]["title"], "Cell Database — Lab Cell List.xlsx")
        self.assertEqual(hits_cell[0]["section"], "Worksheet Line_A")

        # 2. Plasmid catalog query prioritizes Plasmid_Bacteria_Catalog.xlsx over Cell Database, PDFs, and ShoppingList
        for q in (
            "Do we have plasmid pLV-701?",
            "What antibiotic resistance does plasmid pLV-701 have?",
            "Which bacterial strain carries plasmid pTT-802?",
        ):
            with self.subTest(q=q):
                hits_p = asyncio.run(index.search(q, top_k=3))
                self.assertEqual(hits_p[0]["title"], "Plasmid Database — Plasmid_Bacteria_Catalog.xlsx")

        # 3. Multi-entity cell query uses round-robin coverage so BOTH Line-A7 and Line-B9 are retrieved
        hits_multi = asyncio.run(index.search("Do we have Line-A7 and Line-B9 cell lines?", top_k=4))
        sections = [h["section"] for h in hits_multi if h["title"] == "Cell Database — Lab Cell List.xlsx"]
        self.assertIn("Worksheet Line_A", sections)
        self.assertIn("Worksheet Line_B", sections)

    def test_attachment_download_urls_and_named_spreadsheets_scope_strictly(self):
        chunks = _build_database_corpus()
        state = rag.IndexState(chunks, None, rag.BM25Okapi([rag.tokenize_for_bm25(c["text"]) for c in chunks]))
        index = rag.HybridIndex()
        index._state = state

        # 1. Direct Confluence /download/attachments/<pageId>/<filename>?api=v2 URL scopes strictly to that Excel file
        cell_dl = f"{WIKI_BASE}/download/attachments/700/Lab%20Cell%20List.xlsx?api=v2"
        self.assertEqual(inventory_scope(f"Summarize {cell_dl}", chunks), {"attachment-701"})
        hits_dl = asyncio.run(index.search(f"Summarize {cell_dl}", top_k=2))
        self.assertTrue(hits_dl)
        self.assertEqual(hits_dl[0]["title"], "Cell Database — Lab Cell List.xlsx")

        plasmid_dl = f"{WIKI_BASE}/download/attachments/500/Plasmid_Bacteria_Catalog.xlsx?api=v2"
        self.assertEqual(inventory_scope(f"Check {plasmid_dl} for pTT-802", chunks), {"attachment-501"})
        hits_pdl = asyncio.run(index.search(f"Check {plasmid_dl} for pTT-802", top_k=2))
        self.assertEqual(hits_pdl[0]["title"], "Plasmid Database — Plasmid_Bacteria_Catalog.xlsx")

        # 2. Naming the Excel filename directly in prose also scopes to that spreadsheet attachment
        self.assertEqual(
            inventory_scope("Check Plasmid_Bacteria_Catalog.xlsx for pTT-802", chunks),
            {"attachment-501"},
        )
        self.assertEqual(
            inventory_scope("Check Lab Cell List.xlsx for Line-B9", chunks),
            {"attachment-701"},
        )

        # 3. Unresolved, cross-origin, wrong-page, or non-inventory download links NEVER fall back
        for bad_url in (
            f"{WIKI_BASE}/download/attachments/700/Missing.xlsx?api=v2",
            f"{WIKI_BASE}/download/attachments/999/Lab%20Cell%20List.xlsx?api=v2",
            "https://other.invalid/wiki/download/attachments/700/Lab%20Cell%20List.xlsx?api=v2",
            f"{WIKI_BASE}/download/attachments/100/Notes.xlsx?api=v2",
        ):
            with self.subTest(bad_url=bad_url):
                self.assertEqual(inventory_scope(f"Check {bad_url}", chunks), set())
                self.assertEqual(inventory_hits(f"Check {bad_url}", chunks, [1.0] * len(chunks), 4), [])

        # 4. Ordinary non-inventory ancestor link (Office Home 100) must NOT resolve to Cell/Plasmid Database
        self.assertEqual(inventory_scope(f"Summarize {WIKI_BASE}/pages/100", chunks), set())

    def test_explicit_download_url_requires_actual_parent_and_empty_unresolved_results(self):
        """Missing download links return empty search/chat source lists, and download URLs match only the actual parent page."""
        chunks = [
            *rag.parse_and_chunk_markdown(sync.render_markdown(
                "Office Home",
                "100",
                f"{WIKI_BASE}/pages/100",
                "General office landing page and shared calendar.",
            )),
            *rag.parse_and_chunk_markdown(sync.render_markdown(
                "Office Home — Budget.xlsx",
                "attachment-102",
                f"{WIKI_BASE}/pages/viewpage.action?pageId=100&preview=%2F100%2F102%2FBudget.xlsx",
                "## Worksheet Office_Budgeting\n\nRow 2 | A (Category): Office budgeting | B (Quarter): Q1 | C (Amount): 12000",
                parent_id="100",
                ancestor_ids=("100",),
            )),
            *rag.parse_and_chunk_markdown(sync.render_markdown(
                "Parts Database",
                "500",
                f"{WIKI_BASE}/pages/500",
                "Parent parts inventory index.",
                parent_id="100",
                scopes=("500",),
                ancestor_ids=("100",),
            )),
            *rag.parse_and_chunk_markdown(sync.render_markdown(
                "Printer Records",
                "510",
                f"{WIKI_BASE}/pages/510",
                "Printer spare parts subpage.",
                parent_id="500",
                scopes=("500",),
                ancestor_ids=("100", "500"),
            )),
            *rag.parse_and_chunk_markdown(sync.render_markdown(
                "Printer Records — Parts.xlsx",
                "attachment-510",
                f"{WIKI_BASE}/pages/viewpage.action?pageId=510&preview=%2F510%2F510%2FParts.xlsx",
                "## Worksheet Printer_Parts\n\nRow 2 | A (ID): P101 | B (Name): ThermalHead",
                parent_id="510",
                scopes=("500",),
                ancestor_ids=("100", "500", "510"),
            )),
            *rag.parse_and_chunk_markdown(sync.render_markdown(
                "Scanner Records",
                "520",
                f"{WIKI_BASE}/pages/520",
                "Scanner spare parts subpage.",
                parent_id="500",
                scopes=("500",),
                ancestor_ids=("100", "500"),
            )),
            *rag.parse_and_chunk_markdown(sync.render_markdown(
                "Scanner Records — Parts.xlsx",
                "attachment-520",
                f"{WIKI_BASE}/pages/viewpage.action?pageId=520&preview=%2F520%2F520%2FParts.xlsx",
                "## Worksheet Scanner_Parts\n\nRow 2 | A (ID): S202 | B (Name): GlassPlaten",
                parent_id="520",
                scopes=("500",),
                ancestor_ids=("100", "500", "520"),
            )),
            *rag.parse_and_chunk_markdown(sync.render_markdown(
                "Warehouse — Spare Parts.xlsx",
                "attachment-530",
                f"{WIKI_BASE}/pages/viewpage.action?pageId=530&preview=%2F530%2F530%2FSpare+Parts.xlsx",
                "## Worksheet Spares\n\nRow 2 | A (ID): W303 | B (Name): DriveBelt",
                parent_id="530",
                scopes=("500",),
                ancestor_ids=("100", "500", "530"),
            )),
        ]
        state = rag.IndexState(chunks, None, rag.BM25Okapi([rag.tokenize_for_bm25(c["text"]) for c in chunks]))
        index = rag.HybridIndex()
        index._state = state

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

        # 1. Missing explicit workbook returns completely empty sources on both search (default top_k=8) and /api/chat
        missing_q = f"Summarize {WIKI_BASE}/download/attachments/510/Missing.xlsx"
        self.assertEqual(inventory_scope(missing_q, chunks), set())
        self.assertEqual(asyncio.run(index.search(missing_q)), [])
        self.assertEqual(asyncio.run(run_chat_default(missing_q))["sources"], [])

        # 2. Ancestor page ID (500) in download URL must NOT resolve to child page's (510) workbook
        wrong_parent_q = f"Summarize {WIKI_BASE}/download/attachments/500/Parts.xlsx"
        self.assertEqual(inventory_scope(wrong_parent_q, chunks), set())
        self.assertEqual(asyncio.run(index.search(wrong_parent_q)), [])
        self.assertEqual(asyncio.run(run_chat_default(wrong_parent_q))["sources"], [])

        # 3. Actual parent page URLs resolve strictly to the intended sibling workbook (no Office Home padding)
        for pid, expected_title in (
            ("510", "Printer Records — Parts.xlsx"),
            ("520", "Scanner Records — Parts.xlsx"),
        ):
            with self.subTest(parent_id=pid):
                q = f"Summarize {WIKI_BASE}/download/attachments/{pid}/Parts.xlsx"
                self.assertEqual(inventory_scope(q, chunks), {f"attachment-{pid}"})
                hits = asyncio.run(index.search(q))
                self.assertEqual([h["title"] for h in hits], [expected_title])
                ev = asyncio.run(run_chat_default(q))
                self.assertEqual([s["title"] for s in ev["sources"]], [expected_title])

        # 4. Bare missing workbook name (alone, with punctuation, prefixed stem, or paired with valid workbook)
        for missing_bare in (
            "Summarize Missing.xlsx",
            "Summarize Missing.xlsx.",
            "Summarize MyParts.xlsx",
            "Summarize Parts.xlsx and Missing.xlsx",
        ):
            with self.subTest(missing_bare=missing_bare):
                self.assertEqual(inventory_scope(missing_bare, chunks), set())
                self.assertEqual(asyncio.run(index.search(missing_bare)), [])
                self.assertEqual(asyncio.run(run_chat_default(missing_bare))["sources"], [])

        # 5. Bare valid workbook name (with or without terminal punctuation) selects only matching workbook(s)
        for bare_q in ("Summarize Parts.xlsx", "Summarize Parts.xlsx.", "Can you summarize Parts.xlsx?"):
            with self.subTest(bare_q=bare_q):
                bare_hits = asyncio.run(index.search(bare_q))
                self.assertEqual(
                    {h["title"] for h in bare_hits},
                    {"Printer Records — Parts.xlsx", "Scanner Records — Parts.xlsx"},
                )
                bare_chat = asyncio.run(run_chat_default(bare_q))
                self.assertEqual(
                    {s["title"] for s in bare_chat["sources"]},
                    {"Printer Records — Parts.xlsx", "Scanner Records — Parts.xlsx"},
                )

        # 6. Non-inventory indexed workbook (Budget.xlsx under Office Home) resolves for both unscoped and explicit requests
        hits_budget_unscoped = asyncio.run(index.search("Office budgeting"))
        self.assertTrue(any(h["title"] == "Office Home — Budget.xlsx" for h in hits_budget_unscoped), hits_budget_unscoped)

        for budget_q in (
            "Summarize Budget.xlsx",
            "Summarize Budget.xlsx.",
            f"Summarize {WIKI_BASE}/download/attachments/100/Budget.xlsx",
        ):
            with self.subTest(budget_q=budget_q):
                hits_b = asyncio.run(index.search(budget_q))
                self.assertEqual([h["title"] for h in hits_b], ["Office Home — Budget.xlsx"])
                ev_b = asyncio.run(run_chat_default(budget_q))
                self.assertEqual([s["title"] for s in ev_b["sources"]], ["Office Home — Budget.xlsx"])

        # 7. Mixed download URL + bare workbook filename resolves BOTH workbooks (and fails closed if either is invalid)
        mixed_valid_q = (
            f"Compare {WIKI_BASE}/download/attachments/510/Parts.xlsx?api=v2 and Budget.xlsx"
        )
        self.assertEqual(workbook_scope(mixed_valid_q, chunks), {"attachment-510", "attachment-102"})
        mixed_hits = asyncio.run(index.search(mixed_valid_q))
        self.assertEqual(
            {h["title"] for h in mixed_hits},
            {"Printer Records — Parts.xlsx", "Office Home — Budget.xlsx"},
        )
        mixed_chat = asyncio.run(run_chat_default(mixed_valid_q))
        self.assertEqual(
            {s["title"] for s in mixed_chat["sources"]},
            {"Printer Records — Parts.xlsx", "Office Home — Budget.xlsx"},
        )

        for mixed_invalid_q in (
            f"Compare {WIKI_BASE}/download/attachments/510/Parts.xlsx?api=v2 and Missing.xlsx",
            f"Compare {WIKI_BASE}/download/attachments/500/Parts.xlsx?api=v2 and Budget.xlsx",
            f"Compare {WIKI_BASE}/download/attachments/510/Parts.xlsx/extra and Budget.xlsx",
        ):
            with self.subTest(mixed_invalid_q=mixed_invalid_q):
                self.assertEqual(workbook_scope(mixed_invalid_q, chunks), set())
                self.assertEqual(asyncio.run(index.search(mixed_invalid_q)), [])
                self.assertEqual(asyncio.run(run_chat_default(mixed_invalid_q))["sources"], [])

        # 8. Quoted & unquoted exact multi-word filenames: never silently drop a missing leading word
        for exact_longer_q in (
            'Summarize "Spare Parts.xlsx".',
            "Summarize 'Spare Parts.xlsx'.",
            "Summarize `Spare Parts.xlsx`.",
            "Summarize Spare Parts.xlsx.",
            "Can you summarize Spare Parts.xlsx?",
        ):
            with self.subTest(exact_longer_q=exact_longer_q):
                self.assertEqual(workbook_scope(exact_longer_q, chunks), {"attachment-530"})
                long_hits = asyncio.run(index.search(exact_longer_q))
                self.assertEqual([h["title"] for h in long_hits], ["Warehouse — Spare Parts.xlsx"])
                long_chat = asyncio.run(run_chat_default(exact_longer_q))
                self.assertEqual([s["title"] for s in long_chat["sources"]], ["Warehouse — Spare Parts.xlsx"])

        for missing_longer_q in (
            'Summarize "Lost Parts.xlsx".',
            "Summarize 'Lost Parts.xlsx'.",
            "Summarize `Lost Parts.xlsx`.",
            "Summarize Lost Parts.xlsx.",
            "Can you summarize Lost Parts.xlsx?",
            "Compare Spare Parts.xlsx and Lost Parts.xlsx.",
            'Compare "Spare Parts.xlsx" and "Lost Parts.xlsx".',
        ):
            with self.subTest(missing_longer_q=missing_longer_q):
                self.assertEqual(workbook_scope(missing_longer_q, chunks), set())
                self.assertEqual(asyncio.run(index.search(missing_longer_q)), [])
                self.assertEqual(asyncio.run(run_chat_default(missing_longer_q))["sources"], [])

        # Short-name controls (quoted and unquoted) return only Parts.xlsx (not Spare Parts.xlsx)
        for short_control_q in ('Summarize "Parts.xlsx".', "Summarize Parts.xlsx."):
            with self.subTest(short_control_q=short_control_q):
                self.assertEqual(workbook_scope(short_control_q, chunks), {"attachment-510", "attachment-520"})
                short_hits = asyncio.run(index.search(short_control_q))
                self.assertEqual(
                    {h["title"] for h in short_hits},
                    {"Printer Records — Parts.xlsx", "Scanner Records — Parts.xlsx"},
                )
                short_chat = asyncio.run(run_chat_default(short_control_q))
                self.assertEqual(
                    {s["title"] for s in short_chat["sources"]},
                    {"Printer Records — Parts.xlsx", "Scanner Records — Parts.xlsx"},
                )

        # Mixed download URL + quoted longer name returns both exact targets
        mixed_quoted_q = (
            f'Compare {WIKI_BASE}/download/attachments/510/Parts.xlsx?api=v2 and "Spare Parts.xlsx".'
        )
        self.assertEqual(workbook_scope(mixed_quoted_q, chunks), {"attachment-510", "attachment-530"})
        mq_hits = asyncio.run(index.search(mixed_quoted_q))
        self.assertEqual(
            {h["title"] for h in mq_hits},
            {"Printer Records — Parts.xlsx", "Warehouse — Spare Parts.xlsx"},
        )
        mq_chat = asyncio.run(run_chat_default(mixed_quoted_q))
        self.assertEqual(
            {s["title"] for s in mq_chat["sources"]},
            {"Printer Records — Parts.xlsx", "Warehouse — Spare Parts.xlsx"},
        )

        # 9. Ordinary unscoped searches still find Office Home normally
        hits_home = asyncio.run(index.search("shared calendar"))
        self.assertTrue(any(h["title"] == "Office Home" for h in hits_home), hits_home)

    def test_unquoted_filename_with_framing_words_requires_exact_target(self):
        """Interior words like 'Inventory' or 'Database' inside a requested filename must not split the target."""
        base_chunks = [
            *rag.parse_and_chunk_markdown(sync.render_markdown(
                "Office",
                "100",
                f"{WIKI_BASE}/pages/100",
                "General office landing page and annual calendar.",
            )),
            *rag.parse_and_chunk_markdown(sync.render_markdown(
                "Office — Report.xlsx",
                "attachment-101",
                f"{WIKI_BASE}/pages/viewpage.action?pageId=100&preview=%2F100%2F101%2FReport.xlsx",
                "## Worksheet Summary\n\nRow 2 | A (Topic): Office | B (Total): 100",
                parent_id="100",
                ancestor_ids=("100",),
            )),
        ]
        long_chunks = [
            *base_chunks,
            *rag.parse_and_chunk_markdown(sync.render_markdown(
                "Finance — Annual Inventory Report.xlsx",
                "attachment-202",
                f"{WIKI_BASE}/pages/viewpage.action?pageId=200&preview=%2F200%2F202%2FAnnual+Inventory+Report.xlsx",
                "## Worksheet Inventory\n\nRow 2 | A (Year): FY26 | B (Total): 9000",
                parent_id="200",
                ancestor_ids=("100", "200"),
            )),
        ]

        def make_index(corpus):
            st = rag.IndexState(corpus, None, rag.BM25Okapi([rag.tokenize_for_bm25(c["text"]) for c in corpus]))
            idx = rag.HybridIndex()
            idx._state = st
            return idx, st

        async def run_chat(st, query: str):
            async def fake_model(messages, **options):
                yield "OK"

            with patch.object(rag.rag_index, "_state", st), patch.object(rag, "stream_ollama", fake_model):
                response = await rag.chat(rag.ChatRequest(query=query))
                events = [
                    json.loads(part.removeprefix("data: "))
                    async for part in response.body_iterator
                    if part.startswith("data: ")
                ]
                return events[0]

        # 1. Only Report.xlsx indexed: missing longer names containing framing words must return zero sources
        idx_short, st_short = make_index(base_chunks)
        for missing_long_q in (
            "Summarize Annual Inventory Report.xlsx.",
            "Can you summarize Annual Inventory Report.xlsx?",
            "What is in Annual Inventory Report.xlsx?",
            "Summarize Inventory Report.xlsx.",
            "Summarize Database Report.xlsx.",
            "Summarize File Report.xlsx.",
            "Summarize Summary of Report.xlsx.",
        ):
            with self.subTest(missing_long_q=missing_long_q):
                self.assertEqual(workbook_scope(missing_long_q, base_chunks), set())
                self.assertEqual(asyncio.run(idx_short.search(missing_long_q)), [])
                self.assertEqual(asyncio.run(run_chat(st_short, missing_long_q))["sources"], [])

        # Short-name control returns only Office — Report.xlsx
        for short_q in ("Summarize Report.xlsx.", "Summarize the workbook Report.xlsx."):
            with self.subTest(short_q=short_q):
                self.assertEqual(workbook_scope(short_q, base_chunks), {"attachment-101"})
                self.assertEqual([h["title"] for h in asyncio.run(idx_short.search(short_q))], ["Office — Report.xlsx"])
                self.assertEqual(
                    [s["title"] for s in asyncio.run(run_chat(st_short, short_q))["sources"]],
                    ["Office — Report.xlsx"],
                )

        # 2. Both Report.xlsx and Annual Inventory Report.xlsx indexed: each resolves strictly to its exact counterpart
        idx_both, st_both = make_index(long_chunks)
        for exact_long_q in (
            "Summarize Annual Inventory Report.xlsx.",
            "Can you summarize Annual Inventory Report.xlsx?",
            "What is in Annual Inventory Report.xlsx?",
        ):
            with self.subTest(exact_long_q=exact_long_q):
                self.assertEqual(workbook_scope(exact_long_q, long_chunks), {"attachment-202"})
                self.assertEqual(
                    [h["title"] for h in asyncio.run(idx_both.search(exact_long_q))],
                    ["Finance — Annual Inventory Report.xlsx"],
                )
                self.assertEqual(
                    [s["title"] for s in asyncio.run(run_chat(st_both, exact_long_q))["sources"]],
                    ["Finance — Annual Inventory Report.xlsx"],
                )

        self.assertEqual(
            [h["title"] for h in asyncio.run(idx_both.search("Summarize Report.xlsx."))],
            ["Office — Report.xlsx"],
        )
        self.assertEqual(
            [s["title"] for s in asyncio.run(run_chat(st_both, "Summarize Report.xlsx."))["sources"]],
            ["Office — Report.xlsx"],
        )
        self.assertEqual(asyncio.run(idx_both.search("Summarize Quarterly Inventory Report.xlsx.")), [])
        self.assertEqual(
            asyncio.run(run_chat(st_both, "Summarize Quarterly Inventory Report.xlsx."))["sources"],
            [],
        )

        # 3. Table-driven internal filename punctuation cases sharing the same indexed suffix (`Report.xlsx`):
        #    every punctuation mark (period+space, comma, semicolon, colon, exclamation, parens, brackets)
        #    resolves strictly to the exact filename when present and returns [] when absent.
        punct_cases = [
            ("attachment-102", "Inventory, Report.xlsx", "Missing, Report.xlsx"),
            ("attachment-103", "Dept. Report.xlsx", "Jan. Report.xlsx"),
            ("attachment-104", "Q1; Report.xlsx", "Q2; Report.xlsx"),
            ("attachment-105", "Q1: Report.xlsx", "Q2: Report.xlsx"),
            ("attachment-106", "Draft! Report.xlsx", "Final! Report.xlsx"),
            ("attachment-107", "Report (v2).xlsx", "Missing (v2).xlsx"),
            ("attachment-108", "Report [2026].xlsx", "Missing [2026].xlsx"),
        ]
        punct_chunks = [
            *base_chunks,
            *(
                chunk
                for att_id, fname, _ in punct_cases
                for chunk in rag.parse_and_chunk_markdown(sync.render_markdown(
                    f"Office — {fname}",
                    att_id,
                    f"{WIKI_BASE}/pages/viewpage.action?pageId=100&preview=%2F100%2F{att_id.removeprefix('attachment-')}%2F{fname}",
                    f"## Worksheet {att_id}\n\nRow 2 | A (File): {fname} | B (Total): 250",
                    parent_id="100",
                    ancestor_ids=("100",),
                ))
            ),
        ]
        idx_punct, st_punct = make_index(punct_chunks)

        for att_id, existing_name, missing_name in punct_cases:
            expected_title = f"Office — {existing_name}"
            for hit_q in (
                f"Summarize {existing_name}.",
                f'Summarize "{existing_name}".',
                f"Can you summarize {existing_name}?",
                f"What is in {existing_name}?",
                f"Hello. Summarize {existing_name}.",
            ):
                with self.subTest(hit_q=hit_q):
                    self.assertEqual(workbook_scope(hit_q, punct_chunks), {att_id})
                    self.assertEqual(
                        [h["title"] for h in asyncio.run(idx_punct.search(hit_q))],
                        [expected_title],
                    )
                    self.assertEqual(
                        [s["title"] for s in asyncio.run(run_chat(st_punct, hit_q))["sources"]],
                        [expected_title],
                    )
            for miss_q in (
                f"Summarize {missing_name}.",
                f'Summarize "{missing_name}".',
                f"Can you summarize {missing_name}?",
                f"What is in {missing_name}?",
                f"Compare Report.xlsx and {missing_name}.",
            ):
                with self.subTest(miss_q=miss_q):
                    self.assertEqual(workbook_scope(miss_q, punct_chunks), set())
                    self.assertEqual(asyncio.run(idx_punct.search(miss_q)), [])
                    self.assertEqual(asyncio.run(run_chat(st_punct, miss_q))["sources"], [])

        # Short-name & multi-sentence preamble controls (first sentence has a verb/auxiliary,
        # second sentence introduces an independent command targeting Report.xlsx or Dept. Report.xlsx)
        for multi_sent_q, expected_id, expected_title in (
            ("Summarize Report.xlsx.", "attachment-101", "Office — Report.xlsx"),
            ("Hello. Summarize Report.xlsx.", "attachment-101", "Office — Report.xlsx"),
            ("I have a question. Summarize Report.xlsx.", "attachment-101", "Office — Report.xlsx"),
            ("Summarize the totals. Use Report.xlsx.", "attachment-101", "Office — Report.xlsx"),
            ("I have a question. Summarize Dept. Report.xlsx.", "attachment-103", "Office — Dept. Report.xlsx"),
            ("Summarize the totals. Use Dept. Report.xlsx.", "attachment-103", "Office — Dept. Report.xlsx"),
        ):
            with self.subTest(multi_sent_q=multi_sent_q):
                self.assertEqual(workbook_scope(multi_sent_q, punct_chunks), {expected_id})
                self.assertEqual(
                    [h["title"] for h in asyncio.run(idx_punct.search(multi_sent_q))],
                    [expected_title],
                )
                self.assertEqual(
                    [s["title"] for s in asyncio.run(run_chat(st_punct, multi_sent_q))["sources"]],
                    [expected_title],
                )

        # Multi-sentence preamble with a missing abbreviated filename must STILL fail closed
        for multi_miss_q in (
            "I have a question. Summarize Jan. Report.xlsx.",
            "Summarize the totals. Use Jan. Report.xlsx.",
        ):
            with self.subTest(multi_miss_q=multi_miss_q):
                self.assertEqual(workbook_scope(multi_miss_q, punct_chunks), set())
                self.assertEqual(asyncio.run(idx_punct.search(multi_miss_q)), [])
                self.assertEqual(asyncio.run(run_chat(st_punct, multi_miss_q))["sources"], [])

        # Comma-separated list of two workbooks where the second also contains internal punctuation
        for compare_q, expected_ids, expected_titles in (
            (
                "Compare Report.xlsx, Inventory, Report.xlsx.",
                {"attachment-101", "attachment-102"},
                {"Office — Report.xlsx", "Office — Inventory, Report.xlsx"},
            ),
            (
                "Compare Report.xlsx and Dept. Report.xlsx.",
                {"attachment-101", "attachment-103"},
                {"Office — Report.xlsx", "Office — Dept. Report.xlsx"},
            ),
        ):
            with self.subTest(compare_q=compare_q):
                self.assertEqual(workbook_scope(compare_q, punct_chunks), expected_ids)
                self.assertEqual({h["title"] for h in asyncio.run(idx_punct.search(compare_q))}, expected_titles)
                self.assertEqual(
                    {s["title"] for s in asyncio.run(run_chat(st_punct, compare_q))["sources"]},
                    expected_titles,
                )

    @unittest.skipUnless(httpx is not None and wiki_owner is not None, "httpx not installed")
    def test_owner_chat_exhaustive_explicit_workbook_search(self):
        origin = wiki_owner.WIKI_ORIGIN
        chunks = [
            *rag.parse_and_chunk_markdown(sync.render_markdown(
                "Office Home — Budget.xlsx",
                "attachment-202",
                f"{origin}/attachment/202",
                "## Worksheet FY26\n\nRow 2 | A (Item): RestrictedOfficeCost | B (Amount): 9999",
                parent_id="100",
                attachment_version=2,
            )),
            *rag.parse_and_chunk_markdown(sync.render_markdown(
                "Finance — Budget.xlsx",
                "attachment-203",
                f"{origin}/attachment/203",
                "## Worksheet FY26\n\nRow 2 | A (Item): PublicTravelGrant | B (Amount): 420",
                parent_id="103",
                attachment_version=1,
            )),
        ]
        state = rag.IndexState(chunks, None, rag.BM25Okapi([rag.tokenize_for_bm25(c["text"]) for c in chunks]))
        index = rag.HybridIndex()
        index._state = state

        # Exhaustive explicit-workbook search preserves the full scoped ranking regardless of top_k
        ranked_exhaustive = asyncio.run(index.search("Summarize Budget.xlsx", top_k=1, exhaustive=True))
        self.assertEqual(
            [c["title"] for c in ranked_exhaustive],
            ["Office Home — Budget.xlsx", "Finance — Budget.xlsx"],
        )
        ranked_limited = asyncio.run(index.search("Summarize Budget.xlsx", top_k=1, exhaustive=False))
        self.assertEqual([c["title"] for c in ranked_limited], ["Office Home — Budget.xlsx"])

        # End-to-end /api/owner/chat: denied Office Home attachment (202) ranks first,
        # readable Finance attachment (203) must still be returned at both top_k=1 and top_k=2.
        model_messages: list[list[dict[str, str]]] = []

        async def fake_stream(messages, model):
            model_messages.append(messages)
            yield "Verified budget summary."

        def fake_wiki(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/user/current"):
                return httpx.Response(200, json={"type": "known", "userKey": "fixture-owner-key"})
            content_id = request.url.path.rsplit("/", 1)[-1]
            if content_id in {"100", "202"}:
                return httpx.Response(403)
            if content_id == "203":
                self.assertEqual(request.url.params.get("expand"), "container,version")
                return httpx.Response(200, json={
                    "id": "203",
                    "type": "attachment",
                    "status": "current",
                    "title": "Budget.xlsx",
                    "container": {"id": "103"},
                    "version": {"number": 1},
                })
            if content_id == "103":
                self.assertEqual(request.url.params.get("expand"), "body.view")
                return httpx.Response(200, json={
                    "id": "103",
                    "type": "page",
                    "status": "current",
                    "title": "Finance",
                    "body": {"view": {"value": "<p>Finance space.</p>"}},
                })
            return httpx.Response(404)

        def fake_wiki_client(pat: str) -> httpx.AsyncClient:
            return httpx.AsyncClient(
                base_url=origin,
                transport=httpx.MockTransport(fake_wiki),
                headers={"Authorization": f"Bearer {pat}"},
            )

        async def run_owner_query(top_k: int):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=rag.app),
                base_url="http://test",
            ) as client:
                return await client.post(
                    "/api/owner/chat",
                    headers={"Authorization": "Bearer owner"},
                    json={"query": "Summarize Budget.xlsx", "top_k": top_k},
                )

        with ExitStack() as stack:
            for name, value in {
                "WIKI_PAT_OWNER_USER_KEY": "fixture-owner-key",
                "OLLAMA_BASE_URL": "http://127.0.0.1:11434",
                "DEFAULT_LOCAL_MODEL": "fixture-local",
                "AUTO_COMPLEX_MODEL": "",
                "EMBED_MODEL": "fixture-embed",
                "stream_ollama": fake_stream,
            }.items():
                stack.enter_context(patch.object(rag, name, value))
            stack.enter_context(patch.object(rag.rag_index, "_state", state))
            stack.enter_context(patch.object(wiki_owner, "wiki_client", fake_wiki_client))

            for top_k in (1, 2):
                with self.subTest(top_k=top_k):
                    model_messages.clear()
                    resp = asyncio.run(run_owner_query(top_k))
                    self.assertEqual(resp.status_code, 200)
                    events = [
                        json.loads(line.removeprefix("data: "))
                        for line in resp.text.splitlines()
                        if line.startswith("data: ")
                    ]
                    self.assertEqual([s["title"] for s in events[0]["sources"]], ["Finance — Budget.xlsx"])
                    self.assertNotIn("Office Home", resp.text)
                    self.assertNotIn("RestrictedOfficeCost", str(model_messages))
                    self.assertIn("PublicTravelGrant", str(model_messages))

    def test_followups_protocol_guardrails_and_topic_switches(self):
        chunks = _build_database_corpus()
        state = rag.IndexState(chunks, None, rag.BM25Okapi([rag.tokenize_for_bm25(c["text"]) for c in chunks]))

        async def run_chat(query: str, history=(), top_k: int = 4):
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

        # 1. Follow-up after plasmid catalog lookup ("How about pTT-802?") inherits plasmid domain and hits Excel
        plasmid_hist = [
            rag.ChatMessage(role="user", content="Do we have plasmid pLV-701?"),
            rag.ChatMessage(role="assistant", content="Yes, pLV-701 is in Plasmid_Bacteria_Catalog.xlsx (Box 4)."),
        ]
        ev_p2 = asyncio.run(run_chat("How about pTT-802?", history=plasmid_hist, top_k=3))
        self.assertEqual(ev_p2["sources"][0]["title"], "Plasmid Database — Plasmid_Bacteria_Catalog.xlsx")

        # 2. Back-reference after a protocol turn ("Do we have those cells in Cell Database?") extracts Line-A7
        proto_hist = [
            rag.ChatMessage(role="user", content="Give me the protocol to reactivate Line-A7 cells"),
            rag.ChatMessage(role="assistant", content="Thaw Line-A7 cells in RPMI1640 20% FBS and culture for 2 days."),
        ]
        rq_back, scope_back = resolve_inventory_context(
            "Do we have those cells in Cell Database?",
            proto_hist,
            chunks,
            indexed_entities=state.inventory_entities,
        )
        self.assertEqual(scope_back, {"700"})
        self.assertIn("linea7", rq_back.lower())
        ev_back = asyncio.run(run_chat("Do we have those cells in Cell Database?", history=proto_hist, top_k=3))
        self.assertEqual(ev_back["sources"][0]["title"], "Cell Database — Lab Cell List.xlsx")

        # 3. Self-contained request ("List all cell lines in Cell Database") does NOT inject stale entities from prior turn
        rq_list, scope_list = resolve_inventory_context(
            "List all cell lines in Cell Database",
            plasmid_hist,
            chunks,
            indexed_entities=state.inventory_entities,
        )
        self.assertEqual(scope_list, {"700"})
        self.assertEqual(rq_list, "List all cell lines in Cell Database")

        # 4. Protocol & solution-prep queries must NOT trigger catalog lookup
        for proto_q in (
            "Give me the protocol to reactivate Line-A7 infected with Virus7",
            "How should I prepare working solutions for the chemical used for cocktail simulations?",
            "How do I culture Line-A7 cells?",
        ):
            with self.subTest(proto_q=proto_q):
                self.assertFalse(is_catalog_lookup(proto_q))

        # 5. Unrelated topic switches after a plasmid/cell lookup stay completely unscoped and unaltered
        for unrelated in (
            "How do I export a notebook?",
            "Please explain how to export a notebook as PDF.",
        ):
            with self.subTest(unrelated=unrelated):
                rq_u, sc_u = resolve_inventory_context(
                    unrelated, plasmid_hist, chunks, indexed_entities=state.inventory_entities
                )
                self.assertEqual(rq_u, unrelated)
                self.assertIsNone(sc_u)
                ev_u = asyncio.run(run_chat(unrelated, history=plasmid_hist, top_k=1))
                self.assertEqual([s["title"] for s in ev_u["sources"]], ["Notebook Export Guide"])


class _StubBM25:
    """Minimal pure-Python token overlap scorer for running HybridIndex.search tests without rank_bm25."""

    def __init__(self, tokenized_docs: list[list[str]]):
        self._docs = [set(doc) for doc in tokenized_docs]

    def get_scores(self, query_tokens: list[str]) -> list[float]:
        q = set(query_tokens)
        return [float(len(doc & q)) for doc in self._docs]


class InventoryRetrievalHardeningTests(unittest.TestCase):
    def test_preview_attachment_urls_and_bare_workbook_titles_resolve(self):
        chunks = _build_database_corpus()
        # Add a benchmark-style workbook whose title is a bare filename (no "Page — File" separator)
        chunks.extend(rag.parse_and_chunk_markdown(sync.render_markdown(
            "List of Plasmids.xlsx",
            "attachment-555",
            f"{WIKI_BASE}/pages/viewpage.action?pageId=500&preview=%2F500%2F555%2FList+of+Plasmids.xlsx",
            "## Worksheet Master\n\nRow 2 | A (Plasmid ID): pZZ-909 | B (Name): pZZ-Tag",
            parent_id="500",
            scopes=("500",),
            ancestor_ids=("100", "500"),
        )))

        # Preview attachment URLs (with or without trailing sentence punctuation) scope strictly
        preview_url = f"{WIKI_BASE}/pages/viewpage.action?pageId=700&preview=%2F700%2F701%2FLab+Cell+List.xlsx"
        for q in (
            f"Summarize {preview_url}",
            f"Summarize {preview_url}.",
            f"Check ({preview_url})",
        ):
            with self.subTest(q=q):
                self.assertTrue(has_explicit_workbook_request(q))
                self.assertEqual(workbook_scope(q, chunks), {"attachment-701"})
                self.assertEqual(inventory_scope(q, chunks), {"attachment-701"})

        # Trailing period on download URL still resolves cleanly
        dl_url = f"{WIKI_BASE}/download/attachments/700/Lab%20Cell%20List.xlsx?api=v2."
        self.assertEqual(workbook_scope(f"Summarize {dl_url}", chunks), {"attachment-701"})

        # Bare workbook title + preposition-containing filename ("List of Plasmids.xlsx")
        self.assertEqual(workbook_scope("Summarize List of Plasmids.xlsx.", chunks), {"attachment-555"})
        self.assertEqual(workbook_scope("Check if pZZ-909 is in List of Plasmids.xlsx", chunks), {"attachment-555"})
        self.assertEqual(workbook_scope("Inspect [List of Plasmids.xlsx]", chunks), {"attachment-555"})

        # Em-dash in parent page title still extracts trailing filename cleanly
        em_chunks = rag.parse_and_chunk_markdown(sync.render_markdown(
            "Lab — Cell Database — LineCatalog.xlsx",
            "attachment-777",
            f"{WIKI_BASE}/pages/700",
            "## Worksheet Sheet1\n\nRow 2 | A (Cell Line): Line-Z1",
            parent_id="700",
            scopes=("700",),
        ))
        self.assertEqual(workbook_scope("Summarize LineCatalog.xlsx", em_chunks), {"attachment-777"})

    def test_cell_value_eol_and_identity_column_tiering(self):
        chunks = [
            *rag.parse_and_chunk_markdown(sync.render_markdown(
                "Cell Database — Lab Cell List.xlsx",
                "attachment-701",
                f"{WIKI_BASE}/pages/viewpage.action?pageId=700&preview=%2F700%2F701%2FLab+Cell+List.xlsx",
                "## Worksheet Derived\n\n"
                "Row 2 | A (Cell Line): Clone-X9 | B (Notes): Derivative | C (Parental): Line-A7\n\n"
                "## Worksheet Primary\n\n"
                "Row 3 | A (Notes): Wild-type stock | B (Cell Line): Line-A7",
                parent_id="700",
                scopes=("700",),
            )),
        ]
        hits = inventory_hits("Do we have Line-A7 cells?", chunks, [1.0] * len(chunks), 2)
        self.assertEqual(len(hits), 2)
        # Identity column (Cell Line: Line-A7, even in the last column at EOL) MUST outrank Parental: Line-A7
        self.assertEqual(chunks[hits[0]]["section"], "Worksheet Primary")
        self.assertEqual(chunks[hits[1]]["section"], "Worksheet Derived")

    def test_item_id_anchoring_catalog_pairing_and_multi_id_round_robin(self):
        # Anchored ITEM_ID must NOT match C9001 inside plasmid name pLV-C9001
        self.assertIsNone(ITEM_ID.search("Do we have plasmid pLV-C9001?"))
        self.assertIsNotNone(ITEM_ID.search("Where is cell line C9001 stored?"))

        chunks = [
            {
                "title": "Cell Database — Lab Cell List.xlsx",
                "url": f"{WIKI_BASE}/pages/700",
                "section": "Inventory locations · Line_A",
                "source_id": "attachment-701",
                "inventory_scopes": ("700",),
                "text": (
                    "# Cell Database — Lab Cell List.xlsx — Inventory locations · Line_A\n"
                    "Item C9101 | Worksheet row 2 | Batch 2026-01-10 | Locations: RZ4-L02-01"
                ),
            },
            {
                "title": "Cell Database — Lab Cell List.xlsx",
                "url": f"{WIKI_BASE}/pages/700",
                "section": "Worksheet Line_A",
                "source_id": "attachment-701",
                "inventory_scopes": ("700",),
                "text": (
                    "# Cell Database — Lab Cell List.xlsx — Worksheet Line_A\n"
                    "Row 2 | A (Cell #): C9101 | B (Cell Line): Line-A7 | C (Medium): RPMI1640"
                ),
            },
            {
                "title": "Cell Database — Lab Cell List.xlsx",
                "url": f"{WIKI_BASE}/pages/700",
                "section": "Inventory locations · Line_B",
                "source_id": "attachment-701",
                "inventory_scopes": ("700",),
                "text": (
                    "# Cell Database — Lab Cell List.xlsx — Inventory locations · Line_B\n"
                    "Item C9202 | Worksheet row 5 | Batch 2026-02-15 | Locations: RZ4-L03-04"
                ),
            },
            {
                "title": "Cell Database — Lab Cell List.xlsx",
                "url": f"{WIKI_BASE}/pages/700",
                "section": "Worksheet Line_B",
                "source_id": "attachment-701",
                "inventory_scopes": ("700",),
                "text": (
                    "# Cell Database — Lab Cell List.xlsx — Worksheet Line_B\n"
                    "Row 5 | A (Cell #): C9202 | B (Cell Line): Line-B9 | C (Medium): DMEM"
                ),
            },
        ]
        # Single ID query pairs Inventory locations with its Worksheet catalog row
        single_hits = inventory_hits("Where is C9101 stored and what medium does it use?", chunks, None, 2)
        self.assertEqual([chunks[i]["section"] for i in single_hits], [
            "Inventory locations · Line_A",
            "Worksheet Line_A",
        ])
        # Multi-ID query round-robins across both IDs instead of filling all slots from C9101
        multi_hits = inventory_hits("Where are C9101 and C9202 stored?", chunks, None, 2)
        self.assertEqual({chunks[i]["section"] for i in multi_hits}, {
            "Inventory locations · Line_A",
            "Inventory locations · Line_B",
        })

    def test_followup_cross_domain_release_negation_and_generic_titles(self):
        chunks = _build_database_corpus()
        # Add a generic single-word child page under Cell Database ("Summary")
        chunks.extend(rag.parse_and_chunk_markdown(sync.render_markdown(
            "Summary",
            "705",
            f"{WIKI_BASE}/pages/705",
            "Brief notes.",
            parent_id="700",
            scopes=("700",),
            ancestor_ids=("100", "700"),
        )))
        state = rag.IndexState(chunks, None, None)

        # 1. Cross-domain follow-up drops stale Plasmid Database scope when asking about Cell lines
        plasmid_hist = [
            rag.ChatMessage(role="user", content="Check Plasmid Database for pLV-701"),
            rag.ChatMessage(role="assistant", content="Found pLV-701 in Plasmid Database."),
        ]
        _, scope_cross = resolve_inventory_context(
            "Do we have Line-A7 cells?",
            plasmid_hist,
            chunks,
            indexed_entities=state.inventory_entities,
        )
        self.assertIsNone(scope_cross)

        # 2. Self-contained reagent question after inventory turn does NOT inherit scope
        _, scope_reagent = resolve_inventory_context(
            "How do I resuspend Reagent-X and what is its molecular weight?",
            plasmid_hist,
            chunks,
            indexed_entities=state.inventory_entities,
        )
        self.assertIsNone(scope_reagent)

        # 3. Non-inventory page link (set() scope) on turn 1 does not poison turn 2 follow-up
        non_inv_hist = [
            rag.ChatMessage(role="user", content=f"Summarize {WIKI_BASE}/pages/100"),
            rag.ChatMessage(role="assistant", content="Office Home summary."),
        ]
        _, scope_after_non_inv = resolve_inventory_context(
            "How about Line-A7?",
            non_inv_hist,
            chunks,
            indexed_entities=state.inventory_entities,
        )
        self.assertIsNone(scope_after_non_inv)

        # 4. Generic single-word child title ("Summary") does not hijack inventory_scope
        self.assertIsNone(inventory_scope("Give me a summary of the lab meeting", chunks))

        # 5. Negation clause stops before conjunction/preposition and preserves explicit workbook requests
        self.assertEqual(
            inventory_scope("Find cells without GFP in Cell Database", chunks),
            {"700"},
        )
        self.assertEqual(
            inventory_scope("Cells without GFP in Lab Cell List.xlsx", chunks),
            {"attachment-701"},
        )

        # 6. DISPLAY_LINK requires /display/ (ordinary paths like /pages/ or /spaces/ display word don't trigger)
        self.assertIsNone(inventory_scope("Check https://example.invalid/wiki/display-guide", chunks))

    def test_redos_patterns_stay_linear_on_large_inputs(self):
        # 20k chars of adversarial tokens without closing delimiters or spreadsheet extensions
        pathological_catalog = "a " * 10000 + "cells.xlsx"
        t0 = time.monotonic()
        self.assertTrue(is_catalog_lookup(pathological_catalog))
        elapsed_catalog = time.monotonic() - t0
        self.assertLess(elapsed_catalog, 0.25)

        pathological_bare = ("word " * 4000) + "Missing.xlsx"
        t1 = time.monotonic()
        self.assertEqual(workbook_scope(pathological_bare, []), set())
        elapsed_bare = time.monotonic() - t1
        self.assertLess(elapsed_bare, 0.25)

    def test_inventory_section_chunking_no_overlap_and_preserves_oversized_blocks(self):
        lines = [
            f"Item C{9000 + i:04d} | Worksheet row {i + 2} | Batch 2026-01-{(i % 28) + 1:02d} | Locations: RZ4-L01-{(i % 80) + 1:02d}"
            for i in range(40)
        ]
        body = f"## {rag.INVENTORY_SECTION}Master\n\n" + "\n".join(lines)
        md = sync.render_markdown(
            "Cell Database — Master.xlsx",
            "attachment-799",
            f"{WIKI_BASE}/pages/700",
            body,
            parent_id="700",
            scopes=("700",),
        )
        chunks = rag.parse_and_chunk_markdown(md, max_chars=400, overlap_chars=120)
        self.assertGreater(len(chunks), 3)
        # Every Item line is preserved (none silently dropped) and never duplicated across chunk boundaries
        seen_items: list[str] = []
        for ch in chunks:
            for line in ch["text"].splitlines():
                if line.startswith("Item C"):
                    seen_items.append(line.split(" | ", 1)[0])
        self.assertEqual(seen_items, [f"Item C{9000 + i:04d}" for i in range(40)])

    def test_scoped_search_ranks_beyond_global_pool_and_pads_workbook(self):
        chunks: list[dict[str, str]] = []
        # 40 decoy chunks that score higher globally than the target scoped chunks
        for i in range(40):
            chunks.append({
                "title": f"General Note {i}",
                "url": f"{WIKI_BASE}/pages/{1000 + i}",
                "section": "Overview",
                "source_id": str(1000 + i),
                "text": f"# General Note {i} — Overview\nUnrelated experiment note {i}.",
            })
        # 2 target workbook chunks at indices 40 and 41 (past default pool=24)
        chunks.append({
            "title": "Finance — Budget.xlsx",
            "url": f"{WIKI_BASE}/pages/viewpage.action?pageId=200&preview=%2F200%2F201%2FBudget.xlsx",
            "section": "Worksheet Intro",
            "source_id": "attachment-201",
            "parent_id": "200",
            "text": "# Finance — Budget.xlsx — Worksheet Intro\nRow 2 | A (Topic): Overview",
        })
        chunks.append({
            "title": "Finance — Budget.xlsx",
            "url": f"{WIKI_BASE}/pages/viewpage.action?pageId=200&preview=%2F200%2F201%2FBudget.xlsx",
            "section": "Worksheet Reagents",
            "source_id": "attachment-201",
            "parent_id": "200",
            "text": "# Finance — Budget.xlsx — Worksheet Reagents\nRow 2 | A (Topic): Reagent Spend | B (Total): 5000",
        })
        # Dense vectors: decoys have dot product 10.0; chunk 40 has 0.1; chunk 41 has 0.9
        embeddings = [[10.0, 0.0]] * 40 + [[0.1, 0.0], [0.9, 0.0]]
        bm25 = _StubBM25([rag.tokenize_for_bm25(c["text"]) for c in chunks])
        state = rag.IndexState(chunks, embeddings, bm25)
        index = rag.HybridIndex()
        index._state = state

        async def fake_embed(_texts):
            return [[1.0, 0.0]]

        # Explicit workbook search must rank chunk 41 ahead of chunk 40 despite 40 higher-scoring global decoys
        hits = asyncio.run(index.search("Summarize Budget.xlsx", top_k=2, embed_fn=fake_embed))
        self.assertEqual([h["section"] for h in hits], ["Worksheet Reagents", "Worksheet Intro"])

        # Scoped inventory search also ranks within allowed scope past global pool=24
        chunks[40]["inventory_scopes"] = ("200",)
        chunks[41]["inventory_scopes"] = ("200",)
        scoped_hits = asyncio.run(
            index.search("reagent spend", top_k=2, embed_fn=fake_embed, scope={"200"})
        )
        self.assertTrue(any(h["section"] == "Worksheet Reagents" for h in scoped_hits))

    def test_batch_rows_multi_slot_three_digit_and_date_formats_and_unicode_dashes(self):
        br = BatchRows()
        br.add(2, ["C9501", "2026/03/05", "RZ4-L02-001, RZ4-L02-002", "Ready"])
        br.add(3, ["C9502", "2026-3-9 14:30:00", "RZ4-L02-010", "Do not use"])
        rendered = "\n".join(br.lines)
        self.assertIn("Item C9501 | Worksheet row 2 | Batch 2026-03-05 | Locations: RZ4-L02-001, RZ4-L02-002", rendered)
        self.assertIn("Item C9502 | Worksheet row 3 | Batch 2026-03-09 | Locations: RZ4-L02-010 | Usage: Do not use", rendered)

        # Unicode dashes (en-dash / minus) in user query still match ASCII hyphenated catalog entries
        chunks = _build_database_corpus()
        hits = inventory_hits("Do we have Line\u2013A7 cells?", chunks, [1.0] * len(chunks), 2)
        self.assertTrue(hits)
        self.assertEqual(chunks[hits[0]]["section"], "Worksheet Line_A")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
