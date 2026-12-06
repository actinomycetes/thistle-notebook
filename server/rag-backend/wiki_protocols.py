"""Protocol and stock-solution provenance, reagent indexing, and multi-reagent retrieval."""

from __future__ import annotations

from dataclasses import dataclass
import re
import unicodedata

from wiki_inventory import (
    DISPLAY_LINK,
    INVENTORY_TITLE,
    ITEM_ID,
    LOOKUP,
    PAGE_LINK_ID,
    _EXPLICIT_CONTINUATION,
    _LOOSE_FOLLOWUP_ELLIPSIS,
    _SELF_CONTAINED_QUESTION,
    _compact_id,
    _display_key,
    _link_target,
    _matched_entity_spans,
    _query_tokens,
)

PROTOCOL_TITLE = re.compile(
    r"\b(?:protocols?|protocoles?|sops?)\b|"
    r"\b(?:stock|working)\s+solutions?\b|"
    r"\breagent\s+stocks?\b|\bchemical\s+stocks?\b|"
    r"\bbuffers?\s*(?:&|and)\s*(?:solutions?|recipes?)\b|"
    r"\b(?:solution|media|buffer)\s+recipes?\b",
    re.I,
)
STOCK_SOLUTION_TITLE = re.compile(
    r"\b(?:stock|working)\s+solutions?\b|"
    r"\breagent\s+stocks?\b|\bchemical\s+stocks?\b|"
    r"\bbuffers?\s*(?:&|and)\s*(?:solutions?|recipes?)\b|"
    r"\b(?:solution|media|buffer)\s+recipes?\b",
    re.I,
)
DATED_NOTE_TITLE = re.compile(r"^\s*\d{4}-\d{2}-\d{2}\b")
SAFETY_TITLE = re.compile(r"\b(?:health\s*(?:&|and)\s*safety|coshh|risk\s+assessments?)\b", re.I)
SAFETY_QUERY = re.compile(
    r"\b(?:health\s*(?:&|and)\s*safety|coshh|risk\s+assessments?|hazards?|ppe|disposal|waste|msds|sds|precautions?|toxicity|toxic)\b",
    re.I,
)

SOLUTION_PREP_QUERY = re.compile(
    r"\b(?:working|stock)\s+solutions?\b|"
    r"\b(?:stock|working|final)\s+concentrations?\b|"
    r"\b(?:prepar\w*|make|making|mix|mixing|dilut\w*|reconstitut\w*|dissolv\w*|aliquot\w*|resuspend\w*)\b"
    r"[^.?!]{0,90}\b(?:solutions?|stocks?|reagents?|chemicals?|compounds?|drugs?|inhibitors?|buffers?|media|medium|cocktail|stimul\w*|simulat\w*)\b|"
    r"\b(?:solutions?|reagents?|chemicals?|compounds?|buffers?)\b"
    r"[^.?!]{0,60}\b(?:prepar\w*|reconstitut\w*|dissolv\w*|dilut\w*|solvent|concentration|aliquot\w*)\b",
    re.I,
)
SOLUTION_PREP_ACTION = re.compile(
    r"\b(?:prepar\w*|make|making|mix|mixing|dilut\w*|reconstitut\w*|dissolv\w*|aliquot\w*|resuspend\w*|"
    r"solvent|concentration|molarity|mw|molecular\s+weight)\b",
    re.I,
)
PROTOCOL_QUERY = re.compile(
    r"\b(?:protocols?|proto[\s-]?cols?|proto\s+ol|sops?|procedures?|workflows?|recipes?|methods?)\b|"
    r"\b(?:reactivat\w*|propagat\w*|transfect\w*|transduc\w*|passaging|cryopreserv\w*|"
    r"miniprep|midiprep|maxiprep|western\s+blot|elisa|subcultur\w*|culture\s+conditions?)\b|"
    r"\bhow\s+(?:do\s+i|to|should\s+i|can\s+i)\s+(?:prepare|make|dilute|reconstitute|dissolve|aliquot|"
    r"culture|grow|seed|split|harvest|coat|wash|treat|stimulate|reactivate|propagate|stain|fix|"
    r"transfect|transduce|freeze|thaw|lyse|extract|purify|infect)\b",
    re.I,
)
_PROTOCOL_FOLLOWUP_CUE = re.compile(
    r"\b(?:solvent|dilutions?|aliquots?|working\s+conc\w*|stock\s+conc\w*|final\s+conc\w*|"
    r"molarity|mw|molecular\s+weight|reconstitut\w*|dissolv\w*|resuspend\w*|"
    r"next\s+step|step\s+\d+|incubation|centrifug\w*|storage\s+temp\w*|cocktail)\b",
    re.I,
)
_BIO_REAGENT_SHAPE = re.compile(r"\d|[-_]|[A-Z]{2,}")

