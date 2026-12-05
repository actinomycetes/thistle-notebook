"""Inventory provenance and deterministic freezer-box coordinates."""

import re
from datetime import date, datetime
from urllib.parse import unquote, unquote_plus, urlsplit


INVENTORY_TITLE = re.compile(r"database|\border\s+requests?\b|\bpurchased\s+items\b", re.I)
LOOKUP = re.compile(
    r"\b(?:databases?|inventory|stock|freezer|box(?:es)?\d*|rack|slots?|vials?|stored|storage|locations?|purchased|"
    r"order request|where (?:can I |to )?find)\b", re.I,
)
PAGE_LINK_ID = re.compile(r"(?:/pages/|[?&]pageId=)(\d+)\b", re.I)
DISPLAY_LINK = re.compile(
    r"""https?://[^\s<>\[\]"`]+|(?<![\w:/])/(?:[^\s<>\[\]"`]*/)?display/[^\s<>\[\]"`]+""", re.I,
)
DISPLAY_PATH = re.compile(r"(?:^|/)display/([^/]+)/([^/]+)/?$")
ITEM_ID = re.compile(r"\bC\d{4,}\b", re.I)
LOCATION = re.compile(r"(?<![\w-])(RZ\d+)[_-]L(\d+)[_-](100|0[1-9]|[1-9]\d?)(?![\w-])", re.I)
BATCH_LINE = re.compile(
    r"^Item (C\d{4,}) \| Worksheet row (\d+) \| Batch ([^|\n]+) \| "
    r"Locations: ([^|\n]+?)( \| Usage: Do not use)?$", re.M,
)
STORAGE_ROW = re.compile(r"\bbox[\s_-]*\d+\b|\b(?:rack|storage location|freezer)\b\s*[:)]", re.I)
STORAGE_QUERY = re.compile(
    r"\b(?:stored|storage|locations?)\b|"
    r"\b(?:what|which)\s+(?:box(?:es)?|freezer|rack|slots?)\b|"
    r"\b(?:find|show|locate)\s+[^.!?]{0,60}\b(?:box(?:es)?|rack|slots?)\b", re.I,
)
DATE_TEXT = re.compile(r"\d{1,2}/\d{1,2}/\d{4}|\d{4}-\d{2}-\d{2}")
INVENTORY_SECTION = "Inventory locations · "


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


def _batch_date(value):
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if not isinstance(value, str) or not DATE_TEXT.fullmatch(value.strip()):
        return None
    value = value.strip()
    try:
        return (datetime.strptime(value, "%d/%m/%Y").date() if "/" in value else date.fromisoformat(value)).isoformat()
    except ValueError:
        return None


class BatchRows:
    """Carry an identifier over adjacent dated continuation rows within one sheet."""

    def __init__(self):
        self.item = ""
        self.lines = []

    def add(self, index, values):
        first = str(values[0] or "").strip() if values else ""
        second = values[1] if len(values) > 1 else None
        if first:
            self.item = first.upper() if ITEM_ID.fullmatch(first) else ""
        elif second is not None and str(second).strip() and _batch_date(second) is None:
            self.item = ""
        if not any(value is not None and str(value).strip() for value in values):
            self.item = ""
        if not self.item:
            return
        cells = [str(value).strip() for value in values if value is not None]
        positions = [cell.upper() for cell in cells if LOCATION.fullmatch(cell)]
        batch = next((batch for value in values if (batch := _batch_date(value))), None)
        if positions and (first or batch):
            batch = batch or "date unspecified"
            restriction = " | Usage: Do not use" if any(re.search(r"\bdo not use\b", cell, re.I) for cell in cells) else ""
            for start in range(0, len(positions), 32):
                self.lines.append(
                    f"Item {self.item} | Worksheet row {index} | Batch {batch} | "
                    f"Locations: {', '.join(positions[start:start + 32])}{restriction}"
                )


def _page_ids(chunk):
    return {
        chunk.get("source_id", ""),
        chunk.get("parent_id", ""),
        *chunk.get("ancestor_ids", "").split(","),
        *chunk.get("inventory_scopes", "").split(","),
    }


