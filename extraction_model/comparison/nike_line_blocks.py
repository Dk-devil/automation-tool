import re
from collections import defaultdict

from .comparator import _extract_size_qty_map
from .field_rules import (
    ANCHOR_WEIGHTS,
    FIELD_LABELS,
    PRIORITY_FIELDS_SET,
    _DISPLAY_PRESERVE_FIELDS,
    _canonical_field_for_key,
    _is_valid_priority_value,
    _normalize_field_value,
    _normalize_key_text,
)
from .utils import _collapse_spaces


# ---------------------------------------------------------------------------
# Constants & compiled patterns
# ---------------------------------------------------------------------------

_LINE_LABEL_RE = re.compile(r"^L(\d+)$", re.IGNORECASE)
_ORDERED_COL_RE = re.compile(r"^col[_ ]?(\d+)$", re.IGNORECASE)

_ROW_SCOPED_FIELDS = {
    "ordered_item", "ordered_quantity", "total_quantity",
    "line_number", "size_matrix", "inseam_style", "fit_modifier",
}

_REQUIRED_HEADER_FIELDS = {"row_no", "code", "size", "qty"}

_HEADER_KEYWORD_MAP = {
    "no": "row_no",
    "code": "code",
    "size": "size",
}

_IM_CODE_RE = re.compile(
    r"IM#?\s*(\d{6,})\s*/\s*(\d{3,})\s*/\s*(\d{4,6})?", re.IGNORECASE
)
_IM_SIMPLE_RE = re.compile(r"IM#?\s*(\d{6,})", re.IGNORECASE)
_INSEAM_RE = re.compile(r"\b(REGULAR|SHORT|LONG|TALL)\b", re.IGNORECASE)
_LINE_NUMBER_RE = re.compile(r"^(\d+)\.\d+$")
_NIKE_SIZE_TOKENS = {
    "XXS", "XS", "S", "M", "L", "XL", "XXL", "XXXL", "MTT",
    "2XL", "3XL", "4XL", "5XL", "1SIZE",
}


# ---------------------------------------------------------------------------
# Column helpers
# ---------------------------------------------------------------------------

def _column_index(col_key):
    m = _ORDERED_COL_RE.match(str(col_key).strip())
    return int(m.group(1)) if m else None


def _ordered_row_items(row):
    items = list((row or {}).items())
    parsed = []
    for key, value in items:
        m = _ORDERED_COL_RE.match(str(key).strip())
        if not m:
            return items
        parsed.append((int(m.group(1)), key, value))
    parsed.sort(key=lambda x: x[0])
    return [(k, v) for _, k, v in parsed]


# ---------------------------------------------------------------------------
# Cell parsing
# ---------------------------------------------------------------------------

def _header_field(text):
    key_norm = _normalize_key_text(text)
    if not key_norm:
        return None
    if key_norm in _HEADER_KEYWORD_MAP:
        return _HEADER_KEYWORD_MAP[key_norm]
    if "quantity" in key_norm or key_norm == "qty":
        return "qty"
    return None


def _parse_numeric_row_no(text):
    raw = _collapse_spaces(text)
    return int(raw) if raw and raw.isdigit() else None


def _parse_nike_quantity(text):
    raw = _collapse_spaces(text).replace(",", "")
    if not raw or not re.search(r"\d", raw):
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if value <= 0:
        return None
    rounded = round(value)
    return int(rounded) if abs(value - rounded) <= 1e-9 else None


def _find_line_label(values):
    for value in values:
        raw = _collapse_spaces(value)
        if raw:
            m = _LINE_LABEL_RE.match(raw)
            if m:
                return f"L{int(m.group(1))}"
    return ""


def _parse_fallback_row_no(text):
    raw = _collapse_spaces(text).upper()
    if raw.isdigit():
        return int(raw)
    # Excel sometimes renders item number 1 as TRUE after PDF conversion.
    if raw == "TRUE":
        return 1
    return None


