"""
excel_sheet_router.py
---------------------
Single entry point: process_excel_by_sheet_type(filepath)

Logic:
  1. Classify every visible sheet as TABLE or TEMPLATE.
  2. If ALL sheets are TABLE   -> pass whole file to extract_native_excel
  3. If ALL sheets are TEMPLATE -> pass whole file to file_conversion -> extract_invoice
  4. If MIXED                  -> hide non-relevant sheets in a temp copy per group,
                                  run each pipeline on its own copy, merge results.

No existing functions are modified.

Integration
-----------
Add to imports in process_uploaded_inputs.py:
    from extraction_model.excel_sheet_router import process_excel_by_sheet_type

Replace the entire section-5 Excel block with:
    extracted_json = process_excel_by_sheet_type(excel_path)
"""

import os
import re
import traceback
import tempfile
import shutil
import subprocess

# ---------------------------------------------------------------------------
# Thresholds
# ---------------------------------------------------------------------------
_TABLE_MIN_ROW_WIDTH  = 5    # widest row must have >= 5 non-empty cells
_TABLE_MIN_REAL_ROWS  = 3    # sheet must have at least 3 rows with any content
_TEMPLATE_MERGE_LIMIT = 12   # sheets with more merged ranges than this = template


# ---------------------------------------------------------------------------
# Nike line-block detection
# ---------------------------------------------------------------------------

def _has_nike_line_block_merges(ws) -> bool:
    """
    Return True when the worksheet contains at least one multi-row,
    single-column merged cell whose anchor value matches L<digits>
    (e.g. L37:L49 = 'L1').

    This is the structural signature of the TAI WAH / PAXAR Nike
    line-block order form template.  These sheets have exactly 12
    merged cells — right at _TEMPLATE_MERGE_LIMIT — so without this
    check they are wrongly classified as TABLE and sent to
    extract_native_excel, which cannot handle the layout.

    Routing them to TEMPLATE sends them through the existing
    file_conversion -> extract_invoice path, which already handles
    them correctly via _expand_nike_line_label_merges and
    _maybe_expand_nike_line_block_excel_pages.
    """
    for mr in ws.merged_cells.ranges:
        if mr.min_col != mr.max_col:   # must be single-column
            continue
        if mr.max_row <= mr.min_row:   # must span multiple rows
            continue
        anchor = ws.cell(mr.min_row, mr.min_col).value
        if anchor and re.fullmatch(r'L\d+', str(anchor).strip(), re.IGNORECASE):
            return True
    return False


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

def process_excel_by_sheet_type(excel_path):
    """
    Classify every visible sheet, then:
      - ALL TABLE    -> original file passed as-is to extract_native_excel
      - ALL TEMPLATE -> original file passed as-is to file_conversion -> extract_invoice
      - MIXED        -> two scratch copies (one per group), each pipeline gets its own copy

    Returns a result dict in the same shape as extract_native_excel so
    save_extraction_pages works without any changes.

    excel_type in the returned dict: "native" | "template_pdf" | "mixed"
    """
    from extraction_model.invoice_extraction import extract_invoice

    try:
        table_sheets, template_sheets = _classify_sheets(excel_path)
    except Exception as exc:
        print(f"[excel_sheet_router] classification FAILED: {exc}")
        traceback.print_exc()
        raise

    print(f"[excel_sheet_router] file  : {os.path.basename(excel_path)}")
    print(f"[excel_sheet_router] table sheets   : {table_sheets}")
    print(f"[excel_sheet_router] template sheets: {template_sheets}")

    # ── ALL TABLE ─────────────────────────────────────────────────────────────
    if table_sheets and not template_sheets:
        print("[excel_sheet_router] ALL TABLE -> passing original file to extract_native_excel")
        try:
            from extraction_model.native_excel_extraction import extract_native_excel
            result = extract_native_excel(excel_path)
            return {**result, "excel_type": "native"}
        except Exception as exc:
            print(f"[excel_sheet_router] native extraction FAILED: {exc}")
            traceback.print_exc()
            raise

    # ── ALL TEMPLATE ──────────────────────────────────────────────────────────
    if template_sheets and not table_sheets:
        print("[excel_sheet_router] ALL TEMPLATE -> passing original file to file_conversion")
        try:
            from extraction_model.file_conversion import file_conversion
            pdf_path, _ = file_conversion(excel_path)
            result = extract_invoice(pdf_path)
            return {**result, "excel_type": "template_pdf"}
        except Exception as exc:
            print(f"[excel_sheet_router] template PDF extraction FAILED: {exc}")
            traceback.print_exc()
            raise

    # ── MIXED ─────────────────────────────────────────────────────────────────
    print("[excel_sheet_router] MIXED -> splitting into two sheet-filtered copies")

    native_result   = {}
    template_result = {}

    try:
        native_result = _run_native_sheets(excel_path, table_sheets)
    except Exception as exc:
        print(f"[excel_sheet_router] native extraction (mixed) FAILED: {exc}")
        traceback.print_exc()
        raise

    try:
        pdf_path = _make_sheet_copy_and_convert(excel_path, template_sheets)
        template_result = extract_invoice(pdf_path)
    except Exception as exc:
        print(f"[excel_sheet_router] template PDF extraction (mixed) FAILED: {exc}")
        traceback.print_exc()
        raise

    merged = _merge_results(native_result, template_result)
    merged["excel_type"] = "mixed"
    return merged


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------

