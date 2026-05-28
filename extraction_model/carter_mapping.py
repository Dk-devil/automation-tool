import re
import json

# ──────────────────────────────────────────────────────────────────────────────
# NORMALISATION HELPERS
# ──────────────────────────────────────────────────────────────────────────────
def _norm_key(value: str) -> str:
    """Lowercase, strip punctuation/whitespace → compact string for fuzzy matching."""
    return re.sub(r"[^a-z0-9]+", "", str(value or "").lower())

def _norm_value(value) -> str:
    """Stringify and collapse whitespace for value comparison."""
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    cleaned = re.sub(r"\s+", " ", str(value).strip())
    return cleaned

def _values_match(a, b) -> bool:
    """True when two cell values are semantically equal."""
    na = _norm_value(a).replace(",", "").upper()
    nb = _norm_value(b).replace(",", "").upper()
    return na == nb

# Central list of Carter field variants. Use these logical keys everywhere
# instead of repeating column/header spellings through the mapping code.
KEY_MAP = {

    "po": (
        "PO",
        "PO#",
        "PO Number",
        "Customer PO",
        "Customer PO#",
    ),
    "color": (
        "Color",
        "COLOR",
        "Colour",
        "COLOUR",
    ),

    "purchase_order_no": (
        "Purchase Order No.",
        "Purchase Order No",
        "PO No.",
        "PO No",
        "Order PO",
        "Order/PO",
    ),
    "vin_quarter": (
        "VIN#/Quarter",
        "VIN# / Quarter",
        "VIN Quarter",
        "VIN#",
    ),
    "quarter_year": (
        "Quarter Year",
        "QTR Year",
        "Quarter/Year",
    ),
    "fibre_content": (
        "Fibre Content",
        "Fibre Content (成份)",
        "Fibre Content (鎴愪唤)",
        "Fiber Content",
    ),
    "country_of_origin": (
        "Country of Origin",
        "Country of Origin (產地)",
        "Country of Origin (鐢㈠湴)",
        "COO",
    ),
    "style": (
        "Style#",
        "Style #",
        "STYLE",
        "Style",
    ),
    "customer_item": (
        "Customer item#",
        "Customer Item#",
        "CUSTOMER ITEM#",
        "Customer Item",
        "CustomerItem",
    ),
    "avery_part": (
        "Avery Part#",
        "AVERY PART#",
        "Part#",
        "PART#",
        "Part",
    ),
    "sbu": (
        "SBU",
    ),
    "program": (
        "PROGRAM",
        "Program",
    ),
    "season_year": (
        "Season Year",
        "SEASON YEAR",
        "Season year",
    ),
    "size": (
        "SIZE",
        "Size",
        "size",
    ),
    "upc": (
        "UPC",
        "UPC Code",
        "UPC#",
        "UPC NO",
        "UPCNO",
        "UPC Code#",
    ),
    "ean": (
        "Sam's EAN13",
        "SAMS EAN13",
        "EAN13",
        "EAN",
        "Sam's EAN",
        "Sams EAN13",
        "EAN 13",
        "SAMSEAN13",
    ),
    "made_in": (
        "Made in",
        "Made In",
        "MADE IN",
    ),
}

KEY_NORM_MAP = {
    logical_key: {_norm_key(variant) for variant in variants}
    for logical_key, variants in KEY_MAP.items()
}

def _key_matches(value: str, logical_key: str) -> bool:
    return _norm_key(value) in KEY_NORM_MAP.get(logical_key, set())

def _canonical_key(value: str) -> str:
    norm = _norm_key(value)
    for logical_key, variants in KEY_NORM_MAP.items():
        if norm in variants:
            return logical_key
    return norm

def _get_col_value(row: dict, logical_key: str) -> str:
    """Get a row value using a logical key from KEY_MAP."""
    if not row:
        return ""
    for k, v in row.items():
        if _key_matches(k, logical_key):
            return str(v or "").strip()
    return ""

def _get_flat_value(flat: dict, logical_key: str) -> str:
    """Get a KV value using a logical key from KEY_MAP."""
    if not flat:
        return ""
    for k, v in flat.items():
        if _key_matches(k, logical_key):
            return str(v or "").strip()
    return ""

# ──────────────────────────────────────────────────────────────────────────────
# KV EXTRACTION
# ──────────────────────────────────────────────────────────────────────────────
def _iter_kv_items(kv_pairs):
    if isinstance(kv_pairs, dict):
        yield from kv_pairs.items()
    elif isinstance(kv_pairs, list):
        for item in kv_pairs:
            if not isinstance(item, dict):
                continue
            if "key" in item and "value" in item:
                yield item["key"], item["value"]
            else:
                items = list(item.items())
                if len(items) >= 2:
                    yield items[0][1], items[1][1]

