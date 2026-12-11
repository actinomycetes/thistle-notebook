"""Generated office documents and a fake Confluence session exercise the attachment sync path."""

import asyncio
import json
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, quote_plus, urlparse

try:
    from docx import Document
    from openpyxl import Workbook
    from pptx import Presentation
    from pptx.util import Inches
    from pypdf import PdfWriter
    from pypdf.generic import DictionaryObject, DecodedStreamObject, NameObject
    readers_installed = True
except ImportError:
    readers_installed = False

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import rag_server as rag
import sync_wiki as sync
from wiki_attachments import extract_sections
from wiki_inventory import boxes_for_query, build_retrieval_query, inventory_hits, inventory_scopes, resolve_inventory_context


def saved(document):
    data = BytesIO()
    document.save(data)
    return data.getvalue()


def workbook():
    book = Workbook()
    book.active.title = "Summary"
    book.active.append(["Schedule"])
    sheet = book.create_sheet("Week two")
    sheet.append(["Day", "Room"])
    sheet.append(["Friday", "Marigold"])
    return saved(book)


class Response:
    def __init__(self, payload, status=200):
        self.payload = payload
        self.status = status
        self.ok = status == 200
        self.headers = {}

    def json(self):
        return self.payload

    def body(self):
        return self.payload

    def dispose(self):
        pass


class Wiki:
    base = "https://example.invalid/wiki"

    def __init__(self):
        self.files = {"Schedule.xlsx": workbook()}
        self.fail_download = False
        self.visited = []
        self.attachment_version = None
        self.download_query = ""

    def get(self, url, *, max_redirects, max_retries, timeout=None):
        self.visited.append(url)
        parsed = urlparse(url)
        if parsed.path.endswith("/rest/api/content"):
            return Response({"results": [{"id": "1", "title": "Office calendar", "body_html": "Meetings"}], "_links": {"self": url}})
        if parsed.path.endswith("/child/attachment"):
            start = int(parse_qs(parsed.query)["start"][0])
            files = list(self.files)
            # No _links metadata: the second request must stay on the attachment endpoint.
            rows = [{"id": "21", "title": name, "version": {"number": self.attachment_version},
                     "_links": {"download": "/wiki/download/21" + self.download_query}}
                    for name in files[start:start+1]]
            return Response({"results": rows})
        if parsed.path.endswith("/download/21"):
            return Response(self.files["Schedule.xlsx"], 503 if self.fail_download else 200)
        raise AssertionError(url)


@unittest.skipUnless(readers_installed, "Install the backend document readers to test attachments")
class AttachmentTests(unittest.TestCase):
    def test_records_version_only_for_pinned_attachment_download(self):
        wiki = Wiki()
        wiki.attachment_version = 3
        for query, expected in (("", None), ("?version=2", None), ("?version=3", 3)):
            with self.subTest(query=query):
                wiki.download_query = query
                page, attachment = sync.crawl_with_attachments(wiki, wiki.base, "TEST", 2)
                self.assertEqual(attachment["parent_id"], page["id"])
                self.assertEqual(attachment["attachment_version"], expected)

    def test_inventory_database_relationships_and_batch_coordinates(self):
        root = {"id": "100", "title": "Parts Database"}
        child = {"id": "101", "title": "Reference cases", "ancestors": [root]}
        self.assertEqual(inventory_scopes(child, {"100": root, "101": child}), ["100"])
        order_child = {"id": "102", "title": "December", "ancestors": [{"id": "200", "title": "Order Request / Purchased Items"}]}
        self.assertEqual(inventory_scopes(order_child, {}), ["200"])
        self.assertEqual(inventory_scopes({"id": "103", "title": "Notes"}, {}), [])

        book = Workbook()
        sheet = book.active
        sheet.title = "Fixtures"
        sheet.append(["Record", "Name", "Notes", "Batch", "Slots"])
        sheet.append(["C9001", "Marigold", "Do not use", "2025-12-01", "RZ4_L01_10"])
        sheet.append([None, None, None, "2025-12-02", "RZ3-L05-11", "RZ3_L05_100"])
        sheet.append([None, None, None, "2025-12-03", "RZ3_L05_01"])
        sheet.append([])
        sheet.append([None, None, None, "2025-12-04", "RZ3_L05_44"])
        sheet.append(["C9002", "Orchid", None, "2025-12-05", "RZ3_L05_30"])
        with patch("wiki_attachments.MAX_SHEET_ROWS", 3):
            content = extract_sections("fixtures.xlsx", saved(book), inventory=True)
        self.assertIn("raw rows omitted", content)
        self.assertNotIn("RZ3_L05_44", content)
        export = sync.render_markdown("Reference cases — fixtures.xlsx", "attachment-92", Wiki.base + "/fixture",
                                      content, parent_id="101", scopes=("100",))
        chunks = rag.parse_and_chunk_markdown(export)
        self.assertTrue(all(ch["parent_id"] == "101" for ch in chunks))
        hits = inventory_hits("Where is C9001 stored?", chunks, None, 4)
        self.assertTrue(hits)
        boxes = boxes_for_query("Where is C9001 stored?", chunks)
        self.assertEqual({box["batch"]: box["slots"] for box in boxes},
                         {"2025-12-01": [10], "2025-12-02": [11, 100], "2025-12-03": [1]})
        self.assertEqual([box["batch"] for box in boxes if box["restricted"]], ["2025-12-01"])
        self.assertEqual(boxes_for_query("no identifier", chunks), [])

        async def exercise_chat():
            async def model(messages, **options):
                yield "Fixture found"

            state = rag.IndexState(chunks, None, None)
            with patch.object(rag.rag_index, "_state", state), patch.object(rag, "stream_ollama", model):
                response = await rag.chat(rag.ChatRequest(query="Where is C9001 stored?"))
                events = [json.loads(part.removeprefix("data: ")) async for part in response.body_iterator
                          if part.startswith("data: ")]
            self.assertEqual(events[0]["inventory_boxes"], boxes)
            self.assertEqual(events[-1]["type"], "done")

        asyncio.run(exercise_chat())

    def test_worksheet_name_component_lookup(self):
        book = Workbook()
        book.remove(book.active)
        for title, name in [("Archive", "ZX40_Blue"), ("Current", "Label_zX4_Blue"),
                            ("Recent", "ZX4_Amber"), ("Exact", "ZX4")]:
            sheet = book.create_sheet(title)
            sheet.append(["Stock ID", "Name", "Box"])
            sheet.append([title, name, "Box 1"])
        content = extract_sections("fixtures.xlsx", saved(book), inventory=True)
        export = sync.render_markdown("Parts Database — fixtures.xlsx", "attachment-92", Wiki.base,
                                      content, parent_id="101", scopes=("101",))
        chunks = rag.parse_and_chunk_markdown(export)
        scores = [100 if chunk["section"].endswith("Archive") else 0 for chunk in chunks]
        query = "Show the full stock database entry and storage locations for ZX4"
        hits = inventory_hits(query, chunks, scores, 3)
        sections = [chunks[i]["section"] for i in hits]
        self.assertEqual(sections, ["Worksheet Exact", "Worksheet Current", "Worksheet Recent"])

        # With no standalone value in the source, both chat search modes still surface a matching row.
        without_exact = [c for c in chunks if c["section"] != "Worksheet Exact"]
        state = rag.IndexState(without_exact, None, None)
        for exhaustive in (False, True):
            results = asyncio.run(rag.HybridIndex().search(query, top_k=1, snapshot=state, exhaustive=exhaustive))
            self.assertIn("Label_zX4_Blue", results[0]["text"])

    def test_named_inventory_prefers_attachment_evidence(self):
        def chunk(title, body, *, source_id, scope, parent=""):
            markdown = sync.render_markdown(title, source_id, Wiki.base, body, parent_id=parent, scopes=(scope,))
            return rag.parse_and_chunk_markdown(markdown)[0]

        chunks = [
            chunk("Parts Database", "## Wiki attachments\n\nParts register.xlsx", source_id="100", scope="100"),
            chunk("Other Database", "Box 9 — Marigold", source_id="200", scope="200"),
            chunk("Parts workbook", "Marigold | Box 2", source_id="attachment-2", scope="100", parent="101"),
        ]
        self.assertEqual(inventory_hits("Which box holds Marigold in the Parts Database?", chunks, [9, 100, 1], 2), [2, 0])
        self.assertEqual(inventory_hits("Find Marigold's box on https://example.invalid/wiki/pages/100", chunks, [9, 100, 1], 2), [2, 0])

    def test_child_inventory_excludes_siblings_and_keeps_descendants(self):
        def source(title, body, source_id, ancestors=(), parent=""):
            text = sync.render_markdown(title, source_id, Wiki.base, body, parent_id=parent,
                                        scopes=("100",), ancestor_ids=ancestors)
            return rag.parse_and_chunk_markdown(text)[0]

        chunks = [
            source("Parts Database", "Index", "100"),
            source("Green cabinet", "Overview", "101", ("100",), "100"),
            source("Green cabinet stock", "Marigold | Box 2", "attachment-90", ("100", "101", "102"), "102"),
            source("Blue cabinet stock", "Marigold | Box 9", "attachment-91", ("100", "103"), "103"),
            {"title": "Workshop notes", "url": "", "section": "", "text": "Marigold was tested."},
        ]
        for query in ("Find Marigold's box at https://example.invalid/wiki/pages/101",
                      "Which box in the Parts Database Green cabinet holds Marigold?"):
            with self.subTest(query=query):
                self.assertEqual(inventory_hits(query, chunks, [10, 1, 4, 100, 0], 1), [2])
                index = rag.HybridIndex()
                index._state = rag.IndexState(chunks, None, rag.BM25Okapi(
                    [rag.tokenize_for_bm25(chunk["text"]) for chunk in chunks]))
                results = asyncio.run(index.search(query))
                self.assertNotIn(chunks[3], results)
                self.assertIn(chunks[4], results)

    def test_purchase_queries_rank_relevance_ahead_of_box_mentions(self):
        locations = {"text": "Cabinet in Box 7", "inventory_scopes": "100", "section": "Overview"}
        orders = {"text": "Cabinet warranty and purchase record", "inventory_scopes": "100", "section": "Overview"}
        chunks = [locations, orders]
        self.assertEqual(inventory_hits("What is the warranty for the purchased cabinet?", chunks, [1, 10], 1), [1])
        self.assertEqual(inventory_hits("When was the freezer purchased?", chunks, [1, 10], 1), [1])
        self.assertEqual(inventory_hits("Where is the cabinet stored?", chunks, [1, 10], 1), [0])

    def test_box_graphs_include_batches_beyond_the_chat_context_budget(self):
        chunks = []
        for i in range(1, 10):
            text = sync.render_markdown(
                "Fixture workbook", "attachment-90", Wiki.base,
                f"## Inventory locations · Worksheet Fixtures\n\n"
                f"Item C9001 | Worksheet row {i} | Batch 2025-12-{i:02} | Locations: RZ3_L05_{i:02}",
                parent_id="101", scopes=("100",),
            )
            chunks.extend(rag.parse_and_chunk_markdown(text))

        async def check():
            async def model(messages, **options):
                yield "Fixture found"

            with patch.object(rag.rag_index, "_state", rag.IndexState(chunks, None, None)), \
                 patch.object(rag, "stream_ollama", model):
                response = await rag.chat(rag.ChatRequest(query="Find C9001", top_k=1))
                events = [json.loads(part.removeprefix("data: ")) async for part in response.body_iterator
                          if part.startswith("data: ")]
                event = events[0]
                self.assertEqual(len(event["sources"]), 1)
                self.assertEqual([box["slots"] for box in event["inventory_boxes"]], [[i] for i in range(1, 10)])

        asyncio.run(check())

    def test_inventory_truncation_drops_partial_slot_and_restriction(self):
        data = b"Item,Date,Slot,Notes\nC9001,2025-12-01,RZ3_L05_10,Do not use\n"

        def exported_boxes(markdown):
            export = sync.render_markdown("Fixtures", "attachment-2", Wiki.base, markdown,
                                          parent_id="100", scopes=("100",))
            return boxes_for_query("Find C9001", rag.parse_and_chunk_markdown(export))

        complete = extract_sections("fixtures.csv", data, inventory=True)
        original = exported_boxes(complete)
        self.assertEqual([(box["slots"], box["restricted"]) for box in original], [([10], True)])
        end_of_slot = complete.index("RZ3_L05_10") + len("RZ3_L05_10")
        for cutoff in (end_of_slot - 1, end_of_slot):
            with self.subTest(cutoff=cutoff), patch("wiki_attachments.MAX_EXTRACTED_CHARS", cutoff):
                result = extract_sections("fixtures.csv", data, inventory=True)
                self.assertIn("[Truncated at", result)
                self.assertEqual(exported_boxes(result), [])

        extended = data + b",2025-12-02,RZ3_L05_11,\n"
        end_of_first = complete.index(" | Usage: Do not use") + len(" | Usage: Do not use")
        with patch("wiki_attachments.MAX_EXTRACTED_CHARS", end_of_first):
            self.assertEqual(exported_boxes(extract_sections("fixtures.csv", extended, inventory=True)), original)

    def test_inventory_continuation_supports_a_date_in_column_b(self):
        data = (
            b"Item,Date,Slot\nC9001,2025-12-01,RZ3_L05_10\n,02/12/2025,RZ3_L05_11\n"
            b",,\n,03/12/2025,RZ3_L05_12\nC9002,2025-12-04,RZ3_L05_20\n,2025-12-05,RZ3_L05_21\n"
            b",Other inventory,RZ3_L05_30\n,2025-12-06,RZ3_L05_31\n"
        )
        content = extract_sections("fixtures.csv", data, inventory=True)
        export = sync.render_markdown("Fixtures", "attachment-2", Wiki.base, content,
                                      parent_id="100", scopes=("100",))
        chunks = rag.parse_and_chunk_markdown(export)
        self.assertEqual([(box["batch"], box["slots"]) for box in boxes_for_query("Find C9001", chunks)],
                         [("2025-12-01", [10]), ("2025-12-02", [11])])
        self.assertEqual([box["slots"] for box in boxes_for_query("Find C9002", chunks)], [[20], [21]])

    def test_explicit_inventory_links_do_not_fall_back_to_other_databases(self):
        chunks = []
        for title, page, slot in (("Alpha Database", "100", 10), ("Alpha Database(Archive)", "200", 20)):
            chunks.extend(rag.parse_and_chunk_markdown(sync.render_markdown(
                title, page, Wiki.base + "/display/TAG/" + title.replace(" ", "+"),
                "Inventory catalogue", scopes=(page,),
            )))
            chunks.extend(rag.parse_and_chunk_markdown(sync.render_markdown(
                title + " fixture", f"attachment-{page}", Wiki.base + "/" + page,
                f"## Inventory locations · Worksheet Fixtures\n\n"
                f"Item C9001 | Worksheet row 2 | Batch 2025-12-01 | Locations: RZ3_L05_{slot}",
                parent_id=page, scopes=(page,),
            )))
        for suffix, expected in (
            ("", [10, 20]), (" in Alpha Database", [10]),
            (" at https://example.invalid/wiki/pages/200", [20]),
            (" at https://example.invalid/wiki/pages/999", []),
            (" at https://example.invalid/wiki/pages/100 and https://example.invalid/wiki/pages/999", []),
            (" at /display/TAG/Alpha+Database", [10]),
            (" at [the source](https://example.invalid/wiki/display/TAG/Alpha%20Database#notes)", [10]),
            (" at /display/TAG/Alpha+Database(Archive)", [20]),
            (" at /display/TAG/Alpha+Database%28Archive%29", [20]),
            (" at [the archive](https://example.invalid/wiki/display/TAG/Alpha+Database(Archive))", [20]),
            (" at [/display/TAG/Alpha+Database(Archive)](/display/TAG/Alpha+Database(Archive))", [20]),
            (" at /display/TAG/Alpha+Database(Deleted)", []),
            (" at [the deleted page](/display/TAG/Alpha+Database(Deleted))", []),
            (" at /display/TAG/Missing+Database", []),
            (" at /display/OTHER/Alpha+Database", []),
            (" at https://other.invalid/wiki/display/TAG/Alpha+Database", []),
        ):
            query = "Find C9001" + suffix
            with self.subTest(query=query):
                self.assertEqual([slot for box in boxes_for_query(query, chunks) for slot in box["slots"]], expected)
                index = rag.HybridIndex()
                index._state = rag.IndexState(chunks, None, rag.BM25Okapi(
                    [rag.tokenize_for_bm25(chunk["text"]) for chunk in chunks]))
                results = asyncio.run(index.search(query))
                self.assertEqual([slot for box in boxes_for_query(query, results) for slot in box["slots"]], expected)

    def test_display_url_punctuation_preserves_the_full_inventory_title(self):
        chunks = []
        titles = [
            ("Parts Database", 10),
            ("Parts Database's Archive", 20),
            ("Parts Database's:Archive;version=3,final!", 30),
            ("Parts Database)Archive", 40),
        ]
        root = Wiki.base + "/display/TAG/"
        for title, slot in titles:
            page = str(slot)
            chunks.extend(rag.parse_and_chunk_markdown(sync.render_markdown(
                title, page, root + quote_plus(title), "Inventory catalogue", scopes=(page,),
            )))
            chunks.extend(rag.parse_and_chunk_markdown(sync.render_markdown(
                "Fixtures", f"attachment-{page}", f"{Wiki.base}/fixture/{page}",
                f"## Inventory locations · Worksheet Fixtures\n\n"
                f"Item C9001 | Worksheet row 2 | Batch 2025-12-01 | Locations: RZ3_L05_{slot}",
                parent_id=page, scopes=(page,),
            )))
        index = rag.HybridIndex()
        index._state = rag.IndexState(chunks, None, rag.BM25Okapi(
            [rag.tokenize_for_bm25(chunk["text"]) for chunk in chunks]))
        cases = [
            (root + quote_plus(title, safe="':;=,!)"), [slot]) for title, slot in titles
        ] + [
            (root + quote_plus(title), [slot]) for title, slot in titles
        ] + [
            (f"[link]({root}Parts+Database's+Archive)", [20]),
            (f"'{root}Parts+Database's+Archive',", [20]),
            (f"[link](<{root}Parts+Database)Archive>)", [40]),
            (root + "Parts+Database's+Missing", []),
            (root + "Parts+Database%27s+Missing", []),
            (root + "Parts+Database)Missing", []),
            (f"[link]({root}Parts+Database's+Missing)", []),
        ]
        for target, expected in cases:
            with self.subTest(target=target):
                query = "Find C9001 at " + target
                for results in (chunks, asyncio.run(index.search(query))):
                    self.assertEqual([slot for box in boxes_for_query(query, results) for slot in box["slots"]],
                                     expected)

    def test_word_and_powerpoint_text_and_tables(self):
        doc = Document()
        doc.add_paragraph("Quarterly calendar")
        doc.add_table(rows=1, cols=1).cell(0, 0).text = "Monday"
        self.assertIn("A: Monday", extract_sections("Schedule.DOCX", saved(doc)))
        slides = Presentation()
        for title in ["Summary", "Breakout"]:
            slide = slides.slides.add_slide(slides.slide_layouts[5])
            slide.shapes.title.text = title
        slide.shapes.add_table(1, 1, Inches(1), Inches(1), Inches(1), Inches(1)).table.cell(0, 0).text = "Room B"
        text = extract_sections("Schedule.pptx", saved(slides))
        self.assertIn("## Slide 2\n\nBreakout", text)
        self.assertIn("A: Room B", text)

    def test_banner_numeric_headers_and_multiline_cells(self):
        book = Workbook()
        sheet = book.active
        sheet.append(["Office calendar"])
        sheet.append(["Room", 0, 24])
        sheet.append(["A", 0, "Evening\nmeeting"])
        text = extract_sections("hours.xlsx", saved(book))
        self.assertIn("A (Room): A | B (0): 0 | C (24): Evening meeting", text)

    def test_attachment_heading_and_repeated_word_table_headers(self):
        doc = Document()
        doc.add_paragraph("## Notes")
        table = doc.add_table(rows=2, cols=2)
        for row, values in zip(table.rows, [("Day", "Room"), ("Monday", "West")]):
            for cell, value in zip(row.cells, values):
                cell.text = value
        chunks = rag.parse_and_chunk_markdown(extract_sections("Calendar.docx", saved(doc)))
        self.assertEqual([chunk["section"] for chunk in chunks], ["Document"])
        self.assertIn("B (Room): West", chunks[0]["text"])

    def test_unreadable_attachment_allows_page_sync(self):
        wiki = Wiki()
        wiki.files["Schedule.xlsx"] = b"invalid office file"
        report = sync.AttachmentReport()
        docs = sync.crawl_with_attachments(wiki, wiki.base, "CAL", 1, report=report)
        self.assertEqual([item["id"] for item in docs], ["1"])
        self.assertIn("extraction failed", docs[0]["attachment_manifest"][0])
        report.record("Blank.png", "https://example.invalid/wiki/image", "No OCR text")
        report.record("<Invalid>.png", "https://example.invalid/wiki/attachment", "Unreadable", "Check format.")
        with TemporaryDirectory() as directory:
            path = Path(directory) / "crawl.html"
            report.write(path)
            html = path.read_text()
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertIn("https://example.invalid/wiki/pages/viewpage.action?pageId=1&amp;preview=", html)
            self.assertIn("BadZipFile", html)
            self.assertIn("No OCR text", html)
            self.assertNotIn("Blank.png", html)
            self.assertIn("&lt;Invalid&gt;.png", html)

    def test_pdf_pages(self):
        pdf = PdfWriter()
        font = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
                                 NameObject("/BaseFont"): NameObject("/Helvetica")})
        for label in ("Monday", "Friday"):
            page = pdf.add_blank_page(200, 200)
            page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
            stream = DecodedStreamObject()
            stream.set_data(f"BT /F1 12 Tf 12 100 Td ({label}) Tj ET".encode())
            page[NameObject("/Contents")] = stream
        data = BytesIO()
        pdf.write(data)
        self.assertIn("## Page 2\n\nFriday", extract_sections("Week.pdf", data.getvalue()))

    def test_sync_retrieval_and_both_chat_providers(self):
        wiki = Wiki()

        async def embed(texts):
            return [[1., 0.] if "Marigold" in text else [0., 1.] for text in texts]

        async def run(index):
            await index.build(embed_fn=embed)
            async def search(query, top_k, *, snapshot=None, **kwargs):
                return await index.search(query, top_k=top_k, embed_fn=embed, snapshot=snapshot, **kwargs)

            async def model(messages, **options):
                self.assertIn("B (Room): Marigold", messages[0]["content"])
                yield "Room confirmed"

            for provider in ("local", "elm"):
                req = rag.ChatRequest(query="Marigold", top_k=1, provider=provider, elm_api_key="test-only")
                with (
                    patch.object(rag.rag_index, "_state", index._state),
                    patch.object(rag.rag_index, "search", search),
                    patch.object(rag, "stream_" + ("ollama" if provider == "local" else "elm"), model),
                ):
                    response = await rag.chat(req)
                    raw = "".join([part async for part in response.body_iterator])
                    parsed = [
                        json.loads(line.removeprefix("data: "))
                        for line in raw.splitlines()
                        if line.startswith("data: ")
                    ]
                    self.assertIn("Worksheet Week two", raw)
                    self.assertIn("Schedule.xlsx", raw)
                    self.assertIn("preview=", raw)
                    self.assertIn("Room confirmed", raw)
                    self.assertFalse(any(ev.get("type") == "error" for ev in parsed))
                    self.assertTrue(any(ev.get("type") == "sources" and ev.get("sources") for ev in parsed))
                    self.assertEqual(parsed[-1].get("type"), "done")

        with TemporaryDirectory() as tmp:
            export = Path(tmp) / "export"
            def sync_now():
                return sync.sync_space(export, lambda: sync.crawl_with_attachments(wiki, wiki.base, "CAL", 1),
                                       run_reindex=False, base_url=wiki.base)
            self.assertEqual(sync_now(), 2)
            asyncio.run(run(rag.HybridIndex(Path(tmp) / "index", export)))
            before = {f.name: f.read_bytes() for f in export.iterdir()}
            wiki.fail_download = True
            with self.assertRaises(RuntimeError):
                sync_now()
            self.assertEqual(before, {f.name: f.read_bytes() for f in export.iterdir()})
            wiki.files.clear()
            self.assertEqual(sync_now(), 1)
            self.assertFalse(list(export.glob("attachment-*.md")))

    def test_large_omics_worksheet_is_summarized_while_small_sibling_stays_full(self):
        import wiki_attachments as wa

        book = Workbook()
        summary = book.active
        summary.title = "Cq Values"
        summary.append(["Sample", "Target", "Cq"])
        summary.append(["TT2_S3A2_7", "RPS13", 25.4])

        omics = book.create_sheet("DEG Counts")
        omics.append(["GeneID", "Log2FC", "Padj"])
        for i in range(1, 35):
            omics.append([f"GENE_{i:04d}", 1.5, 0.001])

        wide = book.create_sheet("Amplification Values")
        wide.append(["Cycle"] + [f"W{c}" for c in range(1, 12)])
        for r in range(1, 16):
            wide.append([r] + [12.345] * 11)

        with patch.object(wa, "MAX_SHEET_ROWS", 15), \
             patch.object(wa, "MAX_SHEET_COLS_FULL", 8), \
             patch.object(wa, "MAX_SHEET_WIDE_ROWS", 10):
            text = extract_sections("HHV6B_DEG_and_qPCR.xlsx", saved(book))

        # Small sibling sheet stays indexed in full.
        self.assertIn("## Worksheet Cq Values", text)
        self.assertIn("TT2_S3A2_7", text)
        self.assertIn("25.4", text)

        # Oversized omics sheet is condensed into a searchable dataset summary.
        self.assertIn("## Worksheet DEG Counts", text)
        self.assertIn("Dataset summary: large worksheet (35 non-empty rows", text)
        self.assertIn("Columns: GeneID, Log2FC, Padj", text)
        self.assertNotIn("GENE_0001", text)
        self.assertNotIn("GENE_0030", text)
        self.assertIn("raw rows omitted", text)

        # Wide numeric trace sheet is also condensed.
        self.assertIn("## Worksheet Amplification Values", text)
        self.assertIn("Dataset summary: large worksheet (16 non-empty rows, up to 12 populated columns", text)

    def test_text_and_delimited_attachments(self):
        self.assertIn("Extraction note", extract_sections("note.txt", b"Extraction note"))
        self.assertIn("\\## Reading", extract_sections("note.md", b"## Reading\nTake note."))
        self.assertIn('A (Sample): Orchid, tray 4', extract_sections(
            "table.csv", b'Sample,Reading\r\n"Orchid, tray 4",0\r\n',
        ))
        self.assertIn("B (Reading): 17", extract_sections(
            "table.tsv", "Sample\tReading\nOrchid\t17\n".encode("utf-16"),
        ))

    def test_large_csv_keeps_headers_and_omits_all_rows(self):
        from wiki_attachments import _sheet_markdown

        with patch("wiki_attachments.MAX_SHEET_ROWS", 2):
            result = extract_sections("counts.csv", b"Sample,Reading\nOrchid,17\nCedar,28\n")
        self.assertIn("Columns: Sample, Reading", result)
        self.assertNotIn("Orchid", result)
        self.assertNotIn("Cedar", result)
        numeric = _sheet_markdown([["1,000", "5%"], ["12", "7"]], max_rows=1)
        self.assertNotIn("Columns:", numeric)
        self.assertNotIn("1,000", numeric)

    def test_standalone_images_pass_to_ocr(self):
        from PIL import Image

        for extension, fmt in (("png", "PNG"), ("jpg", "JPEG"), ("tiff", "TIFF")):
            with self.subTest(extension=extension), BytesIO() as stream:
                with Image.new("RGB", (32, 18), "white") as image:
                    image.save(stream, format=fmt)
                with patch("wiki_attachments._ocr_image", return_value="Fictional ticket 42") as ocr:
                    text = extract_sections(f"scan.{extension}", stream.getvalue())
                ocr.assert_called_once()
                self.assertIn("## Image page 1", text)
                self.assertIn("Fictional ticket 42", text)

    def test_heic_with_correct_or_misleading_extension(self):
        from PIL import Image
        from pillow_heif import from_pillow

        with Image.new("RGB", (32, 24), "white") as image, BytesIO() as encoded:
            from_pillow(image).save(encoded)
            data = encoded.getvalue()
        for filename in ("note.heic", "note.heif", "note.jpeg"):
            with self.subTest(filename=filename):
                with patch("wiki_attachments._ocr_image", return_value="Fictional ticket 43") as ocr:
                    self.assertIn("Fictional ticket 43", extract_sections(filename, data))
                ocr.assert_called_once()

    def test_word_with_only_embedded_image_passes_to_ocr(self):
        from PIL import Image

        document = Document()
        with Image.new("RGB", (32, 24), "white") as image, BytesIO() as encoded:
            image.save(encoded, format="PNG")
            encoded.seek(0)
            document.add_picture(encoded)
        with patch("wiki_attachments.shutil.which", return_value="/usr/bin/tesseract"):
            with patch("wiki_attachments._ocr_image", return_value="Fictional ticket 44") as ocr:
                result = extract_sections("scanned.docx", saved(document))
        self.assertIn("## Embedded image 1 (image page 1)", result)
        self.assertIn("Fictional ticket 44", result)
        ocr.assert_called_once()

    def test_extracted_text_char_cap_truncates_cleanly(self):
        import wiki_attachments as wa

        doc = Document()
        for i in range(40):
            doc.add_paragraph(f"Paragraph {i}: " + ("A" * 80))

        with patch.object(wa, "MAX_EXTRACTED_CHARS", 1200):
            text = extract_sections("AbstractBook.docx", saved(doc))

        self.assertIn("Paragraph 0:", text)
        self.assertIn("Truncated at 1,200 characters", text)
        self.assertLess(len(text), 1500)

    def test_bm25_matches_hyphenated_and_compact_biological_ids(self):
        self.assertIn("bcbl1", rag.tokenize_for_bm25("BCBL-1"))
        self.assertIn("bcbl-1", rag.tokenize_for_bm25("BCBL-1"))
        self.assertIn("hhv6a", rag.tokenize_for_bm25("HHV-6A"))
        self.assertIn("plv123", rag.tokenize_for_bm25("pLV-123"))

    def test_parental_exact_cell_match_not_crowded_out_by_derivatives(self):
        parental_chunk = {
            "title": "Cell Database — Tagawa Lab Cell List.xlsx",
            "url": f"{Wiki.base}/pages/viewpage.action?pageId=719724497",
            "section": "Worksheet Cell_List",
            "inventory_scopes": "719724497",
            "source_id": "719724499",
            "parent_id": "719724497",
            "text": (
                "# Cell Database — Worksheet Cell_List\n"
                "Row 83 | A (ID): C0082 | B (Name): HEK293T | D (Stored locations): RZ4-L05-10\n"
                "Row 84 | A (ID): C0083 | B (Name): BCBL-1 | C (Description): Parental KSHV+ PEL line | D (Stored locations): RZ4-L05-20"
            ),
        }
        derivative_chunks = [
            {
                "title": "Cell Database — Tagawa Lab Cell List.xlsx",
                "url": f"{Wiki.base}/pages/viewpage.action?pageId=719724497",
                "section": "Worksheet Cell_List",
                "inventory_scopes": "719724497",
                "source_id": "719724499",
                "parent_id": "719724497",
                "text": "\n".join(
                    f"Row {100 + g * 5 + k} | A (ID): C01{g}{k} | B (Name): BCBL1_S{g}_circ{k} -10Bld | "
                    f"C (Description): BCBL1 overexpression line | D (Stored locations): RZ4-L07-{10 + k}"
                    for k in range(5)
                ),
            }
            for g in range(4)
        ]
        overexpr_note = {
            "title": "2026-09-21 circ12 overexpression LV",
            "url": f"{Wiki.base}/pages/viewpage.action?pageId=823758450",
            "section": "Notes",
            "text": "BCBL1 cells transduced with overexpressed genes and empty overexpression vector.",
        }
        chunks = [*derivative_chunks, parental_chunk, overexpr_note]
        index = rag.HybridIndex()
        index._state = rag.IndexState(
            chunks, None, rag.BM25Okapi([rag.tokenize_for_bm25(c["text"]) for c in chunks])
        )

        # Direct stock query (including plural "stocks") must include parental C0083
        hits = asyncio.run(index.search("Where are our stocks stored for BCBL-1 cells", top_k=3))
        self.assertIn(parental_chunk, hits)
        self.assertEqual(hits[0], parental_chunk)

        # Follow-up negation query ("raw BCBL1 without any over expressed genes") must rescue C0083
        history = [{"role": "user", "content": "Where are our stocks stored for BCBL-1 cells"}]
        rq = build_retrieval_query("I only want raw BCBL1 without any over expressed genes", history)
        self.assertNotIn("expressed", rq.lower())
        hits2 = asyncio.run(index.search(rq, top_k=3))
        self.assertIn(parental_chunk, hits2)
        self.assertEqual(hits2[0], parental_chunk)

    def test_followup_inventory_query_preserves_database_scope(self):
        cell_db = {
            "title": "Cell Database — Tagawa Lab Cell List.xlsx",
            "url": f"{Wiki.base}/pages/viewpage.action?pageId=719724497",
            "section": "Worksheet Cell_List",
            "inventory_scopes": "719724497",
            "source_id": "719724499",
            "parent_id": "719724497",
            "text": "Row 84 | A (ID): C0083 | B (Name): BCBL-1 | D (Stored locations): RZ4-L05-20",
        }
        pheno_xls = {
            "title": "2025-06-25 Infecting BCBL1 cells — pheno analyse.xlsx",
            "url": f"{Wiki.base}/pages/viewpage.action?pageId=716707430",
            "section": "Worksheet measure 1",
            "text": "Entry of BCBL1 cell lines assay plate measure 1 row 1 BCBL1 cell lines BCBL1 cell lines",
        }
        chunks = [pheno_xls, cell_db]
        index = rag.HybridIndex()
        index._state = rag.IndexState(
            chunks, None, rag.BM25Okapi([rag.tokenize_for_bm25(c["text"]) for c in chunks])
        )
        history = [
            {"role": "user", "content": "Where are our stocks stored for SupT1-HHV6A"},
            {"role": "assistant", "content": "Stored in RZ4-L07-84."},
        ]
        rq = build_retrieval_query("Show the entry of BCBL1 cell lines", history)
        self.assertIn("stock", rq.lower())
        hits = asyncio.run(index.search(rq, top_k=2))
        self.assertEqual(hits[0], cell_db)

    def test_elm_rejects_non_ascii_api_key_cleanly(self):
        from fastapi import HTTPException

        req = rag.ChatRequest(
            query="Where is C0083?",
            provider="elm",
            model="Qwen/Qwen3.5-397B-A17B-FP8",
            elm_api_key="copied text \u00b7 middle dot",
        )
        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(rag.chat(req))
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("ASCII", ctx.exception.detail)

    def test_followup_inherits_explicit_scope_for_sources_and_grids_and_preserves_topic_switches(self):
        chunks = []
        for title, page, slot, line_name in (
            ("Alpha Database", "100", 10, "BCBL-1"),
            ("Beta Database", "200", 20, "BCBL-1"),
        ):
            chunks.extend(rag.parse_and_chunk_markdown(sync.render_markdown(
                title, page, f"{Wiki.base}/display/TAG/{title.replace(' ', '+')}",
                "Inventory catalogue", scopes=(page,),
            )))
            chunks.extend(rag.parse_and_chunk_markdown(sync.render_markdown(
                f"{title} stock", f"attachment-{page}", f"{Wiki.base}/pages/viewpage.action?pageId={page}",
                (
                    f"## Worksheet Cell_List\n\n"
                    f"Row 2 | A (ID): C9001 | B (Name): {line_name} | C (Document format): PDF | D (Stored locations): RZ3_L05_{slot}\n"
                    f"Row 3 | A (ID): C9002 | B (Name): Marigold | C (Document format): PDF | D (Stored locations): RZ3_L05_{slot + 1}\n\n"
                    f"## Inventory locations · Worksheet Cell_List\n\n"
                    f"Item C9001 | Worksheet row 2 | Batch 2025-12-01 | Locations: RZ3_L05_{slot}"
                ),
                parent_id=page, scopes=(page,),
            )))
        chunks.append({
            "title": "Notebook Export Guide",
            "url": f"{Wiki.base}/pages/viewpage.action?pageId=300",
            "section": "Overview",
            "text": "How to export a notebook as a .tnote file, PDF, or Word document, including exporting without any attachments.",
        })

        state = rag.IndexState(chunks, None, rag.BM25Okapi([rag.tokenize_for_bm25(c["text"]) for c in chunks]))
        history = [
            rag.ChatMessage(role="user", content="Find C9001 in Alpha Database"),
            rag.ChatMessage(role="assistant", content="C9001 is stored in Alpha Database at RZ3_L05_10."),
        ]

        async def run_chat(query, top_k=6, chat_history=None):
            async def model(messages, **options):
                yield "OK"

            with patch.object(rag.rag_index, "_state", state), patch.object(rag, "stream_ollama", model):
                response = await rag.chat(
                    rag.ChatRequest(query=query, history=history if chat_history is None else chat_history, top_k=top_k)
                )
                events = [
                    json.loads(part.removeprefix("data: "))
                    async for part in response.body_iterator
                    if part.startswith("data: ")
                ]
                return events[0]

        # 1. Duplicate ID follow-up keeps Alpha Database scope for both sources and storage grids
        for phrasing in ("Show the entry for C9001", "Describe the same entry for C9001"):
            with self.subTest(phrasing=phrasing):
                ev_dup = asyncio.run(run_chat(phrasing))
                self.assertEqual([slot for box in ev_dup.get("inventory_boxes", []) for slot in box["slots"]], [10])
                src_titles = [s["title"] for s in ev_dup["sources"]]
                self.assertTrue(any("Alpha Database" in t for t in src_titles))
                self.assertFalse(any("Beta Database" in t for t in src_titles))

        # 2. Explicitly changing scope overrides Alpha Database with Beta Database
        for phrasing in ("Show the entry for C9001 in Beta Database", "Describe the same entry for C9001 in Beta Database"):
            with self.subTest(phrasing=phrasing):
                ev_changed = asyncio.run(run_chat(phrasing))
                self.assertEqual([slot for box in ev_changed.get("inventory_boxes", []) for slot in box["slots"]], [20])
                changed_titles = [s["title"] for s in ev_changed["sources"]]
                self.assertTrue(any("Beta Database" in t for t in changed_titles))
                self.assertFalse(any("Alpha Database" in t for t in changed_titles))

        # 3. Follow-up without an ID keeps Alpha Database scope and does not emit C9001's box grid
        ev_no_id = asyncio.run(run_chat("Show the entry for BCBL1 cell lines"))
        self.assertNotIn("inventory_boxes", ev_no_id)
        no_id_titles = [s["title"] for s in ev_no_id["sources"]]
        self.assertTrue(any("Alpha Database" in t for t in no_id_titles))
        self.assertFalse(any("Beta Database" in t for t in no_id_titles))

        # 4. Self-contained topic changes (including quantifiers and "without any ..." clauses) keep full text, stay unscoped, and pick the export guide at top_k=1
        for topic_q in (
            "How do I export a notebook?",
            "How do I export one notebook?",
            "How do I export a notebook without any attachments?",
            "Export a notebook without any attachments",
            "Export one notebook",
            "Describe notebook export",
        ):
            with self.subTest(topic_q=topic_q):
                rq_topic, scope_topic = resolve_inventory_context(topic_q, history, chunks)
                self.assertEqual(rq_topic, topic_q)
                self.assertIsNone(scope_topic)
                ev_topic = asyncio.run(run_chat(topic_q, top_k=1))
                self.assertNotIn("inventory_boxes", ev_topic)
                self.assertEqual([s["title"] for s in ev_topic["sources"]], ["Notebook Export Guide"])

        # 5. Abbreviated inventory follow-ups still inherit stock context, scope, and top Alpha source
        for short_q in ("What about BCBL1?", "BCBL1?"):
            with self.subTest(short_q=short_q):
                rq_short, scope_short = resolve_inventory_context(short_q, history, chunks)
                self.assertIn("stock", rq_short.lower())
                self.assertEqual(scope_short, {"100"})
                ev_short = asyncio.run(run_chat(short_q, top_k=1))
                self.assertEqual([s["title"] for s in ev_short["sources"]], ["Alpha Database stock"])

        # 6. Paired histories with ordinary shared words ("Please") must NOT trigger false continuation,
        #    while repeating an actual indexed inventory entity name ("BCBL-1") DOES inherit scope.
        polite_history = [
            rag.ChatMessage(role="user", content="Please find C9001 in Alpha Database"),
            rag.ChatMessage(role="assistant", content="C9001 is stored in Alpha Database at RZ3_L05_10."),
        ]
        polite_export = "Please explain how to export a notebook without any attachments."
        for label, hist in (("plain", history), ("shared_word_please", polite_history)):
            with self.subTest(case=label):
                rq_p, scope_p = resolve_inventory_context(polite_export, hist, chunks)
                self.assertEqual(rq_p, polite_export)
                self.assertIsNone(scope_p)
                ev_p = asyncio.run(run_chat(polite_export, top_k=1, chat_history=hist))
                self.assertNotIn("inventory_boxes", ev_p)
                self.assertEqual([s["title"] for s in ev_p["sources"]], ["Notebook Export Guide"])

        named_history = [
            rag.ChatMessage(role="user", content="Please find BCBL-1 in Alpha Database"),
            rag.ChatMessage(role="assistant", content="BCBL-1 is in Alpha Database at RZ3_L05_10."),
        ]
        rq_named, scope_named = resolve_inventory_context("Please tell me more about BCBL1", named_history, chunks)
        self.assertIn("stock", rq_named.lower())
        self.assertEqual(scope_named, {"100"})
        ev_named = asyncio.run(run_chat("Please tell me more about BCBL1", top_k=1, chat_history=named_history))
        self.assertEqual([s["title"] for s in ev_named["sources"]], ["Alpha Database stock"])

        # 7. Non-identity columns (Document format: PDF) must NOT qualify as item identities,
        #    while recognized Name column values (Marigold) DO, cached once per IndexState generation.
        self.assertIn("marigold", state.inventory_entities)
        self.assertIn("c9001", state.inventory_entities)
        self.assertNotIn("pdf", state.inventory_entities)

        pdf_history = [
            rag.ChatMessage(role="user", content="Find the PDF for C9001 in Alpha Database"),
            rag.ChatMessage(role="assistant", content="C9001 in Alpha Database has Document format PDF."),
        ]
        pdf_export = "How do I export a notebook as PDF?"
        for label, hist in (("plain", history), ("shared_format_pdf", pdf_history)):
            with self.subTest(pdf_case=label):
                rq_pdf, scope_pdf = resolve_inventory_context(
                    pdf_export, hist, chunks, indexed_entities=state.inventory_entities
                )
                self.assertEqual(rq_pdf, pdf_export)
                self.assertIsNone(scope_pdf)
                ev_pdf = asyncio.run(run_chat(pdf_export, top_k=1, chat_history=hist))
                self.assertNotIn("inventory_boxes", ev_pdf)
                self.assertEqual([s["title"] for s in ev_pdf["sources"]], ["Notebook Export Guide"])

        marigold_history = [
            rag.ChatMessage(role="user", content="Find Marigold in Alpha Database"),
            rag.ChatMessage(role="assistant", content="Marigold is in Alpha Database at RZ3_L05_11."),
        ]
        rq_mg, scope_mg = resolve_inventory_context(
            "Tell me more about Marigold", marigold_history, chunks, indexed_entities=state.inventory_entities
        )
        self.assertIn("stock", rq_mg.lower())
        self.assertEqual(scope_mg, {"100"})
        ev_mg = asyncio.run(run_chat("Tell me more about Marigold", top_k=1, chat_history=marigold_history))
        self.assertEqual([s["title"] for s in ev_mg["sources"]], ["Alpha Database stock"])

    def test_multiword_inventory_name_followup_keeps_scope_and_rejects_single_component_word(self):
        # Index competing Beta Database FIRST so losing Alpha scope would return Beta at top_k=1
        chunks = []
        for title, page, slot in (("Beta Database", "200", 20), ("Alpha Database", "100", 10)):
            chunks.extend(rag.parse_and_chunk_markdown(sync.render_markdown(
                title, page, f"{Wiki.base}/display/TAG/{title.replace(' ', '+')}",
                "Inventory catalogue", scopes=(page,),
            )))
            chunks.extend(rag.parse_and_chunk_markdown(sync.render_markdown(
                f"{title} stock", f"attachment-{page}", f"{Wiki.base}/pages/viewpage.action?pageId={page}",
                (
                    f"## Worksheet Cell_List\n\n"
                    f"Row 2 | A (ID): C9010 | B (Name): Golden Daisy | C (Document format): PDF | D (Stored locations): RZ3_L05_{slot}"
                ),
                parent_id=page, scopes=(page,),
            )))
        chunks.append({
            "title": "Golden Export Guide",
            "url": f"{Wiki.base}/pages/viewpage.action?pageId=301",
            "section": "Overview",
            "text": "How to describe Golden notebook export templates as PDF.",
        })

        state = rag.IndexState(chunks, None, rag.BM25Okapi([rag.tokenize_for_bm25(c["text"]) for c in chunks]))
        self.assertIn("goldendaisy", state.inventory_entities)
        self.assertNotIn("golden", state.inventory_entities)
        self.assertNotIn("daisy", state.inventory_entities)
        self.assertNotIn("pdf", state.inventory_entities)

        history = [
            rag.ChatMessage(role="user", content="Find Golden Daisy in Alpha Database"),
            rag.ChatMessage(role="assistant", content="Golden Daisy is in Alpha Database at RZ3_L05_10."),
        ]

        async def run_chat(query):
            async def model(messages, **options):
                yield "OK"

            with patch.object(rag.rag_index, "_state", state), patch.object(rag, "stream_ollama", model):
                response = await rag.chat(rag.ChatRequest(query=query, history=history, top_k=1))
                events = [
                    json.loads(part.removeprefix("data: "))
                    async for part in response.body_iterator
                    if part.startswith("data: ")
                ]
                return events[0]

        # Complete multiword name (spaced, hyphenated, or compact) inherits Alpha despite Beta being indexed first
        for phrasing in ("Describe Golden Daisy", "Describe Golden-Daisy", "Describe GoldenDaisy"):
            with self.subTest(phrasing=phrasing):
                rq, scope = resolve_inventory_context(
                    phrasing, history, chunks, indexed_entities=state.inventory_entities
                )
                self.assertEqual(scope, {"100"})
                self.assertIn("stock", rq.lower())
                ev = asyncio.run(run_chat(phrasing))
                self.assertEqual([s["title"] for s in ev["sources"]], ["Alpha Database stock"])

        # Repeating only one common component word ("Golden") does NOT establish the "Golden Daisy" identity
        for unrelated in ("Describe Golden notebook export", "How do I export Golden as PDF?"):
            with self.subTest(unrelated=unrelated):
                rq, scope = resolve_inventory_context(
                    unrelated, history, chunks, indexed_entities=state.inventory_entities
                )
                self.assertEqual(rq, unrelated)
                self.assertIsNone(scope)
                ev = asyncio.run(run_chat(unrelated))
                self.assertEqual([s["title"] for s in ev["sources"]], ["Golden Export Guide"])

    def test_unicode_inventory_name_followup_keeps_scope_and_rejects_partial_match(self):
        # Competing Beta Database indexed first; non-ASCII Name "Café Daisy" must match consistently
        chunks = []
        for title, page, slot in (("Beta Database", "200", 20), ("Alpha Database", "100", 10)):
            chunks.extend(rag.parse_and_chunk_markdown(sync.render_markdown(
                title, page, f"{Wiki.base}/display/TAG/{title.replace(' ', '+')}",
                "Inventory catalogue", scopes=(page,),
            )))
            chunks.extend(rag.parse_and_chunk_markdown(sync.render_markdown(
                f"{title} stock", f"attachment-{page}", f"{Wiki.base}/pages/viewpage.action?pageId={page}",
                (
                    f"## Worksheet Cell_List\n\n"
                    f"Row 2 | A (ID): C9020 | B (Name): Café Daisy | C (Alias): Copper Bell | "
                    f"D (Document format): PDF | E (Stored locations): RZ3_L05_{slot}"
                ),
                parent_id=page, scopes=(page,),
            )))
        chunks.append({
            "title": "Café Export Guide",
            "url": f"{Wiki.base}/pages/viewpage.action?pageId=302",
            "section": "Overview",
            "text": "How to describe Café notebook export templates as PDF.",
        })

        state = rag.IndexState(chunks, None, rag.BM25Okapi([rag.tokenize_for_bm25(c["text"]) for c in chunks]))
        self.assertIn("cafédaisy", state.inventory_entities)
        self.assertIn("copperbell", state.inventory_entities)
        self.assertNotIn("café", state.inventory_entities)
        self.assertNotIn("daisy", state.inventory_entities)
        self.assertNotIn("pdf", state.inventory_entities)

        history = [
            rag.ChatMessage(role="user", content="Find Café Daisy in Alpha Database"),
            rag.ChatMessage(role="assistant", content="Café Daisy is in Alpha Database at RZ3_L05_10."),
        ]

        async def run_chat(query):
            async def model(messages, **options):
                yield "OK"

            with patch.object(rag.rag_index, "_state", state), patch.object(rag, "stream_ollama", model):
                response = await rag.chat(rag.ChatRequest(query=query, history=history, top_k=1))
                events = [
                    json.loads(part.removeprefix("data: "))
                    async for part in response.body_iterator
                    if part.startswith("data: ")
                ]
                return events[0]

        # Complete non-ASCII name (precomposed NFC and decomposed NFD) preserves Alpha scope
        for phrasing in ("Describe Café Daisy", "Describe Cafe\u0301 Daisy"):
            with self.subTest(phrasing=phrasing):
                rq, scope = resolve_inventory_context(
                    phrasing, history, chunks, indexed_entities=state.inventory_entities
                )
                self.assertEqual(scope, {"100"})
                self.assertIn("stock", rq.lower())
                ev = asyncio.run(run_chat(phrasing))
                self.assertEqual([s["title"] for s in ev["sources"]], ["Alpha Database stock"])

        # Partial non-ASCII or ASCII component alone does NOT inherit Alpha
        for partial in ("Describe Café", "Describe Daisy", "Describe Café notebook export"):
            with self.subTest(partial=partial):
                rq, scope = resolve_inventory_context(
                    partial, history, chunks, indexed_entities=state.inventory_entities
                )
                self.assertEqual(rq, partial)
                self.assertIsNone(scope)
        ev_export = asyncio.run(run_chat("Describe Café notebook export"))
        self.assertEqual([s["title"] for s in ev_export["sources"]], ["Café Export Guide"])
