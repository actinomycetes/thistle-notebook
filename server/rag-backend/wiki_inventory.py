"""Inventory provenance and deterministic freezer-box coordinates."""

import re
import unicodedata
from datetime import date, datetime
from urllib.parse import unquote, unquote_plus, urlsplit


INVENTORY_TITLE = re.compile(r"database|\border\s+requests?\b|\bpurchased\s+items\b", re.I)
LOOKUP = re.compile(
    r"\b(?:databases?|inventory|stocks?(?!\s+solutions?\b)|freezer|box(?:es)?\d*|rack|slots?|vials?|stored|storage|locations?|purchased|"
    r"order request|where (?:can I |to )?find)\b", re.I,
)
PAGE_LINK_ID = re.compile(r"(?:/pages/|[?&]pageId=)(\d+)\b", re.I)
DISPLAY_LINK = re.compile(
    r"""https?://[^\s<>\[\]"`]+|(?<![\w:/])/(?:[^\s<>\[\]"`]*/)?display/[^\s<>\[\]"`]+""", re.I,
)
DISPLAY_PATH = re.compile(r"(?:^|/)display/([^/]+)/([^/]+)/?$")
ATTACHMENT_DOWNLOAD_LINK = re.compile(
    r"""(?:https?://[^\s<>\[\]"`]*|(?<![\w:/])/(?:[^\s<>\[\]"`]*)?)download/attachments/\d+/[^\s<>\[\]"`]+""",
    re.I,
)
ATTACHMENT_DOWNLOAD_PATH = re.compile(r"(?:^|/)download/attachments/(\d+)/([^/]+)/?$", re.I)
PREVIEW_ATTACHMENT_RE = re.compile(r"[?&]preview=(?:%2F|/)(\d+)(?:%2F|/)([A-Za-z0-9_-]+)(?:%2F|/)([^&#\s]+)", re.I)
_SPREADSHEET_FILE = re.compile(r"(?<=[\w)\]-])\.(?:xlsx|xlsm|xls|csv|tsv)(?![\w-])(?!\.\w)", re.I)
_QUOTED_WORKBOOK_RE = re.compile(
    r"""(?:"(?P<dq>[^"\r\n]+?\.(?:xlsx|xlsm|xls|csv|tsv))[.?!]?"|"""
    r"""(?<!\w)'(?P<sq>[^'\r\n]+?\.(?:xlsx|xlsm|xls|csv|tsv))[.?!]?'|"""
    r"""`(?P<bq>[^`\r\n]+?\.(?:xlsx|xlsm|xls|csv|tsv))[.?!]?`|"""
    r"""\u201c(?P<cdq>[^\u201d\r\n]+?\.(?:xlsx|xlsm|xls|csv|tsv))[.?!]?\u201d|"""
    r"""(?<!\w)\u2018(?P<csq>[^\u2019\r\n]+?\.(?:xlsx|xlsm|xls|csv|tsv))[.?!]?\u2019)""",
    re.I,
)
_SENTENCE_BOUNDARY_RE = re.compile(r'(?:[?!"\u201c\u201d]|\.(?=\s))')
_LEADING_SEP_RE = re.compile(r"^[,\s;]+")
_LABEL_PREFIX_RE = re.compile(
    r"^(?:file|filename|workbook|spreadsheet|sheet|worksheet|attachment|document|see)\s*:\s+",
    re.I,
)
_LEADING_DET_RE = re.compile(
    r"^(?:the|this|that|our|my|your)\s+"
    r"(?:(?:attached|linked|indexed)\s+)?"
    r"(?:(?:excel|spreadsheet|workbook|file|sheet|worksheet|attachment|document)\s+)?",
    re.I,
)
_CONNECTOR_PREFIX_RE = re.compile(r"^(?:and|or|vs\.?|versus|with|plus|&)\s+", re.I)
_DIRECT_WORKBOOK_CMD_RE = re.compile(
    r"^(?:(?:please|pls|kindly),?\s+)?"
    r"(?:(?:can|could|would|will)\s+you\s+)?"
    r"(?:(?:please|pls|kindly),?\s+)?"
    r"(?:"
    r"summarize|summarise|describe|explain|review|analyze|analyse|inspect|examine|"
    r"check|verify|audit|validate|read|open|view|compare|diff|contrast|"
    r"print|dump|export|parse|use|using|see|consult|reference|load|cite|quote"
    r")\s+"
    r"(?:(?:in|from|on|of|about|for)\s+)?",
    re.I,
)
_SEARCH_WORKBOOK_CMD_RE = re.compile(
    r"^(?:(?:please|pls|kindly),?\s+)?"
    r"(?:(?:can|could|would|will)\s+you\s+)?"
    r"(?:(?:please|pls|kindly),?\s+)?"
    r"(?:find|locate|look\s+up|lookup|search(?:\s+for)?|query|extract|list|show(?:\s+me)?|"
    r"display|fetch|get|give\s+me|tell\s+me\s+about|scan)\s+",
    re.I,
)
_SEARCH_PREPOSITION_RE = re.compile(r"(?<=\s)(?:in|into|inside|within|from)\s+", re.I)
_INLINE_TARGET_INTRO_RE = re.compile(
    r"(?:^|(?<=\s))(?:in|into|inside|within|from|of|about|for|via|per|using|on|"
    r"does|do|did|is|are|was|were|have|has|had)\s+",
    re.I,
)
_PROTOCOL_OR_RECIPE_CUE = re.compile(
    r"\b(?:protocols?|proto[\s-]?cols?|proto\s+ol|sops?|procedures?|workflows?|recipes?|methods?|"
    r"working\s+solutions?|stock\s+solutions?|reconstitut\w*|dissolv\w*|dilut\w*|aliquot\w*|"
    r"reactivat\w*|propagat\w*|transfect\w*|transduc\w*|passaging|cryopreserv\w*|subcultur\w*|"
    r"miniprep|midiprep|maxiprep|western\s+blot|elisa|stain\w*|fix\w*|lyse|lysis|purif\w*|infect\w*)\b|"
    r"\bhow\s+(?:do\s+i|to|should\s+i|can\s+i)\s+(?:prepare|make|culture|grow|seed|split|harvest|freeze|thaw|treat|stimulate)\b",
    re.I,
)
_CATALOG_SUBJECT = (
    r"(?:plasmids?|vectors?|constructs?|cell\s*lines?|cells|bacteri(?:a|al\s+strains?)|strains?|clones?|glycerol\s+stocks?)"
)
CATALOG_LOOKUP = re.compile(
    rf"\b(?:do\s+we\s+have|have\s+we\s+got|is\s+there\s+(?:a|any)|which|what|list|show|find|look\s+up|search|check|"
    rf"tell\s+me\s+about|details?\s+(?:of|for|on|about)|info(?:rmation)?\s+(?:on|about|for)|entry|entries|records?)\b"
    rf"[^.?!]{{0,70}}\b{_CATALOG_SUBJECT}\b|"
    rf"\b{_CATALOG_SUBJECT}\b[^.?!]{{0,60}}\b(?:antibiotic|resistance|selection|marker|backbone|insert|promoter|"
    rf"host\s+strain|origin|source|passage|mycoplasma|medium|media|parental|catalog(?:ue)?|list|sheet|excel|xlsx)\b|"
    rf"\b(?:antibiotic|resistance|selection\s+marker|backbone|insert|promoter|host\s+strain|origin|source|"
    rf"passage|mycoplasma|medium|media|parental)\b[^.?!]{{0,60}}\b{_CATALOG_SUBJECT}\b|"
    rf"\b[\w\s.-]+\.(?:xlsx|xlsm|xls)\b",
    re.I,
)
_PLASMID_DOMAIN_QUERY = re.compile(
    r"\b(?:plasmids?|vectors?|constructs?|bacteri(?:a|al\s+strains?)|e\.?\s*coli|glycerol\s+stocks?|"
    r"backbones?|antibiotic(?:\s+resistance)?|resistance\s+markers?|promoters?|inserts?|p[A-Z]{1,4}[-_]?\d{2,})\b",
    re.I,
)
_CELL_DOMAIN_QUERY = re.compile(
    r"\b(?:cell\s*lines?|cells|passages?|mycoplasma|parental|wild[- ]?type|unmodified|untransduced)\b",
    re.I,
)
_PLASMID_DOMAIN_TITLE = re.compile(r"\b(?:plasmids?|bacteri\w*|strains?|vectors?)\b", re.I)
_CELL_DOMAIN_TITLE = re.compile(r"\bcells?\b", re.I)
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
_CELL_VALUE = re.compile(r":\s*([^|\n]+?)\s*(?=\||$)")
_FIELD_SEGMENT = re.compile(
    r"^\s*(?:-\s*)?(?:[A-Z]{1,3}\s*\(([^)]+)\)|\*\*([^*:]+)\*\*|([^:()|*]+?))\s*:\s*(.+?)\s*$"
)
_IDENTITY_HEADER = re.compile(
    r"^(?:id|item(?:\s+id|\s+name|\s+no\.?|\s+#)?|cell(?:\s+line)?(?:\s+name|\s+id|\s+no\.?|\s+#|\s+number|\s+code)?|"
    r"line(?:\s+name)?|name|alias(?:es)?|synonym(?:s)?|strain(?:\s+name|\s+id)?|"
    r"bacteri(?:a|al\s+strain)(?:\s+name|\s+id)?|host(?:\s+strain)?|"
    r"plasmid(?:\s+name|\s+id|\s+no\.?|\s+#|\s+number|\s+code)?|"
    r"construct(?:\s+name|\s+id)?|vector(?:\s+name|\s+id)?|backbone|insert|"
    r"reagent(?:\s+name)?|sample(?:\s+name|\s+id)?|stock(?:\s+name|\s+id)?|clone(?:\s+name|\s+id)?|"
    r"antibody(?:\s+name)?|primer(?:\s+name|\s+id)?|oligo(?:\s+name|\s+id)?|"
    r"gene(?:\s+name)?|target(?:\s+name)?|code|label|no\.?|number|#|title)$",
    re.I,
)
_NEGATION_CLAUSE = re.compile(
    r"\b(?:without\b[^.?!,;]*|not\s+(?:carrying|expressing|containing|modified|infected|transduced)\b[^.?!,;]*|"
    r"no\s+(?:over[- ]?express\w*|transgenes?|modifications?|vectors?|inserts?)\b[^.?!,;]*)",
    re.I,
)
_FOLLOWUP_INVENTORY_CUE = re.compile(
    r"\b(?:entry|entries|row|rows|cell\s*lines?|cells|strains?|plasmids?|constructs?|vectors?|"
    r"batches?|passages?|raw|parental|wild[- ]?type|unmodified|untransduced)\b",
    re.I,
)
_EXPLICIT_CONTINUATION = re.compile(
    r"^\s*(?:what|how)\s+about\b|\bthe\s+same\b",
    re.I,
)
_LOOSE_FOLLOWUP_ELLIPSIS = re.compile(
    r"^\s*(?:and|also)\b|\b(?:those|them)\b|\b(?:the\s+(?:\w+\s+)?one|ones)\b(?!\s+[a-z])",
    re.I,
)
_SELF_CONTAINED_QUESTION = re.compile(
    r"^\s*(?:(?:please|could\s+you|can\s+you)\s+)*(?:how\s+(?:do|to|can|should)|why\b|explain\b|describe\b)",
    re.I,
)
_BIO_ID_SHAPE = re.compile(r"\d|[-_]|[A-Z]{2,}")
_QUERY_TOKEN_RE = re.compile(r"[^\W_](?:[^\W_]|[-_.])*")
_QUERY_STOPWORDS = frozenset({
    "a", "about", "an", "and", "antibiotic", "any", "are", "at", "backbone", "bacteria", "bacterial",
    "box", "boxes", "can", "carries", "carry", "carrying", "cell", "cells", "check", "clone", "clones",
    "construct", "constructs", "database", "databases", "details", "do", "does", "entries", "entry",
    "excel", "express", "expresses", "expressing", "find", "for", "freezer", "from", "full", "genes",
    "glycerol", "have", "host", "how", "i", "in", "info", "information", "insert", "inventory", "is",
    "it", "lab", "line", "lines", "list", "locate", "location", "locations", "marker", "markers", "me",
    "media", "medium", "my", "mycoplasma", "no", "not", "of", "on", "only", "or", "order", "origin",
    "our", "parental", "passage", "passages", "plasmid", "plasmids", "promoter", "rack", "raw",
    "record", "recorded", "records", "resistance", "row", "rows", "search", "selection", "sheet",
    "show", "slot", "slots", "source", "stock", "stocks", "storage", "stored", "strain", "strains",
    "tank", "tell", "the", "their", "them", "there", "these", "this", "those", "to", "unmodified",
    "use", "uses", "using", "vector", "vectors", "vial", "vials", "want", "we", "what", "where",
    "which", "wiki", "wild", "wildtype", "with", "without", "worksheet", "wt", "xls", "xlsm", "xlsx",
})