_REAGENT_FIELD = re.compile(
    r"^\s*(?:-\s*)?(?:[A-Z]{1,3}\s*\(([^)]+)\)|\*\*([^*:]+)\*\*|([^:()|*]+?))\s*:\s*(.+?)\s*$"
)
_REAGENT_HEADER = re.compile(
    r"^(?:reagent(?:\s+name)?|chemical(?:\s+name)?|compound(?:\s+name)?|drug(?:\s+name)?|"
    r"inhibitor(?:\s+name)?|activator(?:\s+name)?|inducer(?:\s+name)?|antibiotic(?:\s+name)?|"
    r"buffer(?:\s+name)?|solution(?:\s+name)?|name|alias(?:es)?|synonym(?:s)?|abbreviation(?:s)?|"
    r"item(?:\s+name)?|col\s*1)$",
    re.I,
)
_BOLD_LEAD = re.compile(r"^\s*(?:[-*]\s+|\d+\.\s+)?\*\*([^*\n]{2,120}?)\*\*\s*(?:[:—–-]|$)")
_PAREN_CONTENT = re.compile(r"\(([^()]{1,80})\)")
_CONCENTRATION_ONLY = re.compile(
    r"^(?:ph\s*\d+(?:\.\d+)?|"
    r"(?:~|approx\.?\s*)?[-+]?\d+(?:[.,]\d+)?(?:\s*[-–/]\s*\d+(?:[.,]\d+)?)?\s*"
    r"(?:[munµμp]?m|[munµμ]?g/m?l|m?l|[µμu]l|%(?:\s*\(?[wv]/[wv]\)?)?|x|u/m?l|iu/m?l|°?c|kda|da|mg|ug|µg|μg|ng|g|rpm|min|hr|h|days?)?"
    r"(?:\s+(?:in\s+\w+|stock|working|final))?)$",
    re.I,
)
_TRAILING_CONC = re.compile(
    r"(?:,\s*|\s+[-–]\s+|\s+at\s+)(?:~|approx\.?\s*)?\d+(?:[.,]\d+)?\s*"
    r"(?:(?:[munµμp]?m|[munµμ]?g/m?l|x|u/m?l|iu/m?l|mg|ug|µg|μg|ng|°?c)\b|"
    r"%(?:\s*\(?[wv]/[wv]\)?)?(?=$|[\s,;/()\[\]])).*$",
    re.I,
)
_LEADING_CONC = re.compile(
    r"^(?:~|approx\.?\s*)?\d+(?:[.,]\d+)?\s*"
    r"(?:(?:[munµμp]?m|[munµμ]?g/m?l|x|u/m?l|iu/m?l|mg|ug|µg|μg|ng)\b|"
    r"%(?:\s*\(?[wv]/[wv]\)?)?)\s+",
    re.I,
)
_SINGLE_LETTER_ISOFORM = re.compile(r"^([A-Za-z][A-Za-z0-9]{2,})-([^\W\d_])$")
_BACKREF_CUES = re.compile(
    r"\b(?:those|them|these|cocktail|mentioned|above|earlier|previous|listed|from\s+the\s+protocol)\b",
    re.I,
)
_NON_PREP_PURCHASE_CUE = re.compile(
    r"\b(?:order(?:ed|ing)?|purchas\w*|buy|bought|catalog(?:ue)?\s*(?:no\.?|number|#)|"
    r"vendor|supplier|price|cost|quote|invoice|who\s+(?:ordered|bought|uses?))\b",
    re.I,
)
_TEMP_TOKEN_RE = re.compile(r"^-?\d+c$", re.I)

_GENERIC_REAGENT_LABELS = re.compile(
    r"^(?:overview|general(?:\s+\w+)?|notes?|note|warning|caution|important|tip|tips|"
    r"stock(?:\s+solution)?(?:\s+prep\w*)?|working(?:\s+solution|\s+conc\w*)?(?:\s+prep\w*)?|"
    r"final(?:\s+conc\w*)?|concentration|solvent|solvents|storage|handling(?:\s+and\s+storage)?|"
    r"preparation|recipe|recipes|protocol|protocols|dilution|dilutions|aliquot|aliquots|"
    r"example(?:\s+\w+)?|calculation|calculations|safety|coshh|ppe|hazard|hazards|"
    r"catalog(?:ue)?(?:\s+\w+)?|supplier|vendor|company|source|mw|molecular\s+weight|"
    r"formula|cas(?:\s+number)?|location|shelf|freezer|fridge|stability|reference|references|"
    r"wiki\s+attachments?|summary|introduction|step\s*\d*|steps|materials?|equipment|reagents?|"
    r"chemicals?|compounds?|buffers?|solutions?|media|medium|table\s*\d*|document|page\s*\d*)$",
    re.I,
)

_REAGENT_STOPWORDS = frozenset({
    "a", "about", "acid", "add", "after", "all", "aliquot", "aliquots", "also", "an", "and", "any",
    "are", "as", "at", "be", "before", "both", "buffer", "buffers", "by", "calculation", "calculations",
    "can", "cell", "cells", "chemical", "chemicals", "cocktail", "compound", "compounds", "conc",
    "concentration", "concentrations", "culture", "day", "days", "detail", "details", "dilute",
    "dilution", "dilutions", "dissolve", "do", "doc", "document", "does", "each", "example", "export",
    "final", "find", "for", "from", "general", "give", "guide", "handling", "have", "here", "how",
    "in", "info", "information", "into", "is", "it", "item", "items", "lab", "line", "lines", "list",
    "make", "making", "material", "materials", "me", "media", "medium", "method", "methods", "min",
    "mix", "mixing", "ml", "mm", "more", "my", "name", "need", "new", "next", "no", "not", "note",
    "notebook", "notes", "of", "on", "one", "ones", "only", "or", "other", "our", "out", "overview",
    "page", "pages", "pdf", "per", "please", "prep", "preparation", "prepare", "preparing", "procedure",
    "procedures", "proto", "protocol", "protocols", "reagent", "reagents", "recipe", "recipes",
    "reconstitute", "ref", "reference", "references", "resuspend", "round", "rt", "safety", "same",
    "section", "see", "shelf", "should", "show", "simulation", "simulations", "solution", "solutions",
    "solvent", "solvents", "some", "sop", "sops", "stability", "step", "steps", "stimulation",
    "stimulations", "stock", "stocks", "storage", "store", "stored", "summary", "table", "tell",
    "temp", "temperature", "test", "that", "the", "their", "them", "then", "there", "these", "this",
    "those", "time", "tissue", "to", "ul", "um", "use", "used", "using", "vial", "vials", "volume",
    "want", "was", "we", "what", "when", "where", "which", "wiki", "with", "without", "work",
    "workflow", "working", "would", "you", "your",
})

_BASE_SOLVENTS_AND_MEDIA = frozenset({
    "pbs", "dpbs", "dmso", "water", "h2o", "ddh2o", "mqh2o", "ethanol", "etoh", "methanol", "meoh",
    "fbs", "fcs", "rpmi", "rpmi1640", "dmem", "mem", "imdm", "opti-mem", "optimem", "bsa", "hbss",
    "trypsin", "edta", "penstrep",
})
_GENERIC_STOCK_TERMS = _BASE_SOLVENTS_AND_MEDIA | frozenset({
    "sterile", "filter", "filtered", "sterilize", "warm", "cold", "fresh", "dark", "ice", "room",
    "freeze", "frozen", "thaw", "protect", "light",
})


def is_protocol_excluded_title(title: str) -> bool:
    """Return True for page/attachment titles that must never enter the canonical protocol pool."""
    clean = str(title or "").strip()
    if not clean:
        return False
    page_title = clean.split(" — ", 1)[0].strip()
    return bool(
        DATED_NOTE_TITLE.search(page_title)
        or SAFETY_TITLE.search(clean)
        or INVENTORY_TITLE.search(page_title)
    )


def is_protocol_root_title(title: str) -> bool:
    clean = str(title or "").strip()
    if not clean or is_protocol_excluded_title(clean):
        return False
    return bool(PROTOCOL_TITLE.search(clean))