def _find_nike_size_cell(ordered_items):
    for pos, (key, value) in enumerate(ordered_items):
        raw = _collapse_spaces(value).upper()
        if raw in _NIKE_SIZE_TOKENS:
            return pos, key, raw
    return None, None, ""


def _join_row_values(ordered_items):
    return _collapse_spaces(" ".join(
        _collapse_spaces(value)
        for _, value in ordered_items
        if _collapse_spaces(value)
    ))


def _row_has_label(ordered_items):
    return any(_collapse_spaces(value).upper() == "LABEL" for _, value in ordered_items)


def _row_code_fragment(ordered_items):
    values = [
        _collapse_spaces(value)
        for _, value in ordered_items
        if _collapse_spaces(value)
    ]
    joined = _collapse_spaces(" ".join(values))
    if not joined:
        return ""

    compact = joined.replace(" ", "")
    m = re.search(r"\b(\d{4,6})(REGULAR|SHORT|LONG|TALL)\b", compact, re.IGNORECASE)
    if m:
        return f"{m.group(1)} {m.group(2).upper()}"
    if re.search(r"IM#?\s*\d{3,}", joined, re.IGNORECASE):
        return joined
    if re.search(r"\b\d{3,}\s*/\s*\d{3,}", joined):
        return joined
    if re.search(r"\b\d{3,6}\s+(?:REGULAR|SHORT|LONG|TALL)\b", joined, re.IGNORECASE):
        return joined
    if re.fullmatch(r"\d{4,6}", compact):
        return compact
    return ""


def _fallback_quantity_after_size(ordered_items, size_pos):
    for _, value in ordered_items[size_pos + 1:size_pos + 4]:
        qty = _parse_nike_quantity(value)
        if qty is not None:
            return qty
    return None


def _detect_nike_line_block_table_without_headers(table):
    """
    Fallback for Excel-to-PDF extraction where the Nike line-item header is
    fragmented or lost, but the item rows still keep the row/label/size/qty shape.
    """
    if not isinstance(table, list):
        return None

    data_rows = []
    pending_code_fragments = []

    for row in table:
        if not isinstance(row, dict):
            continue

        ordered_items = _ordered_row_items(row)
        ordered_values = [_collapse_spaces(value) for _, value in ordered_items]
        size_pos, _, size = _find_nike_size_cell(ordered_items)
        line_label = _find_line_label(ordered_values)
        row_no = _parse_fallback_row_no(ordered_items[0][1]) if ordered_items else None
        code_fragment = _row_code_fragment(ordered_items)

        if row_no is not None and size and _row_has_label(ordered_items):
            qty = _fallback_quantity_after_size(ordered_items, size_pos)
            if qty is None:
                pending_code_fragments = []
                continue

            code_text = _collapse_spaces(" ".join(
                fragment for fragment in pending_code_fragments + [code_fragment]
                if fragment
            ))
            data_rows.append({
                "row_no": str(row_no),
                "code": code_text,
                "size": size,
                "qty": str(qty),
                "line_label": line_label,
            })
            pending_code_fragments = []
            continue

        if data_rows and code_fragment and re.search(r"IM#?\s*\d{3,}", code_fragment, re.IGNORECASE):
            pending_code_fragments = [code_fragment]
            continue

        if data_rows and code_fragment:
            data_rows.append({
                "row_no": "",
                "code": code_fragment,
                "size": "",
                "qty": "",
                "line_label": line_label,
            })
            continue

        if data_rows and line_label:
            data_rows.append({
                "row_no": "",
                "code": "",
                "size": "",
                "qty": "",
                "line_label": line_label,
            })
            continue

        if not data_rows and code_fragment:
            pending_code_fragments.append(code_fragment)

    item_count = sum(1 for row in data_rows if row.get("row_no"))
    if item_count < 1:
        return None

    joined_codes = " ".join(row.get("code", "") for row in data_rows)
    if not re.search(r"IM#?\s*\d{3,}", joined_codes, re.IGNORECASE):
        return None

    return {
        "column_map": {
            "row_no": "row_no",
            "code": "code",
            "size": "size",
            "qty": "qty",
        },
        "data_rows": data_rows,
    }