def _flatten_pdf_kv(payload: dict) -> dict:
    """Merge all per-page KV pairs from a PDF payload into a single dict."""
    flat = {}
    pdf_kv = payload.get("pdf_kv_pairs") or {}
    if isinstance(pdf_kv, dict):
        for _page, kv in sorted(pdf_kv.items()):
            for k, v in _iter_kv_items(kv):
                if k:
                    flat[str(k).strip()] = v
    return flat

def _flatten_excel_kv(payload: dict) -> dict:
    """Pull KV pairs from an Excel payload."""
    flat = {}

    pdf_kv = payload.get("pdf_kv_pairs") or {}
    if isinstance(pdf_kv, dict):
        for _page, kv in sorted(pdf_kv.items()):
            for k, v in _iter_kv_items(kv):
                if k:
                    flat[str(k).strip()] = v

    for section in payload.get("grouped_sections") or []:
        for row in section.get("rows") or []:
            for k, v in _iter_kv_items(row):
                if k:
                    flat[str(k).strip()] = v

    excel_tables = payload.get("excel_tables") or {}
    if isinstance(excel_tables, dict):
        for _page, tables in excel_tables.items():
            if not isinstance(tables, list):
                continue
            for table in tables:
                if not isinstance(table, list):
                    continue
                for row in table:
                    if not isinstance(row, dict):
                        continue
                    for k, v in _iter_kv_items(row):
                        if k:
                            flat[str(k).strip()] = v

    return flat

# ──────────────────────────────────────────────────────────────────────────────
# TABLE EXTRACTION
# ──────────────────────────────────────────────────────────────────────────────
def _collect_pdf_tables(payload: dict) -> list:
    result = []
    tables_by_page = payload.get("pdf_tables") or payload.get("tables_json") or {}
    if not isinstance(tables_by_page, dict):
        return result
    for page_key, tables in sorted(tables_by_page.items()):
        if not isinstance(tables, list):
            continue
        for t_idx, table in enumerate(tables):
            label = f"{page_key} / table_{t_idx + 1}"
            if not isinstance(table, list):
                continue
            for r_idx, row in enumerate(table):
                if not isinstance(row, dict):
                    continue
                result.append({"label": label, "row_index": r_idx, "data": row})
    return result

def _collect_excel_tables(payload: dict) -> list:
    result = []

    excel_tables = payload.get("excel_tables") or {}
    if isinstance(excel_tables, dict):
        for page_key, tables in sorted(excel_tables.items()):
            if not isinstance(tables, list):
                continue
            for t_idx, table in enumerate(tables):
                label = f"{page_key} / table_{t_idx + 1}"
                if not isinstance(table, list):
                    continue
                for r_idx, row in enumerate(table):
                    if isinstance(row, dict):
                        result.append({"label": label, "row_index": r_idx, "data": row})

    page_wise = payload.get("page_wise") or {}
    if isinstance(page_wise, dict) and not result:
        for page_key, page_data in sorted(page_wise.items()):
            if not isinstance(page_data, dict):
                continue
            for t_idx, table in enumerate(page_data.get("tables") or []):
                label = f"{page_key} / table_{t_idx + 1}"
                if not isinstance(table, list):
                    continue
                for r_idx, row in enumerate(table):
                    if isinstance(row, dict):
                        result.append({"label": label, "row_index": r_idx, "data": row})

    return result

# ──────────────────────────────────────────────────────────────────────────────
# KV MATCHING
# ──────────────────────────────────────────────────────────────────────────────
def _build_norm_index(flat: dict) -> dict:
    return {_canonical_key(k): k for k in flat}

def _match_kv(pdf_flat: dict, excel_flat: dict) -> tuple:
    field_rows = []
    pdf_index   = _build_norm_index(pdf_flat)
    excel_index = _build_norm_index(excel_flat)

    all_norm_keys = set(pdf_index) | set(excel_index)
    used_pdf   = set()
    used_excel = set()

    for norm in sorted(all_norm_keys):
        pdf_orig   = pdf_index.get(norm)
        excel_orig = excel_index.get(norm)

        pdf_val   = pdf_flat.get(pdf_orig, "")    if pdf_orig   else ""
        excel_val = excel_flat.get(excel_orig, "") if excel_orig else ""

        field_label = pdf_orig or excel_orig

        if pdf_orig and excel_orig:
            used_pdf.add(pdf_orig)
            used_excel.add(excel_orig)
            status = "matched" if _values_match(pdf_val, excel_val) else "mismatched"
        elif pdf_orig:
            used_pdf.add(pdf_orig)
            status = "missing_in_excel"
        else:
            used_excel.add(excel_orig)
            status = "missing_in_pdf"

        field_rows.append({
            "field":       field_label,
            "pdf_value":   _norm_value(pdf_val),
            "excel_value": _norm_value(excel_val),
            "status":      status,
        })

    unmapped_pdf   = [k for k in pdf_flat   if k not in used_pdf]
    unmapped_excel = [k for k in excel_flat if k not in used_excel]
    return field_rows, unmapped_pdf, unmapped_excel