def is_catalog_lookup(query):
    """Return True when a non-protocol query asks about plasmid, cell-line, or bacterial catalog records."""
    raw = str(query or "")
    if not raw or _PROTOCOL_OR_RECIPE_CUE.search(raw):
        return False
    return bool(CATALOG_LOOKUP.search(raw))


def has_explicit_workbook_request(query):
    """Return True when `query` explicitly links an attachment download URL or names a workbook file."""
    raw = str(query or "")
    return bool(ATTACHMENT_DOWNLOAD_LINK.search(raw) or _QUOTED_WORKBOOK_RE.search(raw) or _SPREADSHEET_FILE.search(raw))


def _is_spreadsheet_chunk(chunk):
    section = str(chunk.get("section", ""))
    if section.startswith(("Worksheet ", INVENTORY_SECTION, "Table")):
        return True
    return bool(_SPREADSHEET_FILE.search(str(chunk.get("title", ""))))


def _chunk_attachment_filename(chunk):
    title = str(chunk.get("title", ""))
    if " — " in title:
        name = title.split(" — ", 1)[1].strip()
        if name:
            return unicodedata.normalize("NFKC", name).casefold()
    url = str(chunk.get("url", ""))
    m = PREVIEW_ATTACHMENT_RE.search(url)
    if m:
        return unicodedata.normalize("NFKC", unquote_plus(m.group(3))).strip().casefold()
    return ""


