import re

import pdfplumber


def _norm_key_token(key: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(key).lower())


def _page_num(page_name):
    m = re.search(r"(\d+)", str(page_name))
    return int(m.group(1)) if m else None


def _clean_pdf_table_cell(value):
    return re.sub(r"\s+", " ", str(value or "").replace("\n", " ")).strip()


def _is_boardriders_line_header(row):
    joined = " ".join(_clean_pdf_table_cell(c).lower() for c in row)
    return (
        "line" in joined
        and "part number" in joined
        and "quantity" in joined
        and ("upc" in joined or "ean" in joined)
    )


def _table_has_line_items(table):
    if not isinstance(table, list) or not table or not isinstance(table[0], dict):
        return False

    first = table[0]
    keys = {_norm_key_token(k) for k in first.keys()}
    if "line" in keys and ("quantity" in keys or "qty" in keys):
        return True

    for row in table:
        if not isinstance(row, dict):
            continue
        for k, v in row.items():
            nk = _norm_key_token(k)
            sv = str(v or "").strip()
            if nk in {"line", "line#", "lineno", "linenumber"} and sv.isdigit():
                return True
            if nk in {"partnumber", "part"} and sv.upper().startswith("CB"):
                return True
    return False


def _is_total_only_table(table):
    if not isinstance(table, list) or not table:
        return False
    if not all(isinstance(row, dict) for row in table):
        return False

    has_total = False
    has_data = False
    for row in table:
        values = [str(v or "").strip() for v in row.values()]
        joined = " ".join(values).lower()
        if "total quantity" in joined:
            has_total = True
            continue

        for key, value in row.items():
            nk = _norm_key_token(key)
            sv = str(value or "").strip()
            if nk in {"line", "line#", "lineno", "linenumber"} and sv.isdigit():
                has_data = True
                break
            if nk in {"partnumber", "part"} and sv.upper().startswith("CB"):
                has_data = True
                break

    return has_total and not has_data



_DBDR_CUT_STYLE_HEADERS = [
    "Line #",
    "CE & UKCA_Mark",
    "Cut",
    "Style",
    "Utah Sterilization Permit No.",
    "Quantity",
]

_DBDR_GARMENT_PARTS_HEADERS = [
    "Line #",
    "Part Number",
    "COO",
    "Garment Parts/Fiber Content",
    "Care Code",
    "Quantity",
]
 
 
def _is_dbdr_cut_style_pdf(full_text: dict) -> bool:
    """
    Return True when the PDF is a DBDR-style Avery order form.
 
    Heuristic: the words 'Avery Dennison Rotary Part Number' or
    'Avery Dennison Thermal Part Number' appear anywhere in the document
    text (they are KV pairs on page 2, not table columns).
    """
    for page_lines in full_text.values():
        for line in page_lines.values():
            ln = str(line).lower()
            if (
                "avery dennison rotary part number" in ln
                or "avery dennison thermal part number" in ln
            ):
                return True
    return False
 
 
def _is_dbdr_line_header(row: list) -> bool:
    """
    Detect the DBDR table header row.
 
    Must contain: 'line' + 'quantity' + 'cut' + 'style'
    Must NOT contain: 'part number' or 'upc'  (that would be the old template)
    """
    joined = " ".join(_clean_pdf_table_cell(c).lower() for c in row)
    return (
        "line" in joined
        and "quantity" in joined
        and "cut" in joined
        and "style" in joined
        and "part number" not in joined
        and "upc" not in joined
    )


def _is_dbdr_garment_parts_header(row: list) -> bool:
    """
    Detect the newer DBDR garment-parts table header.

    Must contain:
    - line
    - part number
    - coo
    - garment parts / fiber content
    - care code
    - quantity
    """
    joined = " ".join(_clean_pdf_table_cell(c).lower() for c in row)
    return (
        "line" in joined
        and "part number" in joined
        and "coo" in joined
        and "quantity" in joined
        and "care code" in joined
        and ("garment parts" in joined or "fiber content" in joined)
    )
 
 
def _dbdr_cut_style_total_row(total: str) -> dict:
    """Build a Total Quantity sentinel row using DBDR headers."""
    row = {h: "" for h in _DBDR_CUT_STYLE_HEADERS}
    row["Line #"] = "Total Quantity"
    row["Quantity"] = str(total).strip()
    return row


def _dbdr_garment_parts_total_row(total: str) -> dict:
    """Build a Total Quantity sentinel row using garment-parts DBDR headers."""
    row = {h: "" for h in _DBDR_GARMENT_PARTS_HEADERS}
    row["Line #"] = "Total Quantity"
    row["Quantity"] = str(total).strip()
    return row
 
 