# ──────────────────────────────────────────────────────────────────────────────
# TABLE MATCHING
# ──────────────────────────────────────────────────────────────────────────────
def _match_tables(pdf_tables: list, excel_tables: list) -> list:
    table_rows_out = []

    excel_index: dict[str, dict[int, dict]] = {}
    for entry in excel_tables:
        nlabel = _norm_key(entry["label"])
        excel_index.setdefault(nlabel, {})[entry["row_index"]] = entry["data"]

    seen_labels = set()

    for entry in pdf_tables:
        nlabel   = _norm_key(entry["label"])
        seen_labels.add(nlabel)
        row_idx  = entry["row_index"]
        pdf_data = entry["data"]

        excel_row = (excel_index.get(nlabel) or {}).get(row_idx, {})

        all_cols    = set(_canonical_key(c) for c in pdf_data) | set(_canonical_key(c) for c in excel_row)
        pdf_col_map = {_canonical_key(c): c for c in pdf_data}
        exc_col_map = {_canonical_key(c): c for c in excel_row}

        for nc in sorted(all_cols):
            pdf_orig_col = pdf_col_map.get(nc)
            exc_orig_col = exc_col_map.get(nc)
            pdf_val  = pdf_data.get(pdf_orig_col, "")  if pdf_orig_col else ""
            exc_val  = excel_row.get(exc_orig_col, "") if exc_orig_col else ""
            col_name = pdf_orig_col or exc_orig_col

            if pdf_orig_col and exc_orig_col:
                status = "matched" if _values_match(pdf_val, exc_val) else "mismatched"
            elif pdf_orig_col:
                status = "missing_in_excel"
            else:
                status = "missing_in_pdf"

            table_rows_out.append({
                "table_label": entry["label"],
                "row_index":   row_idx,
                "field":       col_name,
                "pdf_value":   _norm_value(pdf_val),
                "excel_value": _norm_value(exc_val),
                "status":      status,
            })

    for nlabel, row_map in excel_index.items():
        if nlabel in seen_labels:
            continue
        for row_idx, excel_data in sorted(row_map.items()):
            for col, val in excel_data.items():
                table_rows_out.append({
                    "table_label": f"excel_only / {nlabel}",
                    "row_index":   row_idx,
                    "field":       col,
                    "pdf_value":   "",
                    "excel_value": _norm_value(val),
                    "status":      "missing_in_pdf",
                })

    return table_rows_out

# ──────────────────────────────────────────────────────────────────────────────
# PO-BASED STRUCTURED MAPPING
# ──────────────────────────────────────────────────────────────────────────────
def _strip_po_number(raw_po: str) -> str:
    """
    Strip version suffix after first '-'.
    "TC667052-V1"  ->  "TC667052" Also strips spaces.
    """
    raw_po = str(raw_po or "").strip()
    if "-" in raw_po:
        return raw_po.split("-")[0].strip()
    return raw_po

def _parse_vin_quarter(raw: str) -> tuple:
    """
    Parse VIN#/Quarter combined value.
    "11876 Q2"  ->  ("11876", "Q2") Returns ("", "") if not parseable.
    """
    raw = str(raw or "").strip()
    m = re.match(r"^(\d+)\s+([A-Za-z0-9]+)$", raw)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    m = re.match(r"^(\d+)([A-Za-z][A-Za-z0-9]*)$", raw)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    return raw, ""

def _collect_all_excel_rows(payload_b: dict) -> list:
    """
    Return every non-empty row dict from all Excel tables in payload_b.
    Each entry: { col_header: cell_value, ... }
    """
    rows = []

    def _has_meaningful_headers(row: dict) -> bool:
        return any(
            _get_col_value(row, logical_key)
            for logical_key in (
                "purchase_order_no",
                "customer_item",
                "avery_part",
                "season_year",
                "program",
            )
        )

    def _add_table(table):
        if not isinstance(table, list):
            return

        keyed_rows = [
            row for row in table
            if isinstance(row, dict) and _has_meaningful_headers(row)
        ]
        if keyed_rows:
            for row in keyed_rows:
                if any(str(v or "").strip() for v in row.values()):
                    rows.append(row)
            return

        if len(table) < 2:
            return

        header_row = table[0]
        headers = list(header_row.values()) if isinstance(header_row, dict) else []
        for row in table[1:]:
            if not isinstance(row, dict):
                continue
            values = list(row.values())
            named = {}
            for i, h in enumerate(headers):
                h_str = str(h or "").strip()
                v_str = str(values[i] if i < len(values) else "").strip()
                if h_str:
                    named[h_str] = v_str
            if any(v for v in named.values()):
                rows.append(named)

    excel_tables = payload_b.get("excel_tables") or {}
    if isinstance(excel_tables, dict):
        for _page, tables in sorted(excel_tables.items()):
            if isinstance(tables, list):
                for table in tables:
                    _add_table(table)

    page_wise = payload_b.get("page_wise") or {}
    if isinstance(page_wise, dict):
        for _page, page_data in sorted(page_wise.items()):
            if isinstance(page_data, dict):
                for table in page_data.get("tables") or []:
                    _add_table(table)

    for section in payload_b.get("grouped_sections") or []:
        for row in section.get("rows") or []:
            if isinstance(row, dict) and any(v for v in row.values()):
                rows.append(row)

    return rows