def _download_key(url):
    try:
        parsed = urlsplit(url)
        match = ATTACHMENT_DOWNLOAD_PATH.search(parsed.path)
        if match:
            page_id, raw_name = match.groups()
            name = unicodedata.normalize("NFKC", unquote(raw_name)).strip().casefold()
            if name:
                return parsed.netloc.casefold(), page_id, name
    except ValueError:
        pass
    return None


def _domain_preference(query):
    """Return 'plasmid', 'cell', or None when an unscoped lookup targets a specific inventory domain."""
    has_plasmid = bool(_PLASMID_DOMAIN_QUERY.search(query))
    has_cell = bool(_CELL_DOMAIN_QUERY.search(query))
    if has_plasmid and not has_cell:
        return "plasmid"
    if has_cell and not has_plasmid:
        return "cell"
    return None


def _chunk_matches_domain(chunk, domain):
    if not domain:
        return False
    title = str(chunk.get("title", ""))
    if domain == "plasmid":
        return bool(_PLASMID_DOMAIN_TITLE.search(title))
    if domain == "cell":
        return bool(_CELL_DOMAIN_TITLE.search(title))
    return False


def _compact_id(text):
    normalized = unicodedata.normalize("NFKC", str(text or ""))
    return re.sub(r"[-_\s]+", "", normalized).casefold()


def _query_tokens(text):
    normalized = unicodedata.normalize("NFKC", str(text or ""))
    return [tok.strip("._-") for tok in _QUERY_TOKEN_RE.findall(normalized) if tok.strip("._-")]