def is_stock_solution_title(title: str) -> bool:
    clean = str(title or "").strip()
    if not clean or is_protocol_excluded_title(clean):
        return False
    return bool(STOCK_SOLUTION_TITLE.search(clean))


def protocol_scopes(page: dict, pages_by_id: dict) -> list[str]:
    """List applicable protocol roots from most specific to most general, respecting nested exclusions."""
    candidates = [page, *reversed(page.get("ancestors") or [])]
    for node in candidates:
        key = str(node.get("id", ""))
        title = pages_by_id.get(key, node).get("title", "")
        if is_protocol_excluded_title(title):
            return []
    roots: list[str] = []
    for node in candidates:
        key = str(node.get("id", ""))
        title = pages_by_id.get(key, node).get("title", "")
        if re.fullmatch(r"\d+", key) and is_protocol_root_title(title):
            if key not in roots:
                roots.append(key)
    return roots


def _chunk_source_id(chunk: dict) -> str:
    source_id = str(chunk.get("source_id", "")).strip()
    if source_id:
        return source_id
    match = PAGE_LINK_ID.search(str(chunk.get("url", "")))
    return match.group(1) if match else ""


def _all_lineage_ids(chunk: dict) -> set[str]:
    return {
        _chunk_source_id(chunk),
        chunk.get("parent_id", ""),
        *chunk.get("ancestor_ids", "").split(","),
        *chunk.get("protocol_scopes", "").split(","),
    } - {""}


def _eligible_protocol_ids(
    chunk: dict,
    *,
    protocol_roots: frozenset[str] = frozenset(),
    protocol_page_ids: frozenset[str] = frozenset(),
) -> set[str]:
    """Return IDs for a protocol chunk that are themselves protocol roots or descendants (never ordinary ancestors)."""
    ids: set[str] = set()
    source_id = _chunk_source_id(chunk)
    if source_id:
        ids.add(source_id)
    explicit_scopes = [s.strip() for s in str(chunk.get("protocol_scopes", "")).split(",") if s.strip()]
    ids.update(explicit_scopes)
    roots = protocol_roots | set(explicit_scopes)

    # Include ancestor IDs ONLY from the first protocol root onward so ordinary ancestors
    # above the Protocols root (e.g. Office Home -> Protocols -> Child) never match protocol links.
    ancestors = [a.strip() for a in str(chunk.get("ancestor_ids", "")).split(",") if a.strip()]
    root_pos = next((pos for pos, aid in enumerate(ancestors) if aid in roots), None)
    if root_pos is not None:
        ids.update(ancestors[root_pos:])

    parent_id = str(chunk.get("parent_id", "")).strip()
    if parent_id and (parent_id in roots or parent_id in protocol_page_ids):
        ids.add(parent_id)
    return ids


def _clean_reagent_candidate(raw: str) -> list[tuple[str, str]]:
    """Extract normalized (compact_key, display) pairs from a reagent heading, cell, or bold lead-in."""
    text = unicodedata.normalize("NFKC", str(raw or "")).strip()
    text = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s*", "", text).strip()
    if not text or len(text) > 160 or _GENERIC_REAGENT_LABELS.fullmatch(text):
        return []

    results: list[tuple[str, str]] = []
    seen: set[str] = set()

    def _add(candidate_display: str) -> None:
        cleaned = candidate_display.strip(" ,;:-–—()[]{}\"'")
        if not cleaned or _CONCENTRATION_ONLY.fullmatch(cleaned) or _GENERIC_REAGENT_LABELS.fullmatch(cleaned):
            return
        words = _query_tokens(cleaned)
        if not words or len(words) > 6:
            return
        if all(w.casefold() in _REAGENT_STOPWORDS for w in words):
            return
        # Derive key from tokenized words so every indexed key is reachable by _query_tokens lookups.
        compact = _compact_id(" ".join(words))
        if len(compact) < 3 or compact.isdigit() or compact in _REAGENT_STOPWORDS:
            return
        if compact not in seen:
            seen.add(compact)
            results.append((compact, cleaned))
        # Single-letter isoform stem (e.g. PHA-L -> pha, IFN-β -> ifn)
        if len(words) == 1:
            iso = _SINGLE_LETTER_ISOFORM.fullmatch(cleaned)
            if iso:
                stem = _compact_id(iso.group(1))
                if len(stem) >= 3 and not stem.isdigit() and stem not in _REAGENT_STOPWORDS and stem not in seen:
                    seen.add(stem)
                    results.append((stem, cleaned))

    # 1. Parenthetical aliases like (TPA/PMA) or (PHA-L), skipping pure concentrations like (10 mM)
    for match in _PAREN_CONTENT.finditer(text):
        inner = match.group(1).strip()
        if not inner or _CONCENTRATION_ONLY.fullmatch(inner):
            continue
        for part in re.split(r"[/,;]", inner):
            _add(part)

    # 2. Main name(s) with parentheticals and trailing/leading concentration qualifiers removed
    main = _PAREN_CONTENT.sub(" ", text)
    main = _TRAILING_CONC.sub("", main)
    main = _LEADING_CONC.sub("", main.strip())
    main = re.sub(r"\s+", " ", main).strip(" ,;:-–—")
    if main and not _GENERIC_REAGENT_LABELS.fullmatch(main):
        parts = [p.strip() for p in re.split(r"\s*/\s*", main) if p.strip()]
        if len(parts) > 1 and all(len(_compact_id(" ".join(_query_tokens(p)))) >= 3 for p in parts):
            for part in parts:
                _add(part)
        else:
            _add(main)

    return results


@dataclass(frozen=True)
class ProtocolIndex:
    """Per-index-generation cache of protocol pages, stock-solution pages, and grounded reagent keys."""

    protocol_chunks: frozenset[int] = frozenset()
    stock_solution_chunks: frozenset[int] = frozenset()
    safety_chunks: frozenset[int] = frozenset()
    reagent_to_chunks: dict[str, tuple[int, ...]] = None  # type: ignore[assignment]
    reagent_keys: frozenset[str] = frozenset()
    reagent_display: dict[str, str] = None  # type: ignore[assignment]
    reagent_alias_group: dict[str, int] = None  # type: ignore[assignment]
    chunk_tokens: dict[int, frozenset[str]] = None  # type: ignore[assignment]
    stock_vocab: frozenset[str] = frozenset()
    protocol_roots: frozenset[str] = frozenset()
    protocol_page_ids: frozenset[str] = frozenset()
    chunk_eligible_ids: dict[int, frozenset[str]] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.reagent_to_chunks is None:
            object.__setattr__(self, "reagent_to_chunks", {})
        if self.reagent_display is None:
            object.__setattr__(self, "reagent_display", {})
        if self.reagent_alias_group is None:
            object.__setattr__(self, "reagent_alias_group", {})
        if self.chunk_tokens is None:
            object.__setattr__(self, "chunk_tokens", {})
        if self.chunk_eligible_ids is None:
            object.__setattr__(self, "chunk_eligible_ids", {})