def _search_excel_for_po(stripped_po: str, excel_rows: list) -> dict | None:
    """
    Search all excel row dicts for any cell whose value CONTAINS stripped_po.
    Returns the matching row dict or None.
    e.g. stripped_po="TC667053" matches cell "TC667053-26TC02053-MON"
    """
    if not stripped_po:
        return None
    stripped_upper = stripped_po.upper()
    for row in excel_rows:
        for cell_val in row.values():
            if stripped_upper in str(cell_val or "").upper():
                return row
    return None

def _extract_pdf_item(payload_a: dict) -> str:
    """Extract Carter item code such as WAL114197 from PDF KV/table text."""
    pdf_flat = _flatten_pdf_kv(payload_a)

    for k, v in pdf_flat.items():
        text = f"{k} {v}"
        m = re.search(r"\bWAL\d+\b", text, re.IGNORECASE)
        if m:
            return m.group(0).upper()

    for entry in _collect_pdf_tables(payload_a):
        row_text = " ".join(str(v or "") for v in entry.get("data", {}).values())
        m = re.search(r"\bWAL\d+\b", row_text, re.IGNORECASE)
        if m:
            return m.group(0).upper()

    return ""

def _extract_pdf_qty(payload_a: dict, po_suffix: str = "") -> str:
    """
    Read the 總數 (grand-total) column value from the size-breakdown table.
    Falls back to 合計(PCS) NNNN footer pattern if 總數 column not found.
    """
    pdf_tables = payload_a.get("pdf_tables") or payload_a.get("tables_json") or {}
    if not isinstance(pdf_tables, dict):
        return ""

    for _page, tables in sorted(pdf_tables.items()):
        if not isinstance(tables, list):
            continue
        for table in tables:
            if not isinstance(table, list) or len(table) < 2:
                continue

            total_col_key = None
            header_idx    = None
            for idx, row in enumerate(table):
                if not isinstance(row, dict):
                    continue
                for col_key, col_val in row.items():
                    if str(col_val or "").strip() == "總數":
                        total_col_key = col_key
                        header_idx    = idx
                        break
                if total_col_key is not None:
                    break

            if total_col_key is None:
                continue

            for row in table[header_idx + 1:]:
                if not isinstance(row, dict):
                    continue
                raw = str(row.get(total_col_key, "") or "").replace(",", "").strip()
                m = re.match(r"(\d+)", raw)
                if m:
                    return m.group(1)

    # Fallback: 合計(PCS) NNNN in any cell
    for _page, tables in sorted(pdf_tables.items()):
        if not isinstance(tables, list):
            continue
        for table in tables:
            if not isinstance(table, list):
                continue
            for row in table:
                if not isinstance(row, dict):
                    continue
                for val in row.values():
                    m = re.search(r"合計\(PCS\)\s*(\d+)", str(val or ""))
                    if m:
                        return m.group(1)

    return ""

def _po_suffix_from_excel_po(excel_po_full: str) -> str:
    """TC667052-26TC02053-MON -> 26TC02053."""
    parts = [p.strip() for p in str(excel_po_full or "").split("-") if p.strip()]
    return parts[1] if len(parts) >= 2 else ""

def _collect_po_numbers_from_pdf(payload_a: dict) -> list:
    seen = set()
    results = []

    # Keys that unambiguously mean Purchase Order Number (not bare "PO")
    _PO_NO_STRICT = {
        _norm_key(v) for v in (
            "Purchase Order No.", "Purchase Order No",
            "PO No.", "PO No", "Order PO", "Order/PO",
        )
    }

    pdf_kv = payload_a.get("pdf_kv_pairs") or {}
    if isinstance(pdf_kv, dict):
        for _page, kv in sorted(pdf_kv.items()):
            for k, v in _iter_kv_items(kv):
                # Only match strict purchase-order-number keys, not bare "PO"
                if _norm_key(k) in _PO_NO_STRICT:
                    raw = str(v or "").strip()
                    if raw and raw not in seen:
                        seen.add(raw)
                        results.append(raw)

    return results

# ──────────────────────────────────────────────────────────────────────────────
# STYLE / SIZE / UPC / EAN TABLE MAPPING  (new)
# ──────────────────────────────────────────────────────────────────────────────
# Known size tokens used to detect the size-header row in PDF tables
_KNOWN_SIZE_HEADERS = {
    "pre","nb", "03m", "0-3m", "36m", "3-6m", "69m", "6-9m",
    "12m", "18m", "24m", "xs", "s", "m", "l", "xl", "xxl",
    "2t", "3t", "4t", "5t",
}