def _matched_entity_spans(text, target_entities, max_words=6):
    """Match complete 1..max_words contiguous token phrases against `target_entities` on token boundaries."""
    if not target_entities:
        return set()
    tokens = _query_tokens(text)
    matched = set()
    n = len(tokens)
    for i in range(n):
        parts = []
        for j in range(i, min(n, i + max_words)):
            parts.append(tokens[j])
            compact = _compact_id(" ".join(parts))
            if compact in target_entities:
                matched.add(compact)
    return matched


def _query_entity_keys(query, max_words=4):
    """Extract normalized 1..max_words biological/entity phrase keys from a lookup query."""
    tokens = _query_tokens(query)
    keys = []
    seen = set()
    n = len(tokens)
    for i in range(n):
        first = tokens[i]
        if first.casefold() in _QUERY_STOPWORDS:
            continue
        parts = []
        for j in range(i, min(n, i + max_words)):
            tok = tokens[j]
            parts.append(tok)
            if tok.casefold() in _QUERY_STOPWORDS:
                continue
            compact = _compact_id(" ".join(parts))
            if len(compact) < 3 or compact.isdigit() or compact in _QUERY_STOPWORDS:
                continue
            if compact not in seen:
                seen.add(compact)
                keys.append(compact)
    return keys


def indexed_inventory_entities(chunks):
    """Build a per-index-generation set of item IDs and recognized name/alias column values."""
    values = set()
    for chunk in chunks or ():
        if not chunk.get("inventory_scopes"):
            continue
        text = chunk.get("text") or ""
        for match in ITEM_ID.finditer(text):
            values.add(_compact_id(match.group()))
        for line in text.splitlines():
            if line.lstrip().startswith("#"):
                continue
            for segment in line.split("|"):
                m = _FIELD_SEGMENT.match(segment)
                if not m:
                    continue
                header = (m.group(1) or m.group(2) or m.group(3) or "").strip()
                if not header or not _IDENTITY_HEADER.fullmatch(header):
                    continue
                raw_val = m.group(4).strip()
                if not raw_val:
                    continue
                for part in re.split(r"[,;]", raw_val):
                    val = _compact_id(part)
                    if len(val) >= 3 and not val.isdigit() and val not in _QUERY_STOPWORDS:
                        values.add(val)
    return frozenset(values)


def _grounded_inventory_entities(text, indexed_values=None):
    """Return entity keys from `text` grounded in actual item IDs or complete indexed name/alias phrases."""
    entities = set()
    for match in ITEM_ID.finditer(text or ""):
        entities.add(_compact_id(match.group()))
    if indexed_values is not None:
        entities.update(_matched_entity_spans(text, indexed_values))
    else:
        for clean in _query_tokens(text):
            if _BIO_ID_SHAPE.search(clean):
                compact = _compact_id(clean)
                if len(compact) >= 3 and not compact.isdigit() and compact not in _QUERY_STOPWORDS:
                    entities.add(compact)
    return entities


def _exact_cell_matched_keys(text, entity_keys):
    """Return the subset of `entity_keys` matching a complete cell value in `text`."""
    if not entity_keys:
        return set()
    wanted = set(entity_keys)
    matched = set()
    for match in _CELL_VALUE.finditer(text or ""):
        raw_cell = match.group(1)
        val = _compact_id(raw_cell)
        if val and val in wanted:
            matched.add(val)
            continue
        if "," in raw_cell or ";" in raw_cell:
            for part in re.split(r"[,;]", raw_cell):
                part_val = _compact_id(part)
                if part_val and part_val in wanted:
                    matched.add(part_val)
    return matched


def _chunk_has_exact_cell_match(text, entity_keys):
    return bool(_exact_cell_matched_keys(text, entity_keys))


def _strip_negation_for_search(raw):
    cleaned = _NEGATION_CLAUSE.sub(" ", raw)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ,;:")
    if len(_query_entity_keys(cleaned)) == 0 and len(cleaned.split()) < 2:
        return raw
    return cleaned


def _history_turns_by_role(history, target_role):
    turns = []
    for item in history or ():
        role = item.get("role") if isinstance(item, dict) else getattr(item, "role", None)
        content = item.get("content") if isinstance(item, dict) else getattr(item, "content", "")
        if role == target_role and str(content or "").strip():
            turns.append(str(content).strip())
    return turns


def _history_user_turns(history):
    return _history_turns_by_role(history, "user")


def _is_inventory_followup(raw, prior_entities=()):
    """Return True only when `raw` genuinely continues an earlier inventory lookup."""
    if _PROTOCOL_OR_RECIPE_CUE.search(raw) and not (LOOKUP.search(raw) or ITEM_ID.search(raw)):
        return False
    if (
        LOOKUP.search(raw)
        or ITEM_ID.search(raw)
        or is_catalog_lookup(raw)
        or _FOLLOWUP_INVENTORY_CUE.search(raw)
        or _EXPLICIT_CONTINUATION.search(raw)
    ):
        return True
    if prior_entities and _matched_entity_spans(raw, prior_entities):
        return True
    if _SELF_CONTAINED_QUESTION.search(raw):
        return False
    if _LOOSE_FOLLOWUP_ELLIPSIS.search(raw):
        return True
    words = _query_tokens(raw)
    return 1 <= len(words) <= 2 and bool(_query_entity_keys(raw)) and any(_BIO_ID_SHAPE.search(w) for w in words)


