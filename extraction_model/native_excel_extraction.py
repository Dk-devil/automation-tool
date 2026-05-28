import os
import re
import shutil
import subprocess
import tempfile
from datetime import date, datetime, time
from decimal import Decimal

import pandas as pd
from openpyxl import load_workbook
from openpyxl.cell import MergedCell
from openpyxl.utils import get_column_letter

from extraction_model.invoice_extraction import key_map_lower, priority, process_table, table_to_json


EXCEL_NATIVE_EXTS = (".xlsx", ".xlsm", ".xls", ".xlsb")
_COLON_KV_RE = re.compile(r"^\s*([^:]{2,80})\s*:\s*(.+?)\s*$")


def _to_json_value(value):
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S").strip()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, time):
        return value.strftime("%H:%M:%S")
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _convert_to_xlsx_with_libreoffice(filepath: str) -> tuple[str, tempfile.TemporaryDirectory]:
    soffice_path = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice_path and os.name == "nt":
        soffice_path = r"C:\Program Files\LibreOffice\program\soffice.exe"
    if not soffice_path:
        raise RuntimeError("LibreOffice not found for native Excel read conversion.")

    tmp = tempfile.TemporaryDirectory()
    result = subprocess.run(
        [
            soffice_path,
            "--headless",
            "--nologo",
            "--nofirststartwizard",
            "--convert-to",
            "xlsx",
            "--outdir",
            tmp.name,
            filepath,
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    candidates = [
        os.path.join(tmp.name, name)
        for name in os.listdir(tmp.name)
        if name.lower().endswith(".xlsx")
    ]
    if result.returncode != 0 or not candidates:
        tmp.cleanup()
        raise RuntimeError(f"Excel to XLSX conversion failed: {result.stderr}")
    return candidates[0], tmp


def _load_workbook_for_read(filepath: str):
    ext = os.path.splitext(filepath)[1].lower()
    tmp = None
    read_path = filepath
    if ext in (".xls", ".xlsb"):
        read_path, tmp = _convert_to_xlsx_with_libreoffice(filepath)
    wb = load_workbook(read_path, data_only=True)
    return wb, tmp


def _visible_columns(ws):
    cols = []
    for col_idx in range(1, ws.max_column + 1):
        letter = get_column_letter(col_idx)
        if ws.column_dimensions[letter].hidden:
            continue
        cols.append(col_idx)
    return cols


def _sheet_matrix(ws):
    visible_cols = _visible_columns(ws)
    rows = []
    for row_idx in range(1, ws.max_row + 1):
        if ws.row_dimensions[row_idx].hidden:
            continue
        row = []
        for col_idx in visible_cols:
            cell = ws.cell(row_idx, col_idx)
            row.append("" if isinstance(cell, MergedCell) else _to_json_value(cell.value))
        rows.append(row)

    while rows and not any(str(v).strip() for v in rows[0]):
        rows.pop(0)
    while rows and not any(str(v).strip() for v in rows[-1]):
        rows.pop()

    return rows


def _trim_block(block):
    if not block:
        return []
    max_len = max(len(row) for row in block)
    padded = [row + [""] * (max_len - len(row)) for row in block]

    non_empty_cols = [
        idx
        for idx in range(max_len)
        if any(str(row[idx]).strip() for row in padded)
    ]
    if not non_empty_cols:
        return []

    left, right = min(non_empty_cols), max(non_empty_cols)
    return [row[left : right + 1] for row in padded]


def _row_blocks(rows):
    blocks = []
    current = []
    blank_run = 0

    for row in rows:
        if any(str(v).strip() for v in row):
            if blank_run >= 3 and current:
                blocks.append(_trim_block(current))
                current = []
            blank_run = 0
            current.append(row)
        else:
            blank_run += 1
            if current:
                current.append(row)

    if current:
        blocks.append(_trim_block(current))

    cleaned = []
    for block in blocks:
        block = [
            row for row in block
            if any(str(v).strip() for v in row)
        ]
        if len(block) >= 2 and max((len(row) for row in block), default=0) >= 2:
            cleaned.append(block)
    return cleaned


def _looks_like_table_block(block):
    if len(block) < 2:
        return False
    width = max(len(row) for row in block)
    if width < 2:
        return False
    meaningful_rows = 0
    for row in block:
        non_empty = sum(1 for value in row if str(value).strip())
        if non_empty >= 2:
            meaningful_rows += 1
    return meaningful_rows >= 2


def _dedupe_headers(headers):
    counts = {}
    result = []
    for idx, header in enumerate(headers):
        name = re.sub(r"\s+", " ", str(header).strip())
        if not name:
            name = f"COL_{idx}"
        count = counts.get(name, 0)
        counts[name] = count + 1
        result.append(name if count == 0 else f"{name}_{count + 1}")
    return result


def _looks_like_native_header(row, next_row=None):
    values = [str(v).strip() for v in row]
    non_empty = [v for v in values if v]
    if len(non_empty) < 2:
        return False

    textish = sum(1 for v in non_empty if re.search(r"[A-Za-z]", v))
    if textish / max(len(non_empty), 1) < 0.6:
        return False

    if next_row:
        next_values = [str(v).strip() for v in next_row if str(v).strip()]
        numeric_or_date = sum(
            1
            for v in next_values
            if re.search(r"\d", v) or re.search(r"\d{4}-\d{2}-\d{2}", v)
        )
        if numeric_or_date >= max(1, len(next_values) // 4):
            return True

    known_header_words = {
        "po", "order", "id", "qty", "quantity", "price", "date", "style",
        "color", "ship", "bill", "vendor", "season", "delivery",
        "address", "name", "code", "material", "size",
    }
    joined = " ".join(non_empty).lower()
    hits = sum(1 for word in known_header_words if word in joined)
    return hits >= 2


def _native_table_to_json(block):
    if not block:
        return []

    width = max(len(row) for row in block)
    padded = [row + [""] * (width - len(row)) for row in block]

    if _looks_like_native_header(padded[0], padded[1] if len(padded) > 1 else None):
        headers = _dedupe_headers(padded[0])
        data_rows = padded[1:]
    else:
        headers = [f"COL_{idx}" for idx in range(width)]
        data_rows = padded

    out = []
    for row in data_rows:
        if not any(str(value).strip() for value in row):
            continue
        row_dict = {
            headers[idx]: str(value).strip()
            for idx, value in enumerate(row)
        }
        out.append(row_dict)
    return out


def _extract_kv_from_rows(rows):
    found = []
    for row in rows:
        values = [str(v).strip() for v in row]
        compact = [v for v in values if v]

        for value in compact:
            match = _COLON_KV_RE.match(value)
            if match:
                key, val = match.groups()
                found.append({"key": _canonical_key(key), "value": val.strip()})

        for idx, value in enumerate(values[:-1]):
            if not value:
                continue
            canonical = _canonical_key(value)
            if canonical.lower() in key_map_lower or value.lower() in key_map_lower:
                next_val = values[idx + 1].strip()
                if next_val:
                    found.append({"key": canonical, "value": next_val})

    deduped = []
    seen = set()
    for item in found:
        sig = (item["key"].strip().lower(), item["value"].strip())
        if sig in seen:
            continue
        seen.add(sig)
        deduped.append(item)
    return deduped


def _canonical_key(key):
    cleaned = re.sub(r"\s+", " ", str(key).strip().strip(":"))
    return key_map_lower.get(cleaned.lower(), cleaned)


def is_native_excel(filepath: str) -> bool:
    """
    Conservative classifier.

    True means the workbook looks like cell-native spreadsheet data and can be
    read directly. False keeps the existing print-template Excel to PDF flow.

    For .xlsx/.xlsm this reads the workbook directly with openpyxl. LibreOffice
    is only used to make old .xls/.xlsb files readable as temporary .xlsx files.
    """
    ext = os.path.splitext(filepath)[1].lower()
    if ext not in EXCEL_NATIVE_EXTS:
        return False

    wb = None
    tmp = None
    try:
        wb, tmp = _load_workbook_for_read(filepath)
        visible_sheets = [ws for ws in wb.worksheets if ws.sheet_state == "visible"]
        if not visible_sheets:
            return False

        native_votes = 0
        template_votes = 0

        for ws in visible_sheets:
            rows = _sheet_matrix(ws)
            non_empty = sum(1 for row in rows for value in row if str(value).strip())
            if non_empty < 12:
                continue

            has_print_area = bool(ws.print_area)
            merged_count = len(ws.merged_cells.ranges)
            blocks = [block for block in _row_blocks(rows) if _looks_like_table_block(block)]
            dense_block = False
            for block in blocks:
                width = max(len(row) for row in block)
                filled = sum(1 for row in block for value in row if str(value).strip())
                density = filled / max(len(block) * width, 1)
                if len(block) >= 3 and width >= 3 and density >= 0.35:
                    dense_block = True
                    break

            if dense_block and not has_print_area and merged_count <= 5:
                native_votes += 1
            elif dense_block and merged_count <= 2:
                native_votes += 1
            elif has_print_area or merged_count > 12:
                template_votes += 1

        return native_votes > 0 and template_votes == 0
    except Exception:
        return False
    finally:
        if wb is not None:
            wb.close()
        if tmp is not None:
            tmp.cleanup()
def _clean_native_excel_table(table_json: list) -> list:
    if not table_json:
        return table_json

    sample = table_json[0]
    # Bug 1 fix: junk key detection covers ALL generated column names
    junk_keys = {
        k for k in sample
        if str(k).startswith("Unnamed")
        or str(k).startswith("COL_")      # catches COL_12, COL_13 etc.
        or isinstance(k, int)
        or str(k).strip() in {"1", ""}
    }

    cleaned = []
    for row in table_json:
        new_row = {}
        for k, v in row.items():
            if k in junk_keys:
                continue
            if isinstance(v, str):
                # Bug 3 fix: clean artifacts but keep Special as structured string
                v = v.replace("_x000D_", "").strip()
                # Normalize multiline: strip each line, drop blanks, rejoin
                v = "\n".join(line.strip() for line in v.splitlines() if line.strip())
            new_row[k] = v
        if new_row:
            cleaned.append(new_row)

    return cleaned

def extract_native_excel(excel_path: str):
    wb = None
    tmp = None
    try:
        wb, tmp = _load_workbook_for_read(excel_path)

        excel_tables_pagewise = {}
        tables_json = {}
        full_text = {}
        page_wise_results = {}
        flat_kv_pairs = {}
        prev_headers = None

        visible_sheets = [ws for ws in wb.worksheets if ws.sheet_state == "visible"]
        for page_idx, ws in enumerate(visible_sheets, start=1):
            page_key = f"page_{page_idx}"
            rows = _sheet_matrix(ws)
            if not rows:
                continue

            lines = []
            for row in rows:
                compact = [str(v).strip() for v in row if str(v).strip()]
                if compact:
                    lines.append(" | ".join(compact))
            full_text[page_key] = {
                "sheet_name": ws.title,
                **{f"line_{idx + 1}": line for idx, line in enumerate(lines)},
            }

            page_tables = []
            for block in _row_blocks(rows):
                if not _looks_like_table_block(block):
                    continue

                table_json = _native_table_to_json(block)
                if table_json:
                    table_json = _clean_native_excel_table(table_json)
                    prev_headers = list(table_json[0].keys()) if table_json else prev_headers
                    
                if not table_json:
                    df = pd.DataFrame(block)
                    table_json, prev_headers = process_table(df, prev_headers)

                if not table_json:
                    df = pd.DataFrame(block)
                    table_json = table_to_json(df)

                if table_json:
                    page_tables.append(table_json)

                    # PRINT CLEAN TABLE
                    print("\n" + "=" * 80)
                    print(f"CLEAN TABLE - SHEET: {ws.title}")
                    print("=" * 80)
                    for row in table_json:
                        print(row)
                    print("=" * 80 + "\n")

            if page_tables:
                excel_tables_pagewise[page_key] = page_tables
                tables_json[page_key] = page_tables

            page_kv = _extract_kv_from_rows(rows)
            if page_kv:
                flat_kv_pairs[page_key] = page_kv

            header_info = []
            other_info = {}
            for item in page_kv:
                key = item.get("key", "")
                value = item.get("value", "")
                if not key or not value:
                    continue
                if key in priority:
                    header_info.append({key: value})
                elif key not in other_info:
                    other_info[key] = value
                elif isinstance(other_info[key], list):
                    other_info[key].append(value)
                else:
                    other_info[key] = [other_info[key], value]

            page_wise_results[page_key] = {
                "header_information": header_info,
                "other_information": other_info,
                "tables": page_tables,
                "sheet_name": ws.title,
            }

        return {
            "excel_type": "native",
            "source_file": os.path.basename(excel_path),
            "excel_tables": excel_tables_pagewise,
            "tables_json": tables_json,
            "full_text": full_text,
            "grouped_sections": [],
            "page_wise": page_wise_results,
            "pdf_kv_pairs": flat_kv_pairs,
            "pdf_tables": tables_json,
            "pdf_full_text": full_text,
        }
    finally:
        if wb is not None:
            wb.close()
        if tmp is not None:
            tmp.cleanup()