def _is_size_header(val: str) -> bool:
    """Return True if the value looks like a garment size name."""
    return _norm_key(val) in _KNOWN_SIZE_HEADERS

def _extract_style_from_pdf_kv(payload_a: dict) -> str:
    """
    Return the Style# value from the PDF KV pairs.
    Primary  : key whose normalised form equals 'style' (e.g. 'Style#').
    Fallback : scan all values for a pattern like '1V######'.
    """
    pdf_kv = payload_a.get("pdf_kv_pairs") or {}
    if isinstance(pdf_kv, dict):
        for _page, kv in sorted(pdf_kv.items()):
            for k, v in _iter_kv_items(kv):
                if _key_matches(k, "style"):
                    val = str(v or "").strip()
                    if val:
                        return val

    # Fallback: regex scan across all KV text
    if isinstance(pdf_kv, dict):
        for _page, kv in sorted(pdf_kv.items()):
            for k, v in _iter_kv_items(kv):
                m = re.search(r"\b1[A-Z]\d{6}\b", f"{k} {v}")
                if m:
                    return m.group(0)

    return ""

def _extract_size_qty_from_pdf_tables(payload_a: dict) -> list:
    """
    Scan PDF tables for the quantity grid (the 批號/顔色 size-breakdown table).
    Returns a list of dicts ordered by appearance:
        [{"size": "NB", "qty": "309"}, {"size": "0-3M", "qty": "618"}, ...]
    """
    pdf_tables = payload_a.get("pdf_tables") or payload_a.get("tables_json") or {}
    if not isinstance(pdf_tables, dict):
        return []

    for _page, tables in sorted(pdf_tables.items()):
        if not isinstance(tables, list):
            continue
        for table in tables:
            if not isinstance(table, list) or len(table) < 2:
                continue

            # ── Locate the header row ──────────────────────────────────────
            header_row = None
            header_idx = None
            for idx, row in enumerate(table):
                if not isinstance(row, dict):
                    continue
                vals = [str(v or "").strip() for v in row.values()]
                if sum(1 for v in vals if _is_size_header(v)) >= 3:
                    header_row = row
                    header_idx = idx
                    break

            if header_row is None:
                continue

            # ── Build col_key -> size_name mapping ─────────────────────────
            col_to_size = {
                col_key: str(col_val or "").strip()
                for col_key, col_val in header_row.items()
                if _is_size_header(str(col_val or ""))
            }
            if not col_to_size:
                continue

            # ── Extract quantities from data rows ──────────────────────────
            size_rows = []
            for row in table[header_idx + 1:]:
                if not isinstance(row, dict):
                    continue
                row_text = " ".join(str(v or "") for v in row.values())
                # Skip summary / style-label rows
                if any(marker in row_text for marker in ("總數", "合計", "Style#", "style#")):
                    continue
                # Skip blank rows
                if not any(str(v or "").strip() for v in row.values()):
                    continue

                for col_key, size_name in col_to_size.items():
                    raw_qty = re.sub(r"[,\s]", "", str(row.get(col_key, "") or ""))
                    if re.match(r"^\d+$", raw_qty) and int(raw_qty) > 0:
                        size_rows.append({"size": size_name, "qty": raw_qty})

            if size_rows:
                return size_rows

    return []

def _collect_excel_rows_for_upc(payload_b: dict) -> list:
    """
    Pull every non-empty row dict from all Excel tables in payload_b that may
    contain UPC / EAN data.

    Handles two layouts:
      - Rows already keyed by real headers (STYLE, SIZE, UPC, Sam's EAN13).
      - Raw COL_N rows where the first row is the header.
    """
    rows = []

    def _add_table(table):
        if not isinstance(table, list) or not table:
            return

        if isinstance(table[0], dict):
            first_vals = [_norm_key(str(h)) for h in table[0].values()]
            has_upc_header = any(
                any(t in KEY_NORM_MAP[logical_key] for t in first_vals)
                for logical_key in ("upc", "ean")
            )
            if has_upc_header:
                headers = list(table[0].values())
                for row in table[1:]:
                    if not isinstance(row, dict):
                        continue
                    vals = list(row.values())
                    named = {
                        str(headers[i] or "").strip(): str(vals[i] if i < len(vals) else "").strip()
                        for i in range(len(headers))
                        if str(headers[i] or "").strip()
                    }
                    if any(v for v in named.values()):
                        rows.append(named)
                return

        for row in table:
            if isinstance(row, dict) and any(str(v or "").strip() for v in row.values()):
                rows.append(row)

    excel_tables = payload_b.get("excel_tables") or {}
    if isinstance(excel_tables, dict):
        for _page, tables in sorted(excel_tables.items()):
            if isinstance(tables, list):
                for table in tables:
                    _add_table(table)

    page_wise = payload_b.get("page_wise") or {}
    if isinstance(page_wise, dict):
        for _page, page_data in sorted(page_wise.items()):
            if isinstance(page_data, dict):
                for table in page_data.get("tables") or []:
                    _add_table(table)

    for section in payload_b.get("grouped_sections") or []:
        for row in section.get("rows") or []:
            if isinstance(row, dict) and any(v for v in row.values()):
                rows.append(row)

    return rows