_BACKREF_CUE = re.compile(
    r"\b(?:those|them|these|the\s+same)\b|"
    r"\b(?:that|this)\s+(?:cell(?:\s+line)?|plasmid|vector|construct|strain|bacteria|line|one)\b|"
    r"\b(?:mentioned|above|earlier|from\s+(?:the|that)\s+protocol)\b",
    re.I,
)


def _assistant_grounded_entities(history, indexed_values):
    if not history or not indexed_values:
        return []
    prior_assistant = _history_turns_by_role(history, "assistant")
    if not prior_assistant:
        return []
    return sorted(_grounded_inventory_entities(prior_assistant[-1], indexed_values))


def _eligible_inventory_ids(chunk):
    """Return IDs for an inventory chunk from its first inventory root onward (never ordinary ancestors above it)."""
    ids = set()
    source_id = str(chunk.get("source_id", "")).strip()
    if source_id:
        ids.add(source_id)
    explicit_scopes = [s.strip() for s in str(chunk.get("inventory_scopes", "")).split(",") if s.strip()]
    ids.update(explicit_scopes)
    roots = set(explicit_scopes)
    ancestors = [a.strip() for a in str(chunk.get("ancestor_ids", "")).split(",") if a.strip()]
    root_pos = next((pos for pos, aid in enumerate(ancestors) if aid in roots), None)
    if root_pos is not None:
        ids.update(ancestors[root_pos:])
    parent_id = str(chunk.get("parent_id", "")).strip()
    if parent_id and (parent_id in roots or (root_pos is not None and parent_id in ancestors[root_pos:])):
        ids.add(parent_id)
    elif parent_id and not ancestors and roots:
        # Synthetic chunks that carry parent_id + inventory_scopes without ancestor_ids
        ids.add(parent_id)
    return ids


def resolve_inventory_context(query, history=(), chunks=(), *, indexed_entities=None):
    """Resolve retrieval query and applicable inventory scope once for both search and storage grids.

    - Determines inventory/follow-up intent BEFORE rewriting or stripping negation tails so
      independent questions keep their full original search text.
    - Preserves explicit scope changes and explicit unresolved links on the current turn.
    - Inherits explicit database scope across genuine inventory follow-ups (including repeated IDs
      and follow-ups without an ID).
    """
    raw = str(query or "").strip()
    if not raw:
        return raw, None

    has_explicit_link = bool(
        PAGE_LINK_ID.search(raw) or DISPLAY_LINK.search(raw) or ATTACHMENT_DOWNLOAD_LINK.search(raw)
    )
    current_scope = inventory_scope(raw, chunks) if chunks else None
    current_is_direct_inventory = bool(
        has_explicit_link or current_scope is not None or LOOKUP.search(raw) or ITEM_ID.search(raw) or is_catalog_lookup(raw)
    )
    indexed_values = indexed_entities if indexed_entities is not None else (indexed_inventory_entities(chunks) if chunks else None)

    if has_explicit_link or current_scope is not None:
        cleaned = _strip_negation_for_search(raw)
        if not _query_entity_keys(cleaned) and _BACKREF_CUE.search(raw):
            assistant_entities = _assistant_grounded_entities(history, indexed_values)
            if assistant_entities:
                cleaned = f"{cleaned} {' '.join(assistant_entities[:4])}".strip()
        return cleaned, current_scope

    prior_users = _history_user_turns(history)
    if not prior_users:
        return (_strip_negation_for_search(raw) if current_is_direct_inventory else raw), None

    saw_prior_inventory = False
    nearest_prior = ""
    inherited_scope = None
    prior_entities = set()
    for prior in reversed(prior_users):
        prior_scope = inventory_scope(prior, chunks) if chunks else None
        prior_is_inv = bool(
            LOOKUP.search(prior) or ITEM_ID.search(prior) or is_catalog_lookup(prior) or prior_scope is not None
        )
        if not prior_is_inv and not _is_inventory_followup(prior):
            break
        prior_entities.update(_grounded_inventory_entities(prior, indexed_values))
        if prior_is_inv:
            saw_prior_inventory = True
            if not nearest_prior:
                nearest_prior = prior
            if inherited_scope is None and prior_scope is not None:
                inherited_scope = prior_scope
        elif not nearest_prior:
            nearest_prior = prior

    if not saw_prior_inventory or not _is_inventory_followup(raw, prior_entities):
        if current_is_direct_inventory:
            cleaned = _strip_negation_for_search(raw)
            if not _query_entity_keys(cleaned) and _BACKREF_CUE.search(raw):
                assistant_entities = _assistant_grounded_entities(history, indexed_values)
                if assistant_entities:
                    cleaned = f"{cleaned} {' '.join(assistant_entities[:4])}".strip()
            return cleaned, None
        return raw, None

    # Confirmed inventory follow-up: now safe to strip biological exclusion tails for retrieval.
    cleaned = _strip_negation_for_search(raw)

    # Allow a follow-up that names a sibling/child inventory page without repeating "database"
    # (e.g. "Show the entry for Marigold in Blue cabinet") to override the prior scope.
    named_scope = inventory_scope(f"{cleaned} database", chunks) if chunks else None
    effective_scope = named_scope if named_scope is not None else inherited_scope

    current_has_inv_cue = bool(LOOKUP.search(cleaned) or ITEM_ID.search(cleaned))
    if current_has_inv_cue:
        if not _query_entity_keys(cleaned) and _BACKREF_CUE.search(raw):
            assistant_entities = _assistant_grounded_entities(history, indexed_values)
            if assistant_entities:
                cleaned = f"{cleaned} {' '.join(assistant_entities[:4])}".strip()
        return cleaned, effective_scope

    extra_entities = ""
    if not _query_entity_keys(cleaned):
        nearest_entities = sorted(_grounded_inventory_entities(nearest_prior, indexed_values))
        if not nearest_entities and _BACKREF_CUE.search(raw):
            nearest_entities = _assistant_grounded_entities(history, indexed_values)
        if nearest_entities:
            extra_entities = " " + " ".join(nearest_entities[:4])
    domain_hint = ""
    if effective_scope is None and _domain_preference(cleaned) is None:
        prior_domain = _domain_preference(nearest_prior)
        if prior_domain == "plasmid":
            domain_hint = " plasmid"
        elif prior_domain == "cell":
            domain_hint = " cell"
    retrieval_query = f"{cleaned}{extra_entities}{domain_hint} database stock storage location".strip()
    return retrieval_query, effective_scope