# ---------------------------------------------------------------------------
# Table detection
# ---------------------------------------------------------------------------

def _detect_nike_line_block_table(table):
    """Return column_map + data_rows if table has the Nike line-block shape."""
    if not isinstance(table, list):
        return None

    # Direct dict-key headers (no header row needed)
    if table and isinstance(table[0], dict):
        direct_map = {k: _header_field(k) for k in table[0] if _header_field(k)}
        if _REQUIRED_HEADER_FIELDS <= set(direct_map.values()):
            return {"column_map": direct_map, "data_rows": table}

    # Header embedded in a row's cell values
    for row_idx, row in enumerate(table):
        if not isinstance(row, dict):
            continue
        header_map = {
            col_key: _header_field(cell_value)
            for col_key, cell_value in _ordered_row_items(row)
            if _header_field(cell_value)
        }
        if _REQUIRED_HEADER_FIELDS <= set(header_map.values()):
            return {"column_map": header_map, "data_rows": table[row_idx + 1:]}

    return _detect_nike_line_block_table_without_headers(table)


# ---------------------------------------------------------------------------
# Quantity-column resolution
# ---------------------------------------------------------------------------

def _resolve_effective_qty_key(data_rows, row_no_key, hinted_qty_key):
    """Find the best quantity column near the hinted one by scoring data rows."""
    if not data_rows or not hinted_qty_key:
        return hinted_qty_key

    ordered_keys = next(
        ([k for k, _ in _ordered_row_items(row)] for row in data_rows if isinstance(row, dict)),
        [],
    )
    if not ordered_keys:
        return hinted_qty_key

    pos_of = {k: i for i, k in enumerate(ordered_keys)}

    hinted_pos = pos_of.get(hinted_qty_key)
    if hinted_pos is None:
        hinted_idx = _column_index(hinted_qty_key)
        for k in ordered_keys:
            if _column_index(k) == hinted_idx:
                hinted_pos = pos_of[k]
                hinted_qty_key = k
                break

    if hinted_pos is None:
        return hinted_qty_key

    best_key, best_score, best_dist = hinted_qty_key, -1, 999
    for offset in (0, -1, 1, -2, 2):
        pos = hinted_pos + offset
        if not (0 <= pos < len(ordered_keys)):
            continue
        candidate = ordered_keys[pos]
        score = sum(
            1 for row in data_rows
            if isinstance(row, dict)
            and _parse_numeric_row_no(row.get(row_no_key, "")) is not None
            and _parse_nike_quantity(row.get(candidate, "")) is not None
        )
        dist = abs(offset)
        if score > best_score or (score == best_score and dist < best_dist):
            best_key, best_score, best_dist = candidate, score, dist

    return best_key


# ---------------------------------------------------------------------------
# Entry extraction from a single table
# ---------------------------------------------------------------------------

# Extracts all row entries from a Nike line-block table, handling continuation rows
def _extract_nike_line_entries(page_name, table):
    detected = _detect_nike_line_block_table(table)
    if not detected:
        return []

    col = detected["column_map"]
    data_rows = detected["data_rows"]

    _key = lambda field: next((k for k, f in col.items() if f == field), None)
    row_no_key = _key("row_no")
    code_key   = _key("code")
    size_key   = _key("size")
    qty_key    = _resolve_effective_qty_key(data_rows, row_no_key, _key("qty"))

    entries, current = [], None

    for row in data_rows:
        if not isinstance(row, dict):
            continue

        ordered_vals = [_collapse_spaces(v) for _, v in _ordered_row_items(row)]
        row_no     = _parse_numeric_row_no(row.get(row_no_key, ""))
        code_text  = _collapse_spaces(row.get(code_key, ""))
        line_label = _find_line_label(ordered_vals)

        if row_no is not None:
            qty_value = _parse_nike_quantity(row.get(qty_key, ""))
            if not qty_value:
                current = None
                continue

            current = {
                "page":           page_name,
                "row_no":         row_no,
                "size":           _collapse_spaces(row.get(size_key, "")),
                "qty":            qty_value,
                "line_label":     line_label or (current["line_label"] if current else ""),
                "code_fragments": [code_text] if code_text else [],
                "all_values":     [v for v in ordered_vals if v],
            }
            entries.append(current)

        elif current is not None:
            if code_text:
                current["code_fragments"].append(code_text)
            if line_label:
                current["line_label"] = line_label
            current["all_values"].extend(v for v in ordered_vals if v)

    return entries