def _display_key(url):
    try:
        parsed = urlsplit(url)
        match = DISPLAY_PATH.search(parsed.path)
        if match:
            space, title = match.groups()
            return parsed.netloc.casefold(), unquote(space), unquote_plus(title)
    except ValueError:
        pass
    return None


def _link_target(query, match):
    """Preserve path punctuation inside a URL and strip a matching outer delimiter."""
    token = match.group()
    opener = query[match.start() - 1] if match.start() else ""
    if opener == "(":
        depth = 0
        for index, char in enumerate(token):
            if char == "(":
                depth += 1
            elif char == ")":
                if depth == 0:
                    return token[:index]
                depth -= 1
    elif opener == "'":
        closer = token.rfind("'")
        if closer >= 0 and re.fullmatch(r"[,.;:!?)]*", token[closer + 1:]):
            return token[:closer]
    return token


def inventory_scope(query, chunks):
    """Return matched pages, an empty set for unresolved links, or None for unscoped searches."""
    linked = set(PAGE_LINK_ID.findall(query))
    displays = {key for match in DISPLAY_LINK.finditer(query) if (key := _display_key(_link_target(query, match)))}
    if not linked and not displays and not (LOOKUP.search(query) or ITEM_ID.search(query)):
        return None
    words = " " + " ".join(re.findall(r"\w+", query.casefold())) + " "
    linked_scopes = set()
    found_displays = set()
    display_scopes = set()
    named_scopes = set()
    named_ancestors = set()
    seen = set()
    for chunk in chunks:
        if not chunk.get("inventory_scopes"):
            continue
        if linked:
            linked_scopes.update(linked.intersection(_page_ids(chunk)))
        source_id = chunk.get("source_id", "")
        if source_id.isdigit() and source_id not in seen:
            seen.add(source_id)
            if displays and (key := _display_key(chunk["url"])):
                relative = ("", *key[1:])
                matches = displays.intersection({key, relative})
                if matches:
                    found_displays.update(matches)
                    display_scopes.add(source_id)
            title = " ".join(re.findall(r"\w+", chunk["title"].casefold()))
            if title and f" {title} " in words:
                named_scopes.add(source_id)
                named_ancestors.update(_page_ids(chunk) - {source_id})
    if linked or displays:
        if linked_scopes == linked and found_displays == displays:
            return linked_scopes | display_scopes
        return set()
    return named_scopes - named_ancestors or None


def in_inventory_scope(chunk, scope):
    return bool(chunk.get("inventory_scopes")) and (scope is None or not scope.isdisjoint(_page_ids(chunk)))


def inventory_hits(query, chunks, sparse_scores, limit, *, scope=None):
    """Reserve results for inventory evidence while retaining general experiment context."""
    ids = {match.group().upper() for match in ITEM_ID.finditer(query)}
    scope = inventory_scope(query, chunks) if scope is None else scope
    if scope is None and not ids and not LOOKUP.search(query):
        return []
    storage = bool(STORAGE_QUERY.search(query))
    exact = []
    ranked = []
    for index, chunk in enumerate(chunks):
        if not in_inventory_scope(chunk, scope):
            continue
        text = chunk["text"]
        if ids and chunk["section"].startswith(INVENTORY_SECTION):
            if any(row[0] in ids for row in BATCH_LINE.findall(text)):
                exact.append(index)
                continue
        score = float(sparse_scores[index]) if sparse_scores is not None else 0
        if score > 0:
            ranked.append((index, storage and bool(STORAGE_ROW.search(text) or LOCATION.search(text)), score))
    if exact:
        return exact[:limit]
    return [index for index, _, _ in sorted(ranked, key=lambda row: (row[1], row[2]), reverse=True)[:limit]]


def boxes_for_query(query, chunks):
    """Group positions from matching source rows. Model output never supplies coordinates."""
    ids = {m.group().upper() for m in ITEM_ID.finditer(query)}
    if not ids:
        return []
    scope = inventory_scope(query, chunks)
    boxes = {}
    for hit in chunks:
        if not in_inventory_scope(hit, scope) or not hit.get("parent_id") or not hit["section"].startswith(INVENTORY_SECTION):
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