def build_retrieval_query(query, history=()):
    """Preserve prior inventory lookup context on follow-ups and strip negation tails for search."""
    retrieval_query, _scope = resolve_inventory_context(query, history, ())
    return retrieval_query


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


def _chunk_workbook_id(chunk):
    source_id = str(chunk.get("source_id", "")).strip()
    if source_id:
        return source_id
    title = str(chunk.get("title", "")).strip()
    url = str(chunk.get("url", "")).strip()
    return f"workbook:{url}|{title}" if (title or url) else ""


def _mask_spans(text, spans, *, fill="\n"):
    if not spans:
        return text
    chars = list(text)
    for start, end in spans:
        for pos in range(start, min(end, len(chars))):
            chars[pos] = fill
    return "".join(chars)


def _with_optional_determiner_stripped(candidate):
    """Return exact target first, plus a variant without a leading determiner/container phrase if present."""
    clean = candidate.strip()
    if not clean:
        return ()
    out = [clean]
    det = _LEADING_DET_RE.match(clean)
    if det:
        stripped = clean[det.end():].strip()
        if stripped and stripped != clean:
            out.append(stripped)
    return tuple(out)


def _parse_clause_targets(clause, *, allow_connector=True):
    """Parse exact filename target(s) from a single uncut clause without splitting internal punctuation."""
    # 1. Anchored single-target / connector command on the uncut clause:
    #    "Summarize Dept. Report.xlsx", "Summarize Inventory, Report.xlsx", "Compare <t1>", "and <t2>"
    if allow_connector:
        connector = _CONNECTOR_PREFIX_RE.match(clause)
        if connector:
            return _with_optional_determiner_stripped(clause[connector.end():])
    direct = _DIRECT_WORKBOOK_CMD_RE.match(clause)
    if direct:
        return _with_optional_determiner_stripped(clause[direct.end():])

    # 2. Anchored search/extraction command: "Find <item> in <target>" or "List <target>"
    search_cmd = _SEARCH_WORKBOOK_CMD_RE.match(clause)
    if search_cmd:
        after = clause[search_cmd.end():].strip()
        candidates = list(_with_optional_determiner_stripped(after))
        prep_matches = list(_SEARCH_PREPOSITION_RE.finditer(after))
        if prep_matches:
            tail = after[prep_matches[-1].end():].strip()
            for item in _with_optional_determiner_stripped(tail):
                if item not in candidates:
                    candidates.append(item)
        return tuple(candidates)

    # 3. Natural-language clause with preposition/auxiliary: "What is in <target>", "Does <target> ..."
    intro_matches = list(_INLINE_TARGET_INTRO_RE.finditer(clause))
    if intro_matches:
        tail = clause[intro_matches[-1].end():].strip()
        return _with_optional_determiner_stripped(tail)

    # 4. Explicit label prefix like "File: Dept. Report.xlsx"
    label = _LABEL_PREFIX_RE.match(clause)
    if label:
        return _with_optional_determiner_stripped(clause[label.end():])

    return ()


def _parse_bare_workbook_targets(segment, ext_start_in_segment, *, has_prev_ref=False):
    """Parse the exact requested unquoted filename target(s) from a query segment before consulting the index.

    Recognizes anchored commands on the uncut input (splitting only on mask/newline sentinels) so
    internal filename punctuation (`. `, `, `, `; `, `: `, `! `, `(v2)`, `[2026]`) is preserved intact,
    and also considers independently introduced commands after sentence boundaries when the full
    uncut candidate does not resolve (without ever accepting a bare suffix alone).
    """
    prefix_before_ext = segment[:ext_start_in_segment]
    nl_pos = prefix_before_ext.rfind("\n")
    if nl_pos >= 0:
        clause = segment[nl_pos + 1:].strip()
        has_prev_ref = True
    else:
        clause = segment.strip()

    if has_prev_ref:
        clause = _LEADING_SEP_RE.sub("", clause).strip()
    # Unwrap a leading open paren/bracket only when it wraps the entire target (no closing pair before ext).
    if clause.startswith("(") and ")" not in clause:
        clause = clause[1:].strip()
    elif clause.startswith("[") and "]" not in clause:
        clause = clause[1:].strip()
    if not clause:
        return ()

    candidates = []

    def add_candidates(items):
        for item in items:
            if item not in candidates:
                candidates.append(item)

    # First, prefer an exact match from the uncut input so internal filename punctuation
    # like "Dept. Report.xlsx" or "Inventory, Report.xlsx" wins intact.
    add_candidates(_parse_clause_targets(clause))

    # Next, consider independently introduced commands/clauses after a sentence boundary
    # (e.g. "I have a question. Summarize Report.xlsx." or "Summarize the totals. Use Report.xlsx.").
    # A bare suffix like "Report.xlsx" after "Jan." has no introducing command and is never added.
    ext_len = len(segment) - ext_start_in_segment
    clause_before_ext = clause[: max(0, len(clause) - ext_len)]
    for m in _SENTENCE_BOUNDARY_RE.finditer(clause_before_ext):
        sub_clause = clause[m.end():].strip()
        if sub_clause:
            allow_conn = m.group() in {'"', "\u201c", "\u201d"}
            add_candidates(_parse_clause_targets(sub_clause, allow_connector=allow_conn))

    if candidates:
        return tuple(candidates)

    # Standalone filename with no framing command (e.g. "Dept. Report.xlsx" or "Inventory, Report.xlsx")
    return _with_optional_determiner_stripped(clause)