def _find_excel_rows_by_style(style_number: str, excel_rows: list) -> list:
    """
    Return all Excel row dicts where any cell value CONTAINS style_number.
    One matched row per size line is expected when Excel has per-size UPC rows.
    """
    if not style_number:
        return []
    style_upper = style_number.upper().strip()
    return [
        row for row in excel_rows
        if any(style_upper in str(cell or "").upper() for cell in row.values())
    ]

def _build_style_size_rows(payload_a: dict, payload_b: dict) -> list:
    style_number  = _extract_style_from_pdf_kv(payload_a)
    size_qty_list = _extract_size_qty_from_pdf_tables(payload_a)
    excel_rows    = _collect_excel_rows_for_upc(payload_b)
    matched_rows  = _find_excel_rows_by_style(style_number, excel_rows)

    size_to_upc_ean: dict[str, dict] = {}
    fallback_upc = ""
    fallback_ean = ""

    for ex_row in matched_rows:
        upc  = _get_col_value(ex_row, "upc")
        ean  = _get_col_value(ex_row, "ean")
        size = _get_col_value(ex_row, "size")

        if size:
            size_to_upc_ean[size.upper()] = {"upc": upc, "ean": ean}
        else:
            if upc:
                fallback_upc = upc
            if ean:
                fallback_ean = ean

    # ── NEW: promote EAN from any matched row to style-level fallback ──────
    # The EAN13 is stored only on the first (PRE/MIX anchor) row in Excel,
    # not repeated per size. Pull it from whichever size row has it.
    if not fallback_ean:
        for size_data in size_to_upc_ean.values():
            if size_data.get("ean"):
                fallback_ean = size_data["ean"]
                break

    output_rows = []
    for item in size_qty_list:
        size   = item["size"]
        qty    = item["qty"]
        lookup = size_to_upc_ean.get(size.upper(), {})
        output_rows.append({
            "#Zoom# QTY":   qty,
            "SIZE":         size,
            "STYLE":        style_number,
            "UPC":          lookup.get("upc", "") or fallback_upc,
            # Use size-specific EAN if present, else the style-level one
            "EAN":  lookup.get("ean", "") or fallback_ean,
        })

    return output_rows

def _split_payload_by_po(payload_a: dict) -> dict:
    """
    Split a merged multi-PDF payload_a into per-PO sub-payloads.

    The merged payload has pdf_kv_pairs / pdf_tables / tables_json keyed by
    page_1, page_2, ... where consecutive pages may belong to different PDFs
    (each PDF starts a new 'Purchase Order No.' value).
    """
    pdf_kv     = payload_a.get("pdf_kv_pairs") or {}
    pdf_tables = payload_a.get("pdf_tables") or payload_a.get("tables_json") or {}
    excel_tbls = payload_a.get("excel_tables") or {}
    page_wise  = payload_a.get("page_wise") or {}

    # Map each page_key -> stripped PO it belongs to
    page_to_po: dict[str, str] = {}
    if isinstance(pdf_kv, dict):
        for page_key, kv in sorted(pdf_kv.items()):
            for k, v in _iter_kv_items(kv):
                if _key_matches(k, "purchase_order_no"):
                    raw = str(v or "").strip()
                    if raw:
                        page_to_po[page_key] = _strip_po_number(raw)
                        break

    # Propagate: pages with no PO key inherit from the previous page
    last_po = ""
    for page_key in sorted(page_to_po.keys() | pdf_kv.keys() if isinstance(pdf_kv, dict) else set()):
        if page_key in page_to_po:
            last_po = page_to_po[page_key]
        elif last_po:
            page_to_po[page_key] = last_po

    # Group page keys by PO
    po_to_pages: dict[str, list] = {}
    for page_key, po in page_to_po.items():
        po_to_pages.setdefault(po, []).append(page_key)

    if not po_to_pages:
        # Can't split — return the whole payload keyed by empty string
        return {"": payload_a}

    result = {}
    for po, pages in po_to_pages.items():
        sub: dict = {
            "pdf_kv_pairs":  {p: pdf_kv[p]     for p in pages if p in pdf_kv}     if isinstance(pdf_kv, dict)     else {},
            "pdf_tables":    {p: pdf_tables[p]  for p in pages if p in pdf_tables} if isinstance(pdf_tables, dict) else {},
            "tables_json":   {p: pdf_tables[p]  for p in pages if p in pdf_tables} if isinstance(pdf_tables, dict) else {},
            "excel_tables":  {p: excel_tbls[p]  for p in pages if p in excel_tbls} if isinstance(excel_tbls, dict) else {},
            "page_wise":     {p: page_wise[p]   for p in pages if p in page_wise}  if isinstance(page_wise, dict)  else {},
        }
        # Copy scalar/non-page fields unchanged
        for k, v in payload_a.items():
            if k not in sub:
                sub[k] = v
        result[po] = sub

    return result