def _semantic_dbdr_row(row: list) -> dict | None:
    """
    Parse one data row from the DBDR cut-style table.
 
    Expected column order (after header):
        0: Line #   1: CE & UKCA_Mark   2: Cut   3: Style
        4: Utah Sterilization Permit No.          5: Quantity
    """
    cells = [_clean_pdf_table_cell(c) for c in row]
    if len(cells) < 5:
        return None
    if not cells[0].isdigit():
        return None
 
    # Quantity is always the last cell and must be a plain integer
    qty = cells[-1]
    if not re.fullmatch(r"\d+", qty):
        return None
 
    return {
        "Line #":                         cells[0],
        "CE & UKCA_Mark":                 cells[1] if len(cells) > 1 else "",
        "Cut":                            cells[2] if len(cells) > 2 else "",
        "Style":                          cells[3] if len(cells) > 3 else "",
        "Utah Sterilization Permit No.":  cells[4] if len(cells) > 4 else "",
        "Quantity":                       qty,
    }


def _semantic_dbdr_garment_parts_row(row: list) -> dict | None:
    """
    Parse one data row from the newer DBDR garment-parts table.

    Expected extracted column order:
        0: Line #   1: Part Number   2: COO   4: Garment Parts/Fiber Content
        6: Care Code               7: Quantity
    """
    cells = [_clean_pdf_table_cell(c) for c in row]
    if len(cells) < 6:
        return None
    if not cells[0].isdigit():
        return None

    qty = cells[-1]
    if not re.fullmatch(r"\d+", qty):
        return None

    def _cell(index: int) -> str:
        return cells[index] if index < len(cells) else ""

    return {
        "Line #": _cell(0),
        "Part Number": _cell(1),
        "COO": _cell(2),
        "Garment Parts/Fiber Content": _cell(4),
        "Care Code": _cell(6),
        "Quantity": qty,
    }
 
 
def _extract_dbdr_order_tables(pdf_path: str) -> dict:
    """
    Parse DBDR-style Avery order forms with pdfplumber.
 
    Scans every page for a table whose header matches _is_dbdr_line_header.
    Returns  { 'page_N': [ [row_dict, ...] ] }  matching the shape used
    by _prefer_semantic_order_tables / _prefer_dbdr_order_tables.
    """
    page_tables: dict = {}
 
    try:
        with pdfplumber.open(pdf_path) as pdf:
            for page_number, page in enumerate(pdf.pages, start=1):
                rows_for_page: list = []
                for tbl in page.extract_tables() or []:
                    active_header = None
                    for raw_row in tbl or []:
                        cells = [_clean_pdf_table_cell(c) for c in raw_row]
                        if not any(cells):
                            continue
 
                        # ── Header row ──────────────────────────────────────
                        if _is_dbdr_line_header(cells):
                            active_header = "cut_style"
                            continue
                        if _is_dbdr_garment_parts_header(cells):
                            active_header = "garment_parts"
                            continue

                        if not active_header:
                            continue
 
                        # ── Total Quantity sentinel ──────────────────────────
                        joined_low = " ".join(cells).lower()
                        if "total" in joined_low:
                            total = next(
                                (c for c in reversed(cells) if re.fullmatch(r"\d+", c)),
                                "",
                            )
                            if total:
                                if active_header == "cut_style":
                                    rows_for_page.append(_dbdr_cut_style_total_row(total))
                                else:
                                    rows_for_page.append(_dbdr_garment_parts_total_row(total))
                            continue
 
                        # ── Data row ────────────────────────────────────────
                        if active_header == "cut_style":
                            parsed = _semantic_dbdr_row(cells)
                        else:
                            parsed = _semantic_dbdr_garment_parts_row(cells)
                        if parsed:
                            rows_for_page.append(parsed)
 
                if rows_for_page:
                    page_tables[f"page_{page_number}"] = [rows_for_page]
 
    except Exception:
        return {}
 
    return page_tables
 
 
def _prefer_dbdr_order_tables(existing_tables: dict, dbdr_tables: dict) -> dict:
    """
    Merge clean DBDR semantic tables into the camelot/pdfplumber table dict,
    replacing any messy camelot extraction on the same pages.
 
    Same pattern as _prefer_semantic_order_tables but tuned for DBDR layout:
    keeps non-line-item tables (e.g. KV metadata) and drops any camelot table
    that contains line items (they are superseded by the cleaner parse).
    """
    if not dbdr_tables:
        return existing_tables
 
    out = {
        page: (list(tables) if isinstance(tables, list) else tables)
        for page, tables in (existing_tables or {}).items()
    }
 
    for page, semantic_tables in dbdr_tables.items():
        current = out.get(page, [])
        if not isinstance(current, list):
            current = []
 
        # Drop any legacy line-item / total-only table on the same page.
        # The semantic DBDR parse already carries the total sentinel row.
        kept = [
            t for t in current
            if not _table_has_line_items(t) and not _is_total_only_table(t)
        ]
        out[page] = semantic_tables + kept
 
    return out