def _match_workbook_requests(query, chunks, *, inventory_only=False):
    """Resolve explicit workbook download URLs and/or workbook filenames to matching workbook IDs.

    Returns a set of matched workbook IDs (empty set if any requested workbook is unresolved), or None
    when `query` makes no explicit workbook request.
    """
    raw = str(query or "")
    downloads = set()
    dl_spans = []
    invalid_download = False
    for match in ATTACHMENT_DOWNLOAD_LINK.finditer(raw):
        target = _link_target(raw, match)
        dl_spans.append((match.start(), match.start() + len(target)))
        key = _download_key(target)
        if key:
            downloads.add(key)
        else:
            invalid_download = True
    if invalid_download:
        return set()

    # Mask download URL spans first so URL-embedded filenames are validated strictly by URL
    # (host + exact parent_id + name), then extract and mask quoted filenames so quoted names
    # (e.g. "Spare Parts.xlsx" or "Lost Parts.xlsx") require an exact full-filename match.
    after_dl = _mask_spans(raw, dl_spans)
    quoted_names = set()
    quote_spans = []
    for qmatch in _QUOTED_WORKBOOK_RE.finditer(after_dl):
        raw_qname = next(val for val in qmatch.groupdict().values() if val is not None)
        qname = unicodedata.normalize("NFKC", raw_qname).strip().casefold()
        if qname:
            quoted_names.add(qname)
            quote_spans.append(qmatch.span())

    masked_raw = _mask_spans(after_dl, quote_spans)
    masked_query = unicodedata.normalize("NFKC", masked_raw).casefold()
    workbook_ext_matches = list(_SPREADSHEET_FILE.finditer(masked_query))
    if not downloads and not quoted_names and not workbook_ext_matches:
        return None

    # Parse every unquoted workbook target BEFORE consulting the index so missing multi-word
    # filenames (e.g. "Summarize Annual Inventory Report.xlsx.") never fall back to a shorter suffix.
    bare_target_groups = []
    prev_end = 0
    for ext_m in workbook_ext_matches:
        seg = masked_query[prev_end:ext_m.end()]
        targets = _parse_bare_workbook_targets(seg, ext_m.start() - prev_end, has_prev_ref=prev_end > 0)
        if not targets:
            return set()
        bare_target_groups.append(targets)
        prev_end = ext_m.end()

    found_downloads = set()
    download_scopes = set()
    filename_to_wbs = {}

    for chunk in chunks:
        if inventory_only and not chunk.get("inventory_scopes"):
            continue
        wb_id = _chunk_workbook_id(chunk)
        if not wb_id:
            continue
        fname = _chunk_attachment_filename(chunk)
        if not fname:
            continue
        if downloads:
            chunk_host = urlsplit(chunk.get("url", "")).netloc.casefold()
            parent_id = str(chunk.get("parent_id", ""))
            for dl_key in downloads:
                dl_host, dl_page, dl_name = dl_key
                if dl_name != fname or dl_page != parent_id:
                    continue
                if dl_host and chunk_host and dl_host != chunk_host:
                    continue
                found_downloads.add(dl_key)
                download_scopes.add(wb_id)
        if (quoted_names or bare_target_groups) and _is_spreadsheet_chunk(chunk):
            filename_to_wbs.setdefault(fname, set()).add(wb_id)

    if downloads and found_downloads != downloads:
        return set()

    quoted_scopes = set()
    for qname in quoted_names:
        matched = filename_to_wbs.get(qname)
        if not matched:
            return set()
        quoted_scopes.update(matched)

    spreadsheet_scopes = set()
    for target_candidates in bare_target_groups:
        matched = next((filename_to_wbs[c] for c in target_candidates if c in filename_to_wbs), None)
        if not matched:
            return set()
        spreadsheet_scopes.update(matched)

    return download_scopes | quoted_scopes | spreadsheet_scopes


def workbook_scope(query, chunks):
    """Resolve explicit workbook URLs or bare filenames across the entire index (inventory or general)."""
    return _match_workbook_requests(query, chunks, inventory_only=False)