def _extract_line_attachment_made_in(payload_b: dict) -> str:
    """
    Extract the 'Made in XXXX' country from the Line Attachment section in the Excel payload.

    Looks for a cell containing 'Content or Path:___MADE IN' and extracts
    the country that follows the underscores, e.g. 'MADE IN CHINA_' -> 'CHINA'.
    Falls back to the KV pair keyed 'Made in' from the Excel flat KV.
    """
    # Search table rows for the Shipping Notes cell pattern
    excel_tables = payload_b.get("excel_tables") or {}
    if isinstance(excel_tables, dict):
        for _page, tables in excel_tables.items():
            if not isinstance(tables, list):
                continue
            for table in tables:
                if not isinstance(table, list):
                    continue
                for row in table:
                    if not isinstance(row, dict):
                        continue
                    for val in row.values():
                        text = str(val or "")
                        m = re.search(
                            r"Content or Path\s*:[\s_]*MADE IN\s+([A-Z]+)[\s_]*",
                            text, re.IGNORECASE
                        )
                        if m:
                            return "MADE IN " + m.group(1).strip().upper()

    # Fallback: Excel flat KV under 'Made in'
    excel_flat = _flatten_excel_kv(payload_b)
    val = _get_flat_value(excel_flat, "made_in")
    if val:
        return "MADE IN " + val.upper()

    return ""

def _section_heading(section: dict) -> str:
    return str(section.get("heading") or section.get("title") or section.get("name") or "").strip()

def _section_items(section: dict) -> list:
    items = section.get("items")
    if isinstance(items, list):
        return [str(item or "").strip() for item in items if str(item or "").strip()]

    rows = section.get("rows")
    if isinstance(rows, list):
        result = []
        for row in rows:
            if isinstance(row, dict):
                text = " ".join(str(v or "").strip() for v in row.values() if str(v or "").strip())
            else:
                text = str(row or "").strip()
            if text:
                result.append(text)
        return result

    return []

def _extract_other_reminder_note(payloads: list) -> str:
    """
    Pull numbered point 6 from "Other Reminder for OM", including continuation
    lines until the next numbered point.
    """
    for payload in payloads:
        if not isinstance(payload, dict):
            continue
        for section in payload.get("grouped_sections") or []:
            if not isinstance(section, dict):
                continue
            if _norm_key(_section_heading(section)) != _norm_key("Other Reminder for OM"):
                continue

            collected = []
            collecting = False
            for item in _section_items(section):
                numbered = re.match(r"^\s*(\d+)(?:\s*[,.)]\s*|\s+|$)(.*)$", item)
                if numbered:
                    point_no, text = numbered.groups()
                    if point_no == "6":
                        collected = [text.strip()] if text.strip() else []
                        collecting = True
                        continue
                    if collecting:
                        break

                if collecting and item:
                    collected.append(item)

            note = " | ".join(part for part in collected if part)
            note = re.sub(r"\s+", " ", note).strip()
            if note:
                return note

    return ""