def _chunk_token_set(chunk: dict) -> frozenset[str]:
    text = f"{chunk.get('title', '')} {chunk.get('section', '')} {chunk.get('text', '')}"
    tokens: set[str] = set()
    for tok in _query_tokens(text):
        compact = _compact_id(tok)
        if compact:
            tokens.add(compact)
        if "-" in tok:
            for part in tok.split("-"):
                c = _compact_id(part)
                if len(c) >= 3:
                    tokens.add(c)
    return frozenset(tokens)


def build_protocol_index(chunks) -> ProtocolIndex:
    """Scan indexed chunks once per generation to map protocol/stock-solution provenance and reagents."""
    if not chunks:
        return ProtocolIndex()

    discovered_protocol_roots: set[str] = set()
    discovered_stock_roots: set[str] = set()
    excluded_roots: set[str] = set()
    safety_roots: set[str] = set()
    for chunk in chunks:
        source_id = _chunk_source_id(chunk)
        title = str(chunk.get("title", ""))
        if source_id.isdigit() and not _is_attachment_chunk(chunk):
            if SAFETY_TITLE.search(title):
                safety_roots.add(source_id)
            if is_protocol_excluded_title(title) or str(chunk.get("inventory_scopes", "")).strip():
                excluded_roots.add(source_id)
            else:
                if is_protocol_root_title(title):
                    discovered_protocol_roots.add(source_id)
                if is_stock_solution_title(title):
                    discovered_stock_roots.add(source_id)

    protocol_indices: set[int] = set()
    stock_indices: set[int] = set()
    safety_indices: set[int] = set()
    reagent_map: dict[str, list[int]] = {}
    reagent_display: dict[str, str] = {}
    reagent_alias_group: dict[str, int] = {}
    group_counter = [0]
    chunk_tokens: dict[int, frozenset[str]] = {}
    all_protocol_roots: set[str] = set(discovered_protocol_roots)
    protocol_page_ids: set[str] = set()

    for idx, chunk in enumerate(chunks):
        title = str(chunk.get("title", ""))
        lineage_ids = _all_lineage_ids(chunk)
        if SAFETY_TITLE.search(title) or bool(lineage_ids & safety_roots):
            safety_indices.add(idx)
        is_excluded = (
            is_protocol_excluded_title(title)
            or bool(str(chunk.get("inventory_scopes", "")).strip())
            or bool(lineage_ids & excluded_roots)
        )
        if is_excluded:
            continue
        explicit_scopes = [s.strip() for s in str(chunk.get("protocol_scopes", "")).split(",") if s.strip()]
        is_stock = is_stock_solution_title(title) or bool(lineage_ids & discovered_stock_roots)
        is_proto = (
            bool(explicit_scopes)
            or is_stock
            or is_protocol_root_title(title)
            or bool(lineage_ids & discovered_protocol_roots)
        )
        if is_proto:
            protocol_indices.add(idx)
            chunk_tokens[idx] = _chunk_token_set(chunk)
            all_protocol_roots.update(explicit_scopes)
            source_id = _chunk_source_id(chunk)
            if source_id and not _is_attachment_chunk(chunk):
                protocol_page_ids.add(source_id)
        if is_stock:
            stock_indices.add(idx)
            _index_reagents_from_chunk(idx, chunk, reagent_map, reagent_display, reagent_alias_group, group_counter)

    frozen_roots = frozenset(all_protocol_roots)
    frozen_page_ids = frozenset(protocol_page_ids)
    chunk_eligible_ids = {
        idx: frozenset(
            _eligible_protocol_ids(
                chunks[idx],
                protocol_roots=frozen_roots,
                protocol_page_ids=frozen_page_ids,
            )
        )
        for idx in protocol_indices
    }

    stock_vocab: set[str] = set()
    for idx in stock_indices:
        stock_vocab.update(chunk_tokens.get(idx, ()))

    return ProtocolIndex(
        protocol_chunks=frozenset(protocol_indices),
        stock_solution_chunks=frozenset(stock_indices),
        safety_chunks=frozenset(safety_indices),
        reagent_to_chunks={k: tuple(v) for k, v in reagent_map.items()},
        reagent_keys=frozenset(reagent_map),
        reagent_display=reagent_display,
        reagent_alias_group=reagent_alias_group,
        chunk_tokens=chunk_tokens,
        stock_vocab=frozenset(stock_vocab),
        protocol_roots=frozen_roots,
        protocol_page_ids=frozen_page_ids,
        chunk_eligible_ids=chunk_eligible_ids,
    )


_MD_TABLE_SEP_RE = re.compile(r"^:?-{2,}:?$")


def _index_reagents_from_chunk(
    idx: int,
    chunk: dict,
    reagent_map: dict[str, list[int]],
    reagent_display: dict[str, str],
    reagent_alias_group: dict[str, int],
    group_counter: list[int],
) -> None:
    def _register(pairs: list[tuple[str, str]]) -> None:
        if not pairs:
            return
        existing_gid = next((reagent_alias_group[k] for k, _ in pairs if k in reagent_alias_group), None)
        if existing_gid is None:
            group_counter[0] += 1
            gid = group_counter[0]
        else:
            gid = existing_gid
        for key, display in pairs:
            bucket = reagent_map.setdefault(key, [])
            if idx not in bucket:
                bucket.append(idx)
            reagent_alias_group.setdefault(key, gid)
            if key not in reagent_display or (len(display) < len(reagent_display[key]) and len(display) >= 3):
                reagent_display[key] = display

    section = str(chunk.get("section", "")).strip()
    if section and not _GENERIC_REAGENT_LABELS.fullmatch(section):
        _register(_clean_reagent_candidate(section))

    text = str(chunk.get("text", ""))
    md_reagent_cols: list[int] | None = None
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            md_reagent_cols = None
            continue
        if "|" in stripped:
            matched_field = False
            for segment in stripped.split("|"):
                m = _REAGENT_FIELD.match(segment)
                if not m:
                    continue
                header = (m.group(1) or m.group(2) or m.group(3) or "").strip()
                if header and _REAGENT_HEADER.fullmatch(header):
                    matched_field = True
                    for part in re.split(r"[,;]", m.group(4).strip()):
                        _register(_clean_reagent_candidate(part))
            if matched_field:
                md_reagent_cols = None
                continue
            cells = [c.strip() for c in stripped.strip("|").split("|")]
            if len(cells) >= 2 and all(_MD_TABLE_SEP_RE.fullmatch(c) for c in cells if c):
                continue
            if md_reagent_cols is not None and len(cells) >= 2:
                for col_i in md_reagent_cols:
                    if col_i < len(cells):
                        for part in re.split(r"[,;]", cells[col_i]):
                            _register(_clean_reagent_candidate(part))
                continue
            if len(cells) >= 2:
                header_cols = [
                    col_i
                    for col_i, cell in enumerate(cells)
                    if _REAGENT_HEADER.fullmatch(cell.strip("*_` "))
                ]
                if header_cols:
                    md_reagent_cols = header_cols
                    continue
            md_reagent_cols = None
        else:
            md_reagent_cols = None
        lead = _BOLD_LEAD.match(stripped)
        if lead:
            _register(_clean_reagent_candidate(lead.group(1)))