# ---------------------------------------------------------------------------
# Page-level collection & deduplication
# ---------------------------------------------------------------------------

# Creates a unique fingerprint for an entry used for deduplication
def _entry_signature(entry):
    return (
        entry.get("page", ""),
        entry.get("row_no"),
        entry.get("size", ""),
        entry.get("qty"),
        entry.get("line_label", ""),
        tuple(entry.get("code_fragments", [])),
    )


# Collects and validates Nike line-block entries from all Excel pages
def _collect_nike_excel_entries(pages):
    """
    Return {entries, candidate_indexes} for Excel pages that look like
    Nike line-block sheets, or None if none qualify.
    """
    entries, candidate_indexes = [], []

    for idx, page in enumerate(pages):
        if _collapse_spaces(page.get("source_type", "")).lower() != "excel":
            continue

        raw = [
            entry
            for table in page.get("tables", [])
            for entry in _extract_nike_line_entries(page.get("page", ""), table)
        ]

        # Deduplicate within the page
        seen, page_entries = set(), []
        for entry in raw:
            sig = _entry_signature(entry)
            if sig not in seen:
                seen.add(sig)
                page_entries.append(entry)

        if not page_entries:
            continue

        candidate_indexes.append(idx)
        entries.extend(page_entries)

    unique_labels = {e["line_label"] for e in entries if e.get("line_label")}
    if len(unique_labels) < 2:
        return None

    has_im_code = any(
        re.search(r"IM#?\s*\d{6,}\s*/\s*\d{3,}\s*/?",
                  " ".join(e.get("code_fragments", [])), re.IGNORECASE)
        for e in entries
    )
    if not has_im_code:
        return None

    return {"entries": entries, "candidate_indexes": candidate_indexes} if entries else None


# ---------------------------------------------------------------------------
# Nike product-code parsing
# ---------------------------------------------------------------------------

# Parses Nike IM# product code fragments into ordered_item, fit_modifier, size_matrix, inseam_style
def _parse_nike_code_bundle(texts):
    values = [_collapse_spaces(t) for t in texts if _collapse_spaces(t)]
    if not values:
        return {}

    joined  = " ".join(values)
    compact = joined.replace(" ", "")

    ordered_item = fit_modifier = size_matrix = inseam_style = ""

    m = _IM_CODE_RE.search(joined)
    if not m:
        m = _IM_CODE_RE.search(compact)
    if m:
        ordered_item  = m.group(1) or ""
        fit_modifier  = m.group(2) or ""
        size_matrix   = m.group(3) or ""

    if not ordered_item:
        m = _IM_SIMPLE_RE.search(compact)
        if m:
            ordered_item = m.group(1)

    if not fit_modifier and ordered_item:
        m = re.search(
            rf"IM#?\s*{re.escape(ordered_item)}\s*/\s*(\d{{3,}})\s*/?",
            joined, re.IGNORECASE,
        )
        if m:
            fit_modifier = m.group(1)

    if not size_matrix:
        for text in values:
            for candidate in re.findall(r"\b\d{4,6}\b", text):
                if candidate not in {ordered_item, fit_modifier}:
                    size_matrix = candidate
                    break
            if size_matrix:
                break

    m = _INSEAM_RE.search(joined)
    if m:
        inseam_style = m.group(1).upper()

    return {k: v for k, v in {
        "ordered_item": ordered_item,
        "fit_modifier": fit_modifier,
        "size_matrix":  size_matrix,
        "inseam_style": inseam_style,
    }.items() if v}


# ---------------------------------------------------------------------------
# PDF reference groups
# ---------------------------------------------------------------------------