def _build_carter_po_rows(payload_a: dict, payload_b: dict) -> list:

    # Split merged payload into per-PO sub-payloads so each PO gets its own
    # Style#, size qty grid, and item data instead of sharing the first PDF's data.
    po_sub_payloads = _split_payload_by_po(payload_a)

    excel_rows = _collect_all_excel_rows(payload_b)
    pdf_flat   = _flatten_pdf_kv(payload_a)

    # Parse VIN#/Quarter and Quarter Year from PDF flat kv
    vin_quarter_raw = _get_flat_value(pdf_flat, "vin_quarter")
    quarter_year    = _get_flat_value(pdf_flat, "quarter_year")

    vin_number, quarter = _parse_vin_quarter(vin_quarter_raw)

    raw_po_list = _collect_po_numbers_from_pdf(payload_a)
    # Before the loop — extract once from Excel payload
    line_attachment_made_in = _extract_line_attachment_made_in(payload_b)
    other_reminder_note = _extract_other_reminder_note([payload_a, payload_b])

    po_rows = []
    for raw_po in raw_po_list:
        stripped_po = _strip_po_number(raw_po)
        matched_row = _search_excel_for_po(stripped_po, excel_rows)

        excel_po_full = ""
        if matched_row:
            for cell_val in matched_row.values():
                if stripped_po.upper() in str(cell_val or "").upper():
                    excel_po_full = str(cell_val).strip()
                    break

        po_suffix = _po_suffix_from_excel_po(excel_po_full)

        # Use the sub-payload scoped to this PO's pages only, so Style#, size
        # qty grid, item code, and VIN are read from the correct PDF and not
        # contaminated by other PDFs in the merged payload_a.
        po_payload = po_sub_payloads.get(stripped_po) or payload_a

        # Per-PO KV fields
        po_flat = _flatten_pdf_kv(po_payload)
        po_vin_raw = _get_flat_value(po_flat, "vin_quarter")
        po_quarter_year = _get_flat_value(po_flat, "quarter_year")
        po_fibre_content = _get_flat_value(po_flat, "fibre_content")
        po_country_of_origin = _get_flat_value(po_flat, "country_of_origin")
        po_po               = _get_flat_value(po_flat, "po")        # ← NEW
        po_color            = _get_flat_value(po_flat, "color")     # ← NEW
        po_vin_number, po_quarter = _parse_vin_quarter(po_vin_raw)

        pdf_item   = _extract_pdf_item(po_payload)
        excel_item = _get_col_value(matched_row, "customer_item")

        # ── Style / Size / UPC / EAN rows — scoped to this PO's PDF ──────
        style_size_rows = _build_style_size_rows(po_payload, payload_b)

        po_rows.append({
            "po_number":                stripped_po,
            "po_raw":                   raw_po,
            "excel_po_full":            excel_po_full,
            "#Line# PO# 2#":            excel_po_full,
            "#Line# Item":              pdf_item or excel_item,
            "Avery%":                   "Avery%",
            "Part#":                    _get_col_value(matched_row, "avery_part"),
            "#Line# QTY":               _extract_pdf_qty(po_payload, po_suffix),
            "#Zoom#SBU":                _get_col_value(matched_row, "sbu"),
            "#Zoom#PROGRAM":            _get_col_value(matched_row, "program"),
            "#Zoom#SEASON YEAR":        _get_col_value(matched_row, "season_year"),
            "#Zoom#VIN NUMBER":         po_vin_number or vin_number,
            "#Zoom#QUARTER":            po_quarter or quarter,
            "#Zoom#QUARTER YEAR":       po_quarter_year or quarter_year,
            "#Zoom#FIBRE CONTENT":      po_fibre_content,
            "#Zoom#COUNTRY OF ORIGIN":  po_country_of_origin,
            "SHIPPING ONLY NOTE #3":            line_attachment_made_in,
            "#Zoom#PO":                 po_po,
            "#Zoom#COLOR":              po_color,
            "NOTE":                     other_reminder_note,
            # ── per-size style/UPC/EAN breakdown ──────────────────────────
            "style_size_rows":          style_size_rows,
        })
        print(f"po_rows", po_rows)

    print(json.dumps({"po_rows": po_rows}, ensure_ascii=False, indent=2))
    return po_rows

# ──────────────────────────────────────────────────────────────────────────────
# SUMMARY
# ──────────────────────────────────────────────────────────────────────────────
def _build_summary(field_rows: list, table_rows: list) -> dict:
    all_rows         = field_rows + table_rows
    matched          = sum(1 for r in all_rows if r["status"] == "matched")
    mismatched       = sum(1 for r in all_rows if r["status"] == "mismatched")
    missing_in_pdf   = sum(1 for r in all_rows if r["status"] == "missing_in_pdf")
    missing_in_excel = sum(1 for r in all_rows if r["status"] == "missing_in_excel")
    total            = len(all_rows)
    match_pct        = round((matched / total) * 100, 1) if total else 0.0

    return {
        "matched":          matched,
        "mismatched":       mismatched,
        "missing_in_pdf":   missing_in_pdf,
        "missing_in_excel": missing_in_excel,
        "total_fields":     total,
        "match_pct":        match_pct,
    }

# ──────────────────────────────────────────────────────────────────────────────
# PUBLIC ENTRY POINT
# ──────────────────────────────────────────────────────────────────────────────
def run_carter_mapping(payload_a: dict, payload_b: dict) -> dict:

    # ── 1. Flatten KV ────────────────────────────────────────────────────────
    pdf_flat   = _flatten_pdf_kv(payload_a)
    excel_flat = _flatten_excel_kv(payload_b)

    field_rows, unmapped_pdf, unmapped_excel = _match_kv(pdf_flat, excel_flat)

    # ── 2. Match Tables ───────────────────────────────────────────────────────
    pdf_tables   = _collect_pdf_tables(payload_a)
    excel_tables = _collect_excel_tables(payload_b)
    table_rows   = _match_tables(pdf_tables, excel_tables)

    # ── 3. PO-based structured mapping ───────────────────────────────────────
    po_rows = _build_carter_po_rows(payload_a, payload_b)

    # ── 4. Build Summary ──────────────────────────────────────────────────────
    summary = _build_summary(field_rows, table_rows)
    summary["po_rows"] = po_rows

    return {
        "summary":        summary,
        "field_rows":     field_rows,
        "table_rows":     table_rows,
        "unmapped_pdf":   unmapped_pdf,
        "unmapped_excel": unmapped_excel,
        "po_rows":        po_rows,
    }