def inventory_scope(query, chunks):
    """Return matched pages/attachments, an empty set for unresolved links, or None for unscoped searches."""
    linked = set(PAGE_LINK_ID.findall(query))
    displays = {key for match in DISPLAY_LINK.finditer(query) if (key := _display_key(_link_target(query, match)))}
    workbook_scopes = _match_workbook_requests(query, chunks, inventory_only=True)
    has_workbook_req = workbook_scopes is not None
    if (
        not linked
        and not displays
        and not has_workbook_req
        and not (LOOKUP.search(query) or ITEM_ID.search(query) or is_catalog_lookup(query))
    ):
        return None

    normalized_query = unicodedata.normalize("NFKC", query).casefold()
    words = " " + " ".join(re.findall(r"\w+", normalized_query)) + " "
    linked_scopes = set()
    found_displays = set()
    display_scopes = set()
    named_scopes = set()
    named_ancestors = set()
    seen = set()
    for chunk in chunks:
        if not chunk.get("inventory_scopes"):
            continue
        c_ids = _eligible_inventory_ids(chunk)
        if linked:
            linked_scopes.update(linked.intersection(c_ids))
        source_id = chunk.get("source_id", "")
        if source_id and source_id not in seen:
            seen.add(source_id)
            if source_id.isdigit():
                if displays and (key := _display_key(chunk["url"])):
                    relative = ("", *key[1:])
                    matches = displays.intersection({key, relative})
                    if matches:
                        found_displays.update(matches)
                        display_scopes.add(source_id)
                title = " ".join(re.findall(r"\w+", unicodedata.normalize("NFKC", chunk["title"]).casefold()))
                if title and f" {title} " in words:
                    named_scopes.add(source_id)
                    named_ancestors.update(c_ids - {source_id})
    if linked or displays or has_workbook_req:
        if (
            linked_scopes == linked
            and found_displays == displays
            and (not has_workbook_req or bool(workbook_scopes))
        ):
            return linked_scopes | display_scopes | (workbook_scopes or set())
        return set()
    return named_scopes - named_ancestors or None


def in_inventory_scope(chunk, scope):
    return bool(chunk.get("inventory_scopes")) and (scope is None or not scope.isdisjoint(_eligible_inventory_ids(chunk)))


def inventory_hits(query, chunks, sparse_scores, limit, *, scope=None):
    """Reserve results for inventory evidence while retaining general experiment context."""
    ids = {match.group().upper() for match in ITEM_ID.finditer(query)}
    scope = inventory_scope(query, chunks) if scope is None else scope
    if scope is None and not ids and not LOOKUP.search(query) and not is_catalog_lookup(query):
        return []
    storage = bool(STORAGE_QUERY.search(query))
    domain = _domain_preference(query) if scope is None else None
    entity_keys = [] if ids else _query_entity_keys(query)
    exact = []
    exact_by_entity = {key: [] for key in entity_keys}
    ranked = []
    scoped_fallback = []
    for index, chunk in enumerate(chunks):
        if not in_inventory_scope(chunk, scope):
            continue
        text = chunk["text"]
        if ids and chunk["section"].startswith(INVENTORY_SECTION):
            if any(row[0] in ids for row in BATCH_LINE.findall(text)):
                exact.append(index)
                continue
        score = float(sparse_scores[index]) if sparse_scores is not None else 0
        is_sheet = _is_spreadsheet_chunk(chunk)
        domain_hit = _chunk_matches_domain(chunk, domain)
        storage_hit = storage and bool(STORAGE_ROW.search(text) or LOCATION.search(text))
        rank_key = (domain_hit, storage_hit, is_sheet, score)
        if entity_keys and not chunk["section"].startswith(INVENTORY_SECTION):
            matched_keys = _exact_cell_matched_keys(text, entity_keys)
            if matched_keys:
                for key in matched_keys:
                    exact_by_entity[key].append((index, rank_key))
                continue
        if score > 0:
            ranked.append((index, rank_key))
        elif scope:
            scoped_fallback.append((index, rank_key))
    if exact:
        return exact[:limit]

    # Round-robin across matched entity buckets so multi-item queries (e.g. "SupT1 and JJHan"
    # or "pLV-123 and pTT-045") return records for every queried item instead of one crowding out others.
    ordered_exact_name = []
    buckets = [
        [idx for idx, _ in sorted(rows, key=lambda row: row[1], reverse=True)]
        for key in entity_keys
        if (rows := exact_by_entity[key])
    ]
    if buckets:
        max_depth = max(len(b) for b in buckets)
        for depth in range(max_depth):
            for bucket in buckets:
                if depth < len(bucket):
                    ordered_exact_name.append(bucket[depth])

    ordered_ranked = [index for index, _ in sorted(ranked, key=lambda row: row[1], reverse=True)]
    combined = list(dict.fromkeys([*ordered_exact_name, *ordered_ranked]))
    if not combined and scoped_fallback:
        combined = [index for index, _ in sorted(scoped_fallback, key=lambda row: row[1], reverse=True)]
    return combined[:limit]


def matching_location_chunks(query, chunks, *, scope=None):
    """Find location records for the requested IDs within the resolved scope."""
    ids = {m.group().upper() for m in ITEM_ID.finditer(query)}
    if not ids:
        return
    scope = inventory_scope(query, chunks) if scope is None else scope
    for hit in chunks:
        if (in_inventory_scope(hit, scope) and hit.get("parent_id") and hit["section"].startswith(INVENTORY_SECTION)
                and any(item in ids for item, *_ in BATCH_LINE.findall(hit["text"]))):
            yield hit


def boxes_for_query(query, chunks, *, scope=None):
    """Group positions from matching source rows. Model output never supplies coordinates."""
    ids = {m.group().upper() for m in ITEM_ID.finditer(query)}
    boxes = {}
    for hit in matching_location_chunks(query, chunks, scope=scope):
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