def _classify_sheets(filepath):
    """
    Return (table_sheet_names, template_sheet_names).
    """
    ext = os.path.splitext(filepath)[1].lower()
    table_sheets    = []
    template_sheets = []

    if ext == ".xls":
        import xlrd

        try:
            wb = xlrd.open_workbook(filepath, formatting_info=True)
            has_fmt = True
        except Exception as e:
            print(f"[excel_sheet_router] formatting_info=True failed ({e}), retrying without")
            wb = xlrd.open_workbook(filepath, formatting_info=False)
            has_fmt = False

        if hasattr(wb, "_sheet_visibility"):
            visibility = list(wb._sheet_visibility)
        else:
            visibility = [getattr(wb.sheet_by_index(i), "visibility", 0)
                          for i in range(wb.nsheets)]

        for idx in range(wb.nsheets):
            if visibility[idx] != 0:
                continue
            ws = wb.sheet_by_index(idx)
            rows, cols = ws.nrows, ws.ncols
            if rows == 0 or cols == 0:
                template_sheets.append(ws.name)
                continue

            real_last_row = 0
            max_row_width = 0
            for r in range(rows):
                cnt = sum(1 for c in range(cols) if str(ws.cell_value(r, c)).strip())
                if cnt:
                    real_last_row = r + 1
                    max_row_width = max(max_row_width, cnt)

            merge_count = len(ws.merged_cells) if has_fmt else 0
            # xlrd ws objects are not openpyxl — skip Nike check (ws=None)
            _classify_one(ws.name, real_last_row, max_row_width, merge_count,
                          table_sheets, template_sheets, ws=None)

    else:
        from openpyxl import load_workbook
        from openpyxl.cell import MergedCell
        from openpyxl.utils import get_column_letter

        tmp = None
        read_path = filepath
        if ext == ".xlsb":
            read_path, tmp = _lo_to_xlsx(filepath)

        try:
            wb = load_workbook(read_path, read_only=False, data_only=True)
            for ws in wb.worksheets:
                if ws.sheet_state != "visible":
                    continue
                rows = ws.max_row or 0
                cols = ws.max_column or 0
                if rows == 0 or cols == 0:
                    template_sheets.append(ws.title)
                    continue

                real_last_row = 0
                max_row_width = 0
                for r in range(1, rows + 1):
                    if ws.row_dimensions[r].hidden:
                        continue
                    cnt = 0
                    for c in range(1, cols + 1):
                        if ws.column_dimensions[get_column_letter(c)].hidden:
                            continue
                        cell = ws.cell(r, c)
                        if (not isinstance(cell, MergedCell)
                                and cell.value is not None
                                and str(cell.value).strip()):
                            cnt += 1
                    if cnt:
                        real_last_row = r
                        max_row_width = max(max_row_width, cnt)

                merge_count = len(ws.merged_cells.ranges)
                # Pass ws so _classify_one can run the Nike line-block check
                _classify_one(ws.title, real_last_row, max_row_width, merge_count,
                               table_sheets, template_sheets, ws=ws)
            wb.close()
        finally:
            if tmp is not None:
                try:
                    tmp.cleanup()
                except Exception:
                    pass

    return table_sheets, template_sheets


def _classify_one(name, real_last_row, max_row_width, merge_count,
                  table_sheets, template_sheets, ws=None):
    # ── Nike line-block override ──────────────────────────────────────────────
    # These sheets have exactly 12 merged cells (== _TEMPLATE_MERGE_LIMIT) so
    # they would pass the TABLE check.  Detect them by their L\d+ label merges
    # and force TEMPLATE so they go through file_conversion -> extract_invoice.
    if ws is not None and _has_nike_line_block_merges(ws):
        print(
            f"[excel_sheet_router] '{name}': "
            f"Nike line-block merges detected -> TEMPLATE (override)"
        )
        template_sheets.append(name)
        return

    is_table = (
        max_row_width  >= _TABLE_MIN_ROW_WIDTH
        and real_last_row >= _TABLE_MIN_REAL_ROWS
        and merge_count   <= _TEMPLATE_MERGE_LIMIT
    )
    print(
        f"[excel_sheet_router] '{name}': "
        f"real_last_row={real_last_row} max_row_width={max_row_width} merges={merge_count} "
        f"-> {'TABLE' if is_table else 'TEMPLATE'}"
    )
    (table_sheets if is_table else template_sheets).append(name)