@dataclass(frozen=True)
class ProtocolContext:
    """Resolved protocol/solution-preparation intent for a single turn."""

    mode: str | None = None  # None | "protocol" | "solution_prep"
    retrieval_query: str = ""
    target_reagents: tuple[str, ...] = ()
    scope: frozenset[str] | None = None
    include_safety: bool = False


_EXPLICIT_PROTOCOL_INTENT = re.compile(
    r"\b(?:protocols?|proto[\s-]?cols?|proto\s+ol|sops?|procedures?|workflows?|recipes?|methods?)\b",
    re.I,
)


def protocol_scope(query: str, chunks, protocol_index: ProtocolIndex) -> frozenset[str] | None:
    """Return explicitly linked/named protocol page IDs, empty frozenset on unresolved link, or None."""
    if not chunks or not protocol_index.protocol_chunks:
        return None
    raw = str(query or "")
    linked = set(PAGE_LINK_ID.findall(raw))
    displays = {key for match in DISPLAY_LINK.finditer(raw) if (key := _display_key(_link_target(raw, match)))}
    allow_named_title = (
        not linked
        and not displays
        and not (LOOKUP.search(raw) or ITEM_ID.search(raw) or SAFETY_QUERY.search(raw) or DATED_NOTE_TITLE.search(raw.strip()))
        and bool(
            _EXPLICIT_PROTOCOL_INTENT.search(raw)
            or SOLUTION_PREP_QUERY.search(raw)
            or SOLUTION_PREP_ACTION.search(raw)
            or PROTOCOL_TITLE.search(raw)
        )
    )
    words = " " + " ".join(re.findall(r"\w+", unicodedata.normalize("NFKC", raw).casefold())) + " " if allow_named_title else ""

    linked_scopes: set[str] = set()
    found_displays: set[tuple[str, str, str]] = set()
    display_scopes: set[str] = set()
    named_scopes: set[str] = set()
    named_ancestors: set[str] = set()
    seen: set[str] = set()

    for idx in protocol_index.protocol_chunks:
        chunk = chunks[idx]
        c_ids = protocol_index.chunk_eligible_ids.get(idx)
        if c_ids is None:
            c_ids = frozenset(
                _eligible_protocol_ids(
                    chunk,
                    protocol_roots=protocol_index.protocol_roots,
                    protocol_page_ids=protocol_index.protocol_page_ids,
                )
            )
        if linked:
            linked_scopes.update(linked.intersection(c_ids))
        source_id = _chunk_source_id(chunk)
        if source_id and source_id not in seen:
            seen.add(source_id)
            if displays and (key := _display_key(chunk.get("url", ""))):
                relative = ("", *key[1:])
                matches = displays.intersection({key, relative})
                if matches:
                    found_displays.update(matches)
                    display_scopes.add(source_id)
            if allow_named_title and source_id.isdigit():
                title_words = " ".join(re.findall(r"\w+", unicodedata.normalize("NFKC", chunk.get("title", "")).casefold()))
                # Require multi-word title match so generic single-word "protocols" doesn't over-restrict to root
                if title_words and " " in title_words and f" {title_words} " in words:
                    named_scopes.add(source_id)
                    named_ancestors.update(set(c_ids) - {source_id})

    if linked or displays:
        if linked_scopes == linked and found_displays == displays:
            return frozenset(linked_scopes | display_scopes)
        return frozenset()
    resolved = named_scopes - named_ancestors
    return frozenset(resolved) if resolved else None


def _in_protocol_scope(chunk: dict, scope: frozenset[str] | None, *, eligible_ids: frozenset[str] | None = None) -> bool:
    if scope is None:
        return True
    if not scope:
        return False
    ids = eligible_ids if eligible_ids is not None else _all_lineage_ids(chunk)
    return not scope.isdisjoint(ids)


def _extract_ordered_reagents(text: str, protocol_index: ProtocolIndex, max_words: int = 6) -> list[str]:
    """Return grounded indexed reagent keys in order of appearance on complete token boundaries."""
    if not text or not protocol_index.reagent_keys:
        return []
    tokens = _query_tokens(text)
    n = len(tokens)
    ordered: list[str] = []
    seen: set[str] = set()
    i = 0
    while i < n:
        # Prefer longest matching span starting at token i and advance past it to avoid sub-span overlap
        best_match = ""
        best_len = 0
        parts: list[str] = []
        for j in range(i, min(n, i + max_words)):
            parts.append(tokens[j])
            compact = _compact_id(" ".join(parts))
            if compact in protocol_index.reagent_keys:
                best_match = compact
                best_len = j - i + 1
        if best_match:
            if best_match not in seen:
                seen.add(best_match)
                ordered.append(best_match)
            i += best_len
        else:
            i += 1
    return ordered


def _topic_words(text: str) -> set[str]:
    return {
        _compact_id(tok)
        for tok in _query_tokens(text)
        if len(_compact_id(tok)) >= 3 and _compact_id(tok) not in _REAGENT_STOPWORDS
    }


def _extract_reagents_from_history(
    query: str,
    history,
    protocol_index: ProtocolIndex,
    limit: int = 8,
) -> list[str]:
    """Extract grounded stock-solution reagents from the active protocol thread, ranked by topic proximity."""
    if not history or not protocol_index.reagent_keys:
        return []
    # Walk backward through the active thread, stopping across any non-protocol topic switch.
    assistant_texts: list[str] = []
    user_texts: list[str] = []
    for item in reversed(list(history)):
        role = item.get("role") if isinstance(item, dict) else getattr(item, "role", None)
        content = str(item.get("content") if isinstance(item, dict) else getattr(item, "content", "") or "").strip()
        if not content:
            continue
        if role == "assistant":
            assistant_texts.append(content)
            if len(assistant_texts) >= 2:
                break
        elif role == "user":
            user_texts.append(content)
            # If this user turn switched away from protocols/reagents, stop walking older turns
            if (
                _classify_standalone_mode(content, protocol_index) is None
                and not _extract_ordered_reagents(content, protocol_index)
                and not _is_protocol_followup(content, protocol_index, [])
            ):
                break

    # Prefer the latest assistant turn that mentions at least one grounded reagent
    source_text = ""
    for text in assistant_texts:
        if _matched_entity_spans(text, protocol_index.reagent_keys):
            source_text = text
            break
    if not source_text:
        for text in user_texts:
            if _matched_entity_spans(text, protocol_index.reagent_keys):
                source_text = text
                break
    if not source_text:
        return []

    query_topics = _topic_words(query)
    # Split assistant text into sections/paragraphs so reagents mentioned near query topic words
    # (e.g. "cocktail" matching "Cocktail Stimulation") rank ahead of ubiquitous base media/PBS.
    blocks = [b.strip() for b in re.split(r"\n(?=#{1,4}\s)|\n{2,}", source_text) if b.strip()]
    scores: dict[str, tuple[int, int, int]] = {}  # key -> (topic_hits, non_solvent, -first_pos)
    pos = 0
    for block in blocks:
        block_reagents = _extract_ordered_reagents(block, protocol_index)
        if not block_reagents:
            continue
        block_topics = _topic_words(block)
        overlap = len(query_topics & block_topics) if query_topics else 0
        for key in block_reagents:
            non_solvent = 0 if key in _BASE_SOLVENTS_AND_MEDIA else 1
            prev = scores.get(key)
            cand = (overlap, non_solvent, -pos)
            if prev is None:
                scores[key] = cand
            else:
                scores[key] = (max(prev[0], cand[0]), max(prev[1], cand[1]), prev[2])
            pos += 1

    ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    # Deduplicate true aliases (registered from the same reagent heading/cell group),
    # preferring shorter display forms (e.g. "TPA" over its full IUPAC name) without
    # dropping distinct reagents that share a multi-row table chunk.
    deduped: list[str] = []
    seen_groups: dict[int, int] = {}
    for key, _ in ranked:
        gid = protocol_index.reagent_alias_group.get(key)
        if gid is not None and gid in seen_groups:
            prev_pos = seen_groups[gid]
            prev_key = deduped[prev_pos]
            cur_disp = protocol_index.reagent_display.get(key, key)
            prev_disp = protocol_index.reagent_display.get(prev_key, prev_key)
            if len(cur_disp) < len(prev_disp):
                deduped[prev_pos] = key
            continue
        if gid is not None:
            seen_groups[gid] = len(deduped)
        deduped.append(key)
        if len(deduped) >= limit:
            break
    return deduped


def _classify_standalone_mode(query: str, protocol_index: ProtocolIndex) -> str | None:
    if SOLUTION_PREP_QUERY.search(query):
        return "solution_prep"
    if SOLUTION_PREP_ACTION.search(query) and _matched_entity_spans(query, protocol_index.reagent_keys):
        return "solution_prep"
    if PROTOCOL_QUERY.search(query):
        return "protocol"
    return None


def is_solution_prep_query(query: str, protocol_index: ProtocolIndex | None = None) -> bool:
    """Return True when `query` is a standalone solution-preparation request."""
    raw = str(query or "")
    if SOLUTION_PREP_QUERY.search(raw):
        return True
    if protocol_index is not None and SOLUTION_PREP_ACTION.search(raw):
        return bool(_matched_entity_spans(raw, protocol_index.reagent_keys))
    return False


def _is_protocol_followup(raw: str, protocol_index: ProtocolIndex, direct_reagents: list[str]) -> bool:
    """Return True only when `raw` genuinely continues a prior protocol or stock-solution turn."""
    if LOOKUP.search(raw) or ITEM_ID.search(raw):
        return False
    if _NON_PREP_PURCHASE_CUE.search(raw) and not SOLUTION_PREP_ACTION.search(raw):
        return False
    if _EXPLICIT_CONTINUATION.search(raw) or _PROTOCOL_FOLLOWUP_CUE.search(raw):
        return True
    if _SELF_CONTAINED_QUESTION.search(raw):
        return False
    if direct_reagents:
        return True
    if _LOOSE_FOLLOWUP_ELLIPSIS.search(raw):
        return True
    words = _query_tokens(raw)
    return 1 <= len(words) <= 2 and any(_BIO_REAGENT_SHAPE.search(w) for w in words)


def _history_user_turns(history) -> list[str]:
    turns: list[str] = []
    for item in history or ():
        role = item.get("role") if isinstance(item, dict) else getattr(item, "role", None)
        content = item.get("content") if isinstance(item, dict) else getattr(item, "content", "")
        if role == "user" and str(content or "").strip():
            turns.append(str(content).strip())
    return turns


def _matching_stock_terms(text: str, protocol_index: ProtocolIndex) -> list[str]:
    """Return specific chemical/reagent terms from `text` appearing in stock-solution chunks (excluding solvents/temps)."""
    if not text or not protocol_index.stock_vocab:
        return []
    stock_vocab = protocol_index.stock_vocab
    found: list[str] = []
    seen: set[str] = set()
    for tok in _query_tokens(text):
        compact = _compact_id(tok)
        if (
            len(compact) < 3
            or compact.isdigit()
            or _TEMP_TOKEN_RE.fullmatch(compact)
            or compact in _REAGENT_STOPWORDS
            or compact in _GENERIC_STOCK_TERMS
            or compact in seen
        ):
            continue
        if compact in stock_vocab:
            seen.add(compact)
            found.append(compact)
    return found


def resolve_protocol_context(
    query: str,
    history=(),
    chunks=(),
    *,
    protocol_index: ProtocolIndex | None = None,
    inventory_scope=None,
) -> ProtocolContext:
    """Resolve protocol / working-solution intent, target reagents, and optional scope."""
    raw = str(query or "").strip()
    if not raw:
        return ProtocolContext(mode=None, retrieval_query=raw)

    p_index = protocol_index if protocol_index is not None else build_protocol_index(chunks)
    if not p_index.protocol_chunks:
        return ProtocolContext(mode=None, retrieval_query=raw)

    include_safety = bool(SAFETY_QUERY.search(raw))

    # Never hijack an explicit matched inventory database lookup
    if inventory_scope:
        return ProtocolContext(mode=None, retrieval_query=raw, include_safety=include_safety)

    explicit_scope = protocol_scope(raw, chunks, p_index)
    # If the user pasted a link that did NOT match any protocol page (e.g. broken or inventory link),
    # yield to inventory / general retrieval.
    if explicit_scope is not None and len(explicit_scope) == 0:
        return ProtocolContext(mode=None, retrieval_query=raw, include_safety=include_safety)

    direct_reagents = _extract_ordered_reagents(raw, p_index)
    standalone_mode = _classify_standalone_mode(raw, p_index)

    # Yield to direct inventory lookups (e.g. "Where is Reagent-X stored in the freezer?") unless
    # the user explicitly asked for solution prep or linked a protocol page.
    if standalone_mode is None and explicit_scope is None and (LOOKUP.search(raw) or ITEM_ID.search(raw)):
        return ProtocolContext(mode=None, retrieval_query=raw, include_safety=include_safety)

    if explicit_scope:
        # Determine whether the explicitly linked/named page is a stock-solution page
        in_stock = any(
            idx in p_index.stock_solution_chunks
            and _in_protocol_scope(chunks[idx], explicit_scope, eligible_ids=p_index.chunk_eligible_ids.get(idx))
            for idx in p_index.protocol_chunks
        )
        mode = "solution_prep" if (standalone_mode == "solution_prep" or in_stock) else "protocol"
        targets = tuple(direct_reagents)
        if mode == "solution_prep" and not targets:
            targets = tuple(_extract_reagents_from_history(raw, history, p_index))
        return ProtocolContext(
            mode=mode,
            retrieval_query=raw,
            target_reagents=targets,
            scope=explicit_scope,
            include_safety=include_safety,
        )

    if standalone_mode == "solution_prep":
        has_specific_stock_term = bool(_matching_stock_terms(raw, p_index)) and not _BACKREF_CUES.search(raw)
        if direct_reagents or has_specific_stock_term:
            return ProtocolContext(
                mode="solution_prep",
                retrieval_query=raw,
                target_reagents=tuple(direct_reagents),
                include_safety=include_safety,
            )
        history_reagents = _extract_reagents_from_history(raw, history, p_index)
        retrieval = raw
        if history_reagents:
            display_terms = [p_index.reagent_display.get(k, k) for k in history_reagents[:6]]
            retrieval = f"{raw} {' '.join(display_terms)}".strip()
        return ProtocolContext(
            mode="solution_prep",
            retrieval_query=retrieval,
            target_reagents=tuple(history_reagents),
            include_safety=include_safety,
        )

    if standalone_mode == "protocol":
        return ProtocolContext(
            mode="protocol",
            retrieval_query=raw,
            target_reagents=tuple(direct_reagents),
            include_safety=include_safety,
        )

    # Check whether this turn is a genuine follow-up to an immediately preceding protocol/solution-prep thread
    prior_users = _history_user_turns(history)
    if not prior_users:
        return ProtocolContext(mode=None, retrieval_query=raw, include_safety=include_safety)

    inherited_mode: str | None = None
    inherited_scope: frozenset[str] | None = None
    for prior in reversed(prior_users):
        prior_scope = protocol_scope(prior, chunks, p_index)
        prior_mode = _classify_standalone_mode(prior, p_index)
        if prior_mode is None and prior_scope:
            in_stock = any(
                idx in p_index.stock_solution_chunks
                and _in_protocol_scope(chunks[idx], prior_scope, eligible_ids=p_index.chunk_eligible_ids.get(idx))
                for idx in p_index.protocol_chunks
            )
            prior_mode = "solution_prep" if in_stock else "protocol"
        if prior_mode is not None:
            inherited_mode = prior_mode
            if prior_scope:
                inherited_scope = prior_scope
            break
        prior_reagents = _extract_ordered_reagents(prior, p_index)
        if not _is_protocol_followup(prior, p_index, prior_reagents):
            break

    if inherited_mode is None or not _is_protocol_followup(raw, p_index, direct_reagents):
        return ProtocolContext(mode=None, retrieval_query=raw, include_safety=include_safety)

    # Release an inherited single-page scope if the follow-up explicitly asks about reagents
    # that live outside that page.
    if inherited_scope and direct_reagents:
        for key in direct_reagents:
            reagent_chunks = p_index.reagent_to_chunks.get(key, ())
            if reagent_chunks and not any(
                _in_protocol_scope(chunks[i], inherited_scope, eligible_ids=p_index.chunk_eligible_ids.get(i))
                for i in reagent_chunks
            ):
                inherited_scope = None
                break

    if inherited_mode == "solution_prep":
        has_specific_stock_term = bool(_matching_stock_terms(raw, p_index)) and not _BACKREF_CUES.search(raw)
        if direct_reagents or has_specific_stock_term:
            targets = tuple(direct_reagents)
            retrieval = f"{raw} stock solution working solution preparation".strip()
        else:
            history_reagents = _extract_reagents_from_history(raw, history, p_index)
            targets = tuple(history_reagents)
            extra = " ".join(p_index.reagent_display.get(k, k) for k in history_reagents[:6])
            retrieval = f"{raw} {extra} stock solution working solution preparation".strip()
        return ProtocolContext(
            mode="solution_prep",
            retrieval_query=retrieval,
            target_reagents=targets,
            scope=inherited_scope,
            include_safety=include_safety,
        )

    # Follow-up to a general protocol turn
    retrieval = f"{raw} protocol".strip()
    return ProtocolContext(
        mode="protocol",
        retrieval_query=retrieval,
        target_reagents=tuple(direct_reagents),
        scope=inherited_scope,
        include_safety=include_safety,
    )


def _is_attachment_chunk(chunk: dict) -> bool:
    return str(chunk.get("source_id", "")).startswith("attachment-")