# Reads PDF reference pages and returns sorted list of expected line groups with quantities
def _expected_pdf_groups(reference_pages):
    groups = []

    for page in reference_pages:
        if _collapse_spaces(page.get("source_type", "")).lower() == "excel":
            continue

        line_number = _collapse_spaces(page.get("kv_display", {}).get("line_number", ""))
        m = _LINE_NUMBER_RE.match(line_number)
        if not m:
            continue

        qty_norm = _collapse_spaces(page.get("kv_normalized", {}).get("ordered_quantity", ""))
        qty = int(qty_norm) if qty_norm.isdigit() else None
        if qty is None:
            size_map = _extract_size_qty_map(page.get("tables", []))
            qty = sum(size_map.values()) if size_map else None

        if not qty or qty <= 0:
            return []

        groups.append({
            "page":        page,
            "line_number": line_number,
            "line_index":  int(m.group(1)),
            "expected_qty": qty,
        })

    groups.sort(key=lambda g: g["line_index"])
    return groups


# ---------------------------------------------------------------------------
# Virtual page construction
# ---------------------------------------------------------------------------

# Collects shared non-row-scoped key-value pairs from candidate Excel pages
def _base_pairs_from_candidate_pages(pages, candidate_indexes):
    pairs, seen = [], set()
    for idx in candidate_indexes:
        page = pages[idx]
        kv_display  = page.get("kv_display", {}) if isinstance(page, dict) else {}
        kv_raw_keys = page.get("kv_raw_keys", {}) if isinstance(page, dict) else {}
        for field, display_value in kv_display.items():
            if field in _ROW_SCOPED_FIELDS or field in seen:
                continue
            display = _collapse_spaces(display_value)
            if not display:
                continue
            raw_key = kv_raw_keys.get(field) or FIELD_LABELS.get(field, field.replace("_", " ").title())
            pairs.append((raw_key, display))
            seen.add(field)
    return pairs


# Builds a fully structured virtual page dict from raw key-value pairs and table rows
def _build_virtual_page(page_name, kv_pairs, table_rows):
    kv_display, kv_normalized, kv_raw_keys = {}, {}, {}
    anchor_values = defaultdict(set)

    for raw_key, raw_value in kv_pairs:
        canonical = _canonical_field_for_key(raw_key, raw_value) \
                    or _normalize_key_text(raw_key).replace(" ", "_")

        display = _collapse_spaces(raw_value)
        if not display:
            continue

        normalized = (
            _normalize_field_value(canonical, display)
            if canonical in FIELD_LABELS else display.lower()
        )
        if not normalized:
            continue

        is_priority = canonical in PRIORITY_FIELDS_SET
        priority_ok = not is_priority or _is_valid_priority_value(canonical, normalized)
        if not priority_ok and canonical not in _DISPLAY_PRESERVE_FIELDS:
            continue

        if canonical not in kv_display:
            kv_display[canonical]    = display
            kv_normalized[canonical] = normalized
            kv_raw_keys[canonical]   = _collapse_spaces(raw_key)

        if canonical not in ANCHOR_WEIGHTS:
            continue
        if is_priority and not priority_ok:
            continue
        if canonical == "customer_po_no" and not _is_valid_priority_value("customer_po_no", normalized):
            continue
        if canonical == "order_number" and not normalized.isdigit():
            continue
        if canonical == "line_number" and "." not in normalized:
            continue
        anchor_values[canonical].add(normalized)

    return {
        "page":                page_name,
        "kv_display":          kv_display,
        "kv_normalized":       kv_normalized,
        "kv_raw_keys":         kv_raw_keys,
        "anchor_values":       anchor_values,
        "tables":              [table_rows] if table_rows else [],
        "source_type":         "excel",
        "comparison_template": "nike_line_block_excel",
    }


# Matches Excel entries to PDF reference groups by quantity and builds one virtual page per group
def _build_virtual_pages_from_entries(reference_pages, candidate_pages):
    collected = _collect_nike_excel_entries(candidate_pages)
    if not collected:
        return None

    reference_groups = _expected_pdf_groups(reference_pages)
    if not reference_groups:
        return None

    entries = collected["entries"]
    if len(entries) < len(reference_groups):
        return None

    base_pairs    = _base_pairs_from_candidate_pages(candidate_pages, collected["candidate_indexes"])
    entry_index   = 0
    virtual_pages = []

    # Build document-level IM# code fallback from ALL entries across all groups.
    # Continuation rows (L2, L3, L5, L6 etc.) often have only the size-matrix
    # fragment (e.g. "9687 TALL") without repeating the full IM#xxx/yyy/ prefix,
    # so their per-group parse comes back with empty ordered_item / fit_modifier.
    _all_fragments = [
        fragment
        for entry in entries
        for fragment in entry.get("code_fragments", [])
    ]
    _doc_parsed       = _parse_nike_code_bundle(_all_fragments)
    _doc_ordered_item = _doc_parsed.get("ordered_item", "")
    _doc_fit_modifier = _doc_parsed.get("fit_modifier", "")

    for group in reference_groups:
        expected_qty     = group["expected_qty"]
        grouped_entries  = []
        running_qty      = 0

        while entry_index < len(entries) and running_qty < expected_qty:
            entry = entries[entry_index]
            grouped_entries.append(entry)
            running_qty += entry.get("qty", 0) or 0
            entry_index += 1

        if not grouped_entries or running_qty != expected_qty:
            return None

        parsed = _parse_nike_code_bundle(
            fragment
            for entry in grouped_entries
            for fragment in entry.get("code_fragments", [])
        )
        # Fall back to document-level values for groups whose continuation
        # rows don't repeat the full IM# prefix (e.g. L2 only has "9687 TALL")
        if not parsed.get("ordered_item") and _doc_ordered_item:
            parsed["ordered_item"] = _doc_ordered_item
        if not parsed.get("fit_modifier") and _doc_fit_modifier:
            parsed["fit_modifier"] = _doc_fit_modifier
        if not parsed.get("size_matrix") and _doc_parsed.get("size_matrix"):
            parsed["size_matrix"] = _doc_parsed["size_matrix"]

        kv_pairs = list(base_pairs) + [
            ("Line Number",      group["line_number"]),
            ("Ordered Quantity", str(expected_qty)),
        ]
        for label, field in (
            ("Ordered Item", "ordered_item"),
            ("Fit Modifier", "fit_modifier"),
            ("Size Matrix",  "size_matrix"),
            ("Inseam Style", "inseam_style"),
        ):
            if parsed.get(field):
                kv_pairs.append((label, parsed[field]))

        table_rows = [
            {"Size": _collapse_spaces(e.get("size", "")), "Ordered Qty": str(e["qty"])}
            for e in grouped_entries
            if _collapse_spaces(e.get("size", "")) and e.get("qty") is not None
        ]

        page_name = f"{grouped_entries[0]['page']}_line_l{group['line_index']}"
        virtual_pages.append(_build_virtual_page(page_name, kv_pairs, table_rows))

    if entry_index != len(entries):
        return None

    # Splice virtual pages in place of the first candidate page; drop all candidate pages
    candidate_set = set(collected["candidate_indexes"])
    first_candidate = min(candidate_set)
    result, inserted = [], False

    for idx, page in enumerate(candidate_pages):
        if idx == first_candidate and not inserted:
            result.extend(virtual_pages)
            inserted = True
        if idx not in candidate_set:
            result.append(page)

    if not inserted:
        result.extend(virtual_pages)

    return result


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

# Public entry point — expands Nike Excel pages into virtual pages if they qualify
def _maybe_expand_nike_line_block_excel_pages(reference_pages, candidate_pages):
    if not reference_pages or not candidate_pages:
        return candidate_pages

    has_excel = any(
        _collapse_spaces(p.get("source_type", "")).lower() == "excel"
        for p in candidate_pages
    )
    if not has_excel:
        return candidate_pages

    expanded = _build_virtual_pages_from_entries(reference_pages, candidate_pages)
    return expanded if expanded is not None else candidate_pages