# ---------------------------------------------------------------------------
# Mixed-mode pipeline helpers (only used when both types exist)
# ---------------------------------------------------------------------------

def _run_native_sheets(excel_path, sheet_names):
    """
    Run extract_native_excel on the whole file, then drop pages that
    belong to sheets NOT in *sheet_names*.
    """
    from extraction_model.native_excel_extraction import extract_native_excel

    full   = extract_native_excel(excel_path)
    wanted = set(sheet_names)
    pw     = full.get("page_wise") or {}

    kept_keys = [
        k for k, v in pw.items()
        if isinstance(v, dict) and v.get("sheet_name", "") in wanted
    ]
    kept = set(kept_keys)

    def _fd(d):
        return {k: v for k, v in (d or {}).items() if k in kept}

    return {
        **full,
        "page_wise":     {k: pw[k] for k in kept_keys},
        "excel_tables":  _fd(full.get("excel_tables")),
        "tables_json":   _fd(full.get("tables_json")),
        "full_text":     _fd(full.get("full_text")),
        "pdf_kv_pairs":  _fd(full.get("pdf_kv_pairs")),
        "pdf_tables":    _fd(full.get("pdf_tables")),
        "pdf_full_text": _fd(full.get("pdf_full_text")),
    }


def _make_sheet_copy_and_convert(filepath, sheet_names):
    """
    Make a scratch copy of the workbook with only *sheet_names* visible,
    then run file_conversion on it.
    """
    from extraction_model.file_conversion import file_conversion

    ext     = os.path.splitext(filepath)[1].lower()
    tmp_dir = tempfile.mkdtemp()

    try:
        if ext == ".xls":
            result = subprocess.run(
                [_find_soffice(), "--headless", "--nologo", "--nofirststartwizard",
                 "--convert-to", "xlsx", "--outdir", tmp_dir, filepath],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            candidates = [f for f in os.listdir(tmp_dir) if f.lower().endswith(".xlsx")]
            if result.returncode != 0 or not candidates:
                raise RuntimeError(f"XLS->XLSX failed: {result.stderr.strip()}")
            work_path = os.path.join(tmp_dir, candidates[0])
        else:
            work_path = os.path.join(tmp_dir, os.path.basename(filepath))
            shutil.copy2(filepath, work_path)

        from openpyxl import load_workbook
        wanted = set(sheet_names)
        wb = load_workbook(work_path)
        for ws in wb.worksheets:
            if ws.title not in wanted:
                ws.sheet_state = "hidden"
        wb.save(work_path)
        wb.close()

        pdf_path, _ = file_conversion(work_path)
        return pdf_path

    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# Merge (mixed workbooks only)
# ---------------------------------------------------------------------------

def _merge_results(native, template):
    """
    Combine native + template result dicts.
    Template page_N keys are renumbered to follow on from native page keys.
    """
    native_pw  = native.get("page_wise") or {}
    max_native = max(
        (int(k.split("_")[1]) for k in native_pw if k.startswith("page_")),
        default=0,
    )

    def _rekey(d):
        out = {}
        for k, v in (d or {}).items():
            if k.startswith("page_"):
                out[f"page_{int(k.split('_')[1]) + max_native}"] = v
            else:
                out[k] = v
        return out

    def _md(key):
        return {**(native.get(key) or {}), **_rekey(template.get(key) or {})}

    return {
        "source_file":      native.get("source_file") or template.get("source_file"),
        "page_wise":        _md("page_wise"),
        "excel_tables":     _md("excel_tables"),
        "tables_json":      _md("tables_json"),
        "full_text":        _md("full_text"),
        "pdf_kv_pairs":     _md("pdf_kv_pairs"),
        "pdf_tables":       _md("pdf_tables"),
        "pdf_full_text":    _md("pdf_full_text"),
        "grouped_sections": (
            (native.get("grouped_sections") or [])
            + (template.get("grouped_sections") or [])
        ),
    }


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _find_soffice():
    path = shutil.which("soffice") or shutil.which("libreoffice")
    if not path and os.name == "nt":
        path = r"C:\Program Files\LibreOffice\program\soffice.exe"
    if not path:
        raise RuntimeError("LibreOffice (soffice) not found on PATH.")
    return path


def _lo_to_xlsx(filepath):
    """Convert *filepath* to a temporary .xlsx via LibreOffice (xlsb only)."""
    tmp    = tempfile.TemporaryDirectory()
    result = subprocess.run(
        [_find_soffice(), "--headless", "--nologo", "--nofirststartwizard",
         "--convert-to", "xlsx", "--outdir", tmp.name, filepath],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    candidates = [
        os.path.join(tmp.name, f)
        for f in os.listdir(tmp.name)
        if f.lower().endswith(".xlsx")
    ]
    if result.returncode != 0 or not candidates:
        tmp.cleanup()
        raise RuntimeError(f"LibreOffice conversion failed: {result.stderr.strip()}")
    return candidates[0], tmp