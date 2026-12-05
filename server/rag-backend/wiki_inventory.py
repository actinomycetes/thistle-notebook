"""Inventory provenance and deterministic freezer-box coordinates."""

import re
from datetime import date, datetime


INVENTORY_TITLE = re.compile(r"database|\border\s+requests?\b|\bpurchased\s+items\b", re.I)
LOOKUP = re.compile(
    r"\b(?:databases?|inventory|stock|freezer|box\d*|rack|slot|vials?|stored|storage|purchased|"
    r"order request|where (?:can I |to )?find)\b", re.I,
)
PAGE_LINK_ID = re.compile(r"(?:/pages/|[?&]pageId=)(\d+)\b", re.I)
ITEM_ID = re.compile(r"\bC\d{4,}\b", re.I)
LOCATION = re.compile(r"(?<![\w-])(RZ\d+)[_-]L(\d+)[_-](100|0[1-9]|[1-9]\d?)(?![\w-])", re.I)
BATCH_LINE = re.compile(
    r"^Item (C\d{4,}) \| Worksheet row (\d+) \| Batch ([^|\n]+) \| "
    r"Locations: ([^|\n]+?)( \| Usage: Do not use)?$", re.M,
)
STORAGE_ROW = re.compile(r"\bbox[\s_-]*\d+\b|\b(?:rack|storage location|freezer)\b\s*[:)]", re.I)
DATE_TEXT = re.compile(r"\d{1,2}/\d{1,2}/\d{4}|\d{4}-\d{2}-\d{2}")


def inventory_scopes(page, pages_by_id):
    """List applicable inventory roots from most specific to most general."""
    candidates = [page, *reversed(page.get("ancestors") or [])]
    roots = []
    for node in candidates:
        key = str(node.get("id", ""))
        title = pages_by_id.get(key, node).get("title", "")
        if re.fullmatch(r"\d+", key) and INVENTORY_TITLE.search(title):
            if key not in roots:
                roots.append(key)
    return roots


class BatchRows:
    """Carry an identifier over adjacent dated continuation rows within one sheet."""

    def __init__(self):
        self.item = ""
        self.lines = []

    def add(self, index, values):
        first = str(values[0] or "").strip() if values else ""
        if first:
            self.item = first.upper() if ITEM_ID.fullmatch(first) else ""
        elif len(values) > 1 and values[1] is not None and str(values[1]).strip():
            self.item = ""
        if not any(value is not None and str(value).strip() for value in values):
            self.item = ""
        if not self.item:
            return
        cells = [str(value).strip() for value in values if value is not None]
        positions = [cell.upper() for cell in cells if LOCATION.fullmatch(cell)]
        dates = [value.date().isoformat() if isinstance(value, datetime) else value.isoformat()
                 for value in values if isinstance(value, date)]
        if not dates:
            dates = [cell for cell in cells if DATE_TEXT.fullmatch(cell)]
        if positions and (first or dates):
            batch = dates[0] if dates else "date unspecified"
            restriction = " | Usage: Do not use" if any(re.search(r"\bdo not use\b", cell, re.I) for cell in cells) else ""
            for start in range(0, len(positions), 32):
                self.lines.append(
                    f"Item {self.item} | Worksheet row {index} | Batch {batch} | "
                    f"Locations: {', '.join(positions[start:start + 32])}{restriction}"
                )


def inventory_hits(query, chunks, sparse_scores, limit):
    """Reserve results for inventory evidence while retaining general experiment context."""
    ids = {match.group().upper() for match in ITEM_ID.finditer(query)}
    linked_pages = set(PAGE_LINK_ID.findall(query))
    if not ids and not linked_pages and not LOOKUP.search(query):
        return []
    query_text = " ".join(re.findall(r"\w+", query.casefold()))
    named_scopes = {
        ch["source_id"] for ch in chunks
        if ch.get("source_id") in (ch.get("inventory_scopes") or "").split(",")
        and (ch["source_id"] in linked_pages
             or " " + " ".join(re.findall(r"\w+", ch["title"].casefold())) + " " in f" {query_text} ")
    }
    exact = []
    ranked = []
    for index, chunk in enumerate(chunks):
        scopes = (chunk.get("inventory_scopes") or "").split(",")
        if not scopes[0] or (named_scopes and named_scopes.isdisjoint(scopes)):
            continue
        text = chunk["text"]
        if ids and chunk["section"].startswith("Inventory locations ·"):
            if any(row[0] in ids for row in BATCH_LINE.findall(text)):
                exact.append(index)
                continue
        score = float(sparse_scores[index]) if sparse_scores is not None else 0
        if score > 0:
            ranked.append((index, bool(STORAGE_ROW.search(text) or LOCATION.search(text)), score))
    if exact:
        return exact[:limit]
    return [index for index, _, _ in sorted(ranked, key=lambda row: (row[1], row[2]), reverse=True)[:limit]]


def boxes_for_hits(query, hits):
    """Group positions from matching source rows. Model output never supplies coordinates."""
    ids = {m.group().upper() for m in ITEM_ID.finditer(query)}
    if not ids:
        return []
    boxes = {}
    for hit in hits:
        if not hit.get("inventory_scopes") or not hit.get("parent_id") or not hit["section"].startswith("Inventory locations ·"):
            continue
        for item, _, batch, codes, restriction in BATCH_LINE.findall(hit["text"]):
            if item not in ids:
                continue
            for match in LOCATION.finditer(codes):
                rack, level, slot = match.groups()
                slot = int(slot)
                if not 1 <= slot <= 100:
                    continue
                key = (item, rack, int(level), batch, hit["url"], hit["section"], bool(restriction))
                boxes.setdefault(key, set()).add(slot)
    return [
        {"item": item, "rack": rack, "level": level, "batch": batch, "url": url,
         "sheet": sheet, "restricted": restricted, "slots": sorted(slots)}
        for (item, rack, level, batch, url, sheet, restricted), slots in sorted(boxes.items())
    ]