def protocol_hits(
    query: str,
    chunks,
    sparse_scores,
    dense_order,
    limit: int,
    *,
    protocol_index: ProtocolIndex,
    context: ProtocolContext,
) -> list[int]:
    """Reserve retrieval slots for canonical Protocols & Stock Solutions pages."""
    if limit <= 0 or context.mode is None or not protocol_index.protocol_chunks:
        return []

    dense_rank = {idx: rank for rank, idx in enumerate(dense_order or ())}

    def _tokens_for(idx: int) -> frozenset[str]:
        cached = protocol_index.chunk_tokens.get(idx)
        return cached if cached is not None else _chunk_token_set(chunks[idx])

    def _score_chunk(idx: int) -> tuple[float, int]:
        rrf = 0.0
        if idx in dense_rank:
            rrf += 1.0 / (60 + dense_rank[idx] + 1)
        bm25 = float(sparse_scores[idx]) if sparse_scores is not None else 0.0
        if bm25 > 0:
            rrf += bm25 / (10.0 + bm25)
        native_bonus = 0 if _is_attachment_chunk(chunks[idx]) else 1
        return (rrf, native_bonus)

    if context.mode == "solution_prep":
        stock_pool = [
            idx for idx in protocol_index.stock_solution_chunks
            if _in_protocol_scope(chunks[idx], context.scope, eligible_ids=protocol_index.chunk_eligible_ids.get(idx))
        ]
        proto_pool = [
            idx for idx in protocol_index.protocol_chunks
            if _in_protocol_scope(chunks[idx], context.scope, eligible_ids=protocol_index.chunk_eligible_ids.get(idx))
        ]
        selected: list[int] = []
        selected_set: set[int] = set()

        # 1. Deterministic round-robin coverage across all targeted reagents
        reagent_buckets: list[list[int]] = []
        for key in context.target_reagents:
            matches = [
                idx for idx in protocol_index.reagent_to_chunks.get(key, ())
                if _in_protocol_scope(chunks[idx], context.scope, eligible_ids=protocol_index.chunk_eligible_ids.get(idx))
            ]
            if matches:
                matches.sort(key=_score_chunk, reverse=True)
                reagent_buckets.append(matches)

        # 2. Fallback token matching inside stock_pool for explicit query chemical terms not in headings/tables,
        #    excluding component tokens of already-matched target reagents (e.g. "sodium" from "sodium butyrate")
        #    and generic solvents/temperatures so unrelated reagents ("Sodium azide, 10%") aren't promoted.
        covered_tokens = set(context.target_reagents)
        for key in context.target_reagents:
            disp = protocol_index.reagent_display.get(key, key)
            for tok in _query_tokens(disp):
                c = _compact_id(tok)
                if c:
                    covered_tokens.add(c)
        explicit_terms = [
            c
            for tok in _query_tokens(query)
            if (c := _compact_id(tok))
            and len(c) >= 3
            and not c.isdigit()
            and not _TEMP_TOKEN_RE.fullmatch(c)
            and c not in _REAGENT_STOPWORDS
            and c not in _GENERIC_STOCK_TERMS
            and c not in covered_tokens
        ]
        if explicit_terms and stock_pool:
            for term in dict.fromkeys(explicit_terms):
                term_matches = [idx for idx in stock_pool if term in _tokens_for(idx)]
                if term_matches:
                    term_matches.sort(key=_score_chunk, reverse=True)
                    reagent_buckets.append(term_matches)

        if reagent_buckets:
            max_depth = max(len(b) for b in reagent_buckets)
            for depth in range(max_depth):
                for bucket in reagent_buckets:
                    if depth < len(bucket):
                        idx = bucket[depth]
                        if idx not in selected_set:
                            selected.append(idx)
                            selected_set.add(idx)
                            if len(selected) >= limit:
                                return selected

        # 3. If no reagent-specific stock chunks matched, rank stock_pool (or proto_pool) by relevance
        if not selected:
            pool = stock_pool or proto_pool
            scored = []
            for idx in pool:
                bm25 = float(sparse_scores[idx]) if sparse_scores is not None else 0.0
                if bm25 > 0 or idx in dense_rank or context.scope:
                    scored.append((idx, _score_chunk(idx)))
            scored.sort(key=lambda item: item[1], reverse=True)
            for idx, _ in scored[:limit]:
                if idx not in selected_set:
                    selected.append(idx)
                    selected_set.add(idx)
        return selected[:limit]

    # General protocol mode: reserve topic-relevant chunks under Protocols & descendants
    proto_pool = [
        idx for idx in protocol_index.protocol_chunks
        if _in_protocol_scope(chunks[idx], context.scope, eligible_ids=protocol_index.chunk_eligible_ids.get(idx))
    ]
    if not proto_pool:
        return []

    selected = []
    selected_set = set()

    # If the protocol query explicitly mentioned grounded reagents, include their stock/protocol chunks first
    for key in context.target_reagents:
        matches = [
            idx for idx in protocol_index.reagent_to_chunks.get(key, ())
            if _in_protocol_scope(chunks[idx], context.scope, eligible_ids=protocol_index.chunk_eligible_ids.get(idx))
        ]
        if matches:
            matches.sort(key=_score_chunk, reverse=True)
            top = matches[0]
            if top not in selected_set:
                selected.append(top)
                selected_set.add(top)
                if len(selected) >= limit:
                    return selected

    topics = _topic_words(query)
    dense_cutoff = max(8, limit * 2)
    candidates: list[tuple[int, tuple[int, float, float, int]]] = []
    for idx in proto_pool:
        if idx in selected_set:
            continue
        overlap = len(topics & _tokens_for(idx)) if topics else 0
        in_top_dense = idx in dense_rank and dense_rank[idx] < dense_cutoff
        bm25 = float(sparse_scores[idx]) if sparse_scores is not None else 0.0
        # Require genuine topic relevance for unscoped protocol queries so unrelated handbook PDFs
        # under Protocols don't displace a matching protocol stored elsewhere. When the user
        # explicitly linked/named a protocol scope (e.g. "Summarize https://.../pages/501"),
        # every chunk in that scope stays eligible, with topic/score matches still ranked first.
        if not context.scope:
            if topics and overlap == 0 and not in_top_dense:
                continue
            if not topics and bm25 <= 0 and not in_top_dense:
                continue
        rrf, native_bonus = _score_chunk(idx)
        overlap_ratio = (overlap / len(topics)) if topics else 0.0
        candidates.append((idx, (1 if overlap > 0 else 0, overlap_ratio, rrf, native_bonus)))

    candidates.sort(key=lambda item: item[1], reverse=True)
    for idx, _ in candidates:
        selected.append(idx)
        selected_set.add(idx)
        if len(selected) >= limit:
            break
    return selected[:limit]
