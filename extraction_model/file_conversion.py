import os
import re
import shutil
import tempfile
import subprocess
import math

from django.conf import settings
from extraction_model.normalize import normalize_print_settings
import re
from openpyxl.utils import get_column_letter, column_index_from_string

SAVE_DIR = os.path.join(getattr(settings, "MEDIA_ROOT", ""), "processing")
os.makedirs(SAVE_DIR, exist_ok=True)

_LINE_BLOCK_LABEL_RE = re.compile(r"^L\d+$", re.IGNORECASE)


def _looks_like_nike_line_block_sheet(ws) -> bool:
    """
    Heuristic: returns True if the worksheet looks like a Nike line-block layout.
    Checks for repeated LABEL column headers, IM# codes, and L<n> label values.
    """
    label_rows = 0
    code_rows = 0
    label_hits = 0

    for row_idx in range(1, min(ws.max_row, 250) + 1):
        row_has_label = False
        row_has_code = False

        for col_idx in range(1, min(ws.max_column, 16) + 1):
            value = ws.cell(row_idx, col_idx).value
            text = str(value).strip() if value is not None else ""
            if not text:
                continue

            upper = text.upper()
            if upper in ("LABEL", "HEAT TRANSFER"):
                row_has_label = True
            if "IM#" in upper:
                row_has_code = True
            if _LINE_BLOCK_LABEL_RE.fullmatch(upper):
                label_hits += 1

        if row_has_label:
            label_rows += 1
        if row_has_code:
            code_rows += 1

    return label_rows >= 5 and code_rows >= 5 and label_hits >= 2


def _expand_nike_line_label_merges(wb) -> int:
    """
    Expand vertical merged cells like L37:L49 = 'L1' onto the actual item rows.

    This is intentionally narrow so it only affects the Nike line-block layout
    and leaves other templates alone.
    """
    changed = 0

    for ws in wb.worksheets:
        if not _looks_like_nike_line_block_sheet(ws):
            continue

        candidate_ranges = []
        for merged_range in list(ws.merged_cells.ranges):
            if merged_range.min_col != merged_range.max_col:
                continue
            if merged_range.max_row <= merged_range.min_row:
                continue
            if merged_range.min_col < 10:
                continue

            anchor_value = ws.cell(merged_range.min_row, merged_range.min_col).value
            label = str(anchor_value).strip() if anchor_value is not None else ""
            if not _LINE_BLOCK_LABEL_RE.fullmatch(label):
                continue

            candidate_ranges.append((
                str(merged_range),
                merged_range.min_row,
                merged_range.max_row,
                merged_range.min_col,
                label,
            ))

        for range_ref, min_row, max_row, col_idx, label in candidate_ranges:
            target_rows = []
            for row_idx in range(min_row, max_row + 1):
                row_no = str(ws.cell(row_idx, 1).value or "").strip()
                category = str(ws.cell(row_idx, 2).value or "").strip().upper()
                if row_no.isdigit() or category == "LABEL":
                    target_rows.append(row_idx)

            if len(target_rows) < 2:
                continue

            ws.unmerge_cells(range_ref)
            for row_idx in range(min_row, max_row + 1):
                ws.cell(row_idx, col_idx).value = None
            for row_idx in target_rows:
                ws.cell(row_idx, col_idx).value = label

            changed += 1

    return changed


def _workbook_has_line_block_sheet(wb) -> bool:
    """Return True if any sheet in the workbook looks like a Nike line-block sheet."""
    return any(_looks_like_nike_line_block_sheet(ws) for ws in wb.worksheets)

def _shift_formula_col_refs(formula: str, deleted_col: int) -> str:
    """Shift column references in a formula left by 1 for any col > deleted_col."""
    def replace_col(match):
        prefix = match.group(1)       # optional $ before col letter
        col_letters = match.group(2)  # column letters e.g. R, S, AA
        row_part = match.group(3)     # row number with optional $
        col_idx = column_index_from_string(col_letters)
        if col_idx > deleted_col:
            col_letters = get_column_letter(col_idx - 1)
        return prefix + col_letters + row_part

    return re.sub(r'(\$?)([A-Z]{1,3})(\$?\d+)', replace_col, formula)


def _update_formulas_after_col_delete(ws, deleted_col: int):
    """Update all formula references in a worksheet after a column was deleted."""
    for row in ws.iter_rows():
        for cell in row:
            if (
                cell.value
                and isinstance(cell.value, str)
                and cell.value.startswith("=")
            ):
                cell.value = _shift_formula_col_refs(cell.value, deleted_col)


def file_conversion(filepath: str):
    input_ext = os.path.splitext(filepath)[1].lower()

    if input_ext not in [".xls", ".xlsx", ".xlsb"]:
        raise ValueError(f"Unsupported file type: {input_ext}")

    os.makedirs(SAVE_DIR, exist_ok=True)

    soffice_path = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice_path and os.name == "nt":
        soffice_path = r"C:\Program Files\LibreOffice\program\soffice.exe"
    if not soffice_path:
        raise RuntimeError("LibreOffice not found.")

    sanitized_xlsx = filepath

    # ── XLS branch ──────────────────────────────────────────────
    if input_ext == ".xls":
        from openpyxl import load_workbook
        from openpyxl.utils import get_column_letter
        from openpyxl.cell import MergedCell
        from openpyxl.styles import Alignment, Border, Side
        from openpyxl.worksheet.page import PageMargins
        from openpyxl.worksheet.properties import PageSetupProperties

        tmp_dir = tempfile.mkdtemp()

        # Step 1: XLS → XLSX via LibreOffice
        result = subprocess.run(
            [soffice_path, "--headless", "--nologo", "--nofirststartwizard",
             "--convert-to", "xlsx", "--outdir", tmp_dir, filepath],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
        )
        candidates = [f for f in os.listdir(tmp_dir) if f.endswith(".xlsx")]
        if result.returncode != 0 or not candidates:
            raise RuntimeError(f"XLS→XLSX conversion failed: {result.stderr}")
        xlsx_path = os.path.join(tmp_dir, candidates[0])

        # Step 2: Fix split columns caused by merged header cells
        wb = load_workbook(xlsx_path)
        for ws in wb.worksheets:
            # Collect all single-row 2-column horizontal merges
            merges_to_remove = [
                m for m in list(ws.merged_cells.ranges)
                if m.min_row == m.max_row and m.max_col == m.min_col + 1
            ]
            cols_to_consolidate = set()
            for m in merges_to_remove:
                ws.unmerge_cells(str(m))
                cols_to_consolidate.add((m.min_col, m.max_col))

            # Move right-col values into left col where left is empty
            # for (left_col, right_col) in cols_to_consolidate:
            #     has_right_data = any(
            #         ws.cell(row=r, column=right_col).value not in (None, "")
            #         for r in range(1, ws.max_row + 1)
            #         if not isinstance(ws.cell(row=r, column=right_col), MergedCell)
            #     )
            #     if not has_right_data:
            #         continue
            #     for r in range(1, ws.max_row + 1):
            #         cell_l = ws.cell(row=r, column=left_col)
            #         cell_r = ws.cell(row=r, column=right_col)
            #         if isinstance(cell_l, MergedCell) or isinstance(cell_r, MergedCell):
            #             continue
            #         if cell_l.value in (None, "") and cell_r.value not in (None, ""):
            #             cell_l.value = cell_r.value
            #             cell_r.value = None

            # Build set of non-anchor positions in wide (3+ col) merged ranges
            wide_merge_non_anchors = set()
            for m in ws.merged_cells.ranges:
                if m.max_col - m.min_col >= 2:
                    for c in range(m.min_col + 1, m.max_col + 1):
                        wide_merge_non_anchors.add(c)

            def safe_to_delete_col(col_to_delete):
                for r in range(1, ws.max_row + 1):
                    for c in range(col_to_delete + 1, ws.max_column + 1):
                        cell = ws.cell(row=r, column=c)
                        if isinstance(cell, MergedCell):
                            continue
                        if cell.value not in (None, ""):
                            if (c - 1) in wide_merge_non_anchors:
                                return False
                return True

            # Delete now-empty right columns (reverse order to keep indices valid)
            cols_to_delete = sorted(
                {right_col for (_, right_col) in cols_to_consolidate
                 if not any(
                     ws.cell(row=r, column=right_col).value not in (None, "")
                     for r in range(1, ws.max_row + 1)
                     if not isinstance(ws.cell(row=r, column=right_col), MergedCell)
                 )
                 and safe_to_delete_col(right_col)
                 },
                reverse=True
            )
            for col_idx in cols_to_delete:
               ws.delete_cols(col_idx, 1)
               _update_formulas_after_col_delete(ws, col_idx)

        # Step 2b: Expand Nike line-block label merges
        _expand_nike_line_label_merges(wb)

        is_line_block = _workbook_has_line_block_sheet(wb)

        if is_line_block:
            # Doc-2 / Nike line-block path: keep the heavier fixed-page reformat.
            wb.save(xlsx_path)
            wb.close()

            wb = load_workbook(xlsx_path)
            for ws in wb.worksheets:
                # Find first 3-col gap after col 10 to cut off lookup tables
                SAFE_MAX_COL = ws.max_column
                for c in range(8, ws.max_column - 1):
                    gap = all(
                        all(
                            isinstance(ws.cell(r, cc), MergedCell) or ws.cell(r, cc).value in (None, "")
                            for r in range(1, min(ws.max_row + 1, 60))
                        )
                        for cc in range(c, min(c + 2, ws.max_column + 1))
                    )
                    if gap:
                        SAFE_MAX_COL = c - 1
                        break

                # Find true last row and col within safe boundary
                real_last_col = real_last_row = 1
                for r in range(1, ws.max_row + 1):
                    for c in range(1, SAFE_MAX_COL + 1):
                        cell = ws.cell(row=r, column=c)
                        if not isinstance(cell, MergedCell) and cell.value not in (None, ""):
                            real_last_row = max(real_last_row, r)
                            real_last_col = max(real_last_col, c)

                end_col = get_column_letter(real_last_col)
                ws.print_area = f"A1:{end_col}{real_last_row}"

                # Page setup: landscape A3, fit to one page
                ws.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
                ws.page_setup.fitToWidth  = 1
                ws.page_setup.fitToHeight = 1
                ws.page_setup.scale       = None
                ws.page_setup.orientation = ws.ORIENTATION_LANDSCAPE
                ws.page_setup.paperSize   = ws.PAPERSIZE_A3
                ws.page_margins = PageMargins(
                    left=0.4, right=0.4, top=0.4, bottom=0.4, header=0.2, footer=0.2)

                # Auto column widths based on content
                for col_idx in range(1, real_last_col + 1):
                    col_letter = get_column_letter(col_idx)
                    max_len = 0
                    has_numeric = False
                    for r in range(1, real_last_row + 1):
                        cell = ws.cell(row=r, column=col_idx)
                        if isinstance(cell, MergedCell) or cell.value is None:
                            continue
                        val = str(cell.value)
                        if isinstance(cell.value, (int, float)):
                            has_numeric = True
                        for part in val.split("\n"):
                            max_len = max(max_len, len(part))
                    width = max(max_len * 1.2, 14) if has_numeric else max(max_len * 1.05, 10)
                    ws.column_dimensions[col_letter].width = min(width, 45)

                # Center alignment + wrap for all data cells
                center_align = Alignment(horizontal="center", vertical="center", wrap_text=True)
                for r in range(1, real_last_row + 1):
                    for c in range(1, real_last_col + 1):
                        cell = ws.cell(row=r, column=c)
                        if not isinstance(cell, MergedCell):
                            cell.alignment = center_align

                # Thin borders on data rows (row 20+)
                thin = Side(style="thin")
                for r in range(20, real_last_row + 1):
                    for c in range(1, real_last_col + 1):
                        cell = ws.cell(row=r, column=c)
                        if not isinstance(cell, MergedCell):
                            cell.border = Border(left=thin, right=thin, top=thin, bottom=thin)

                # Auto row heights based on wrapped text line count
                for r in range(1, real_last_row + 1):
                    max_h = 18
                    for c in range(1, real_last_col + 1):
                        cell = ws.cell(row=r, column=c)
                        if isinstance(cell, MergedCell) or not cell.value:
                            continue
                        col_w = ws.column_dimensions[get_column_letter(c)].width or 12
                        chars_l = max(int(col_w * 1.15), 8)
                        lines = sum(max(1, math.ceil(len(p) / chars_l))
                                    for p in str(cell.value).split("\n"))
                        max_h = max(max_h, lines * 16)
                    ws.row_dimensions[r].height = max_h

            fixed_xlsx = os.path.join(tmp_dir, "fixed.xlsx")
            wb.save(fixed_xlsx)
            wb.close()
            sanitized_xlsx = fixed_xlsx

        else:
            # Doc-1 / regular XLS path: preserve existing formatting and let
            # normalize_print_settings handle print area, sizing, and PDF layout.
            for ws in wb.worksheets:
                max_row = ws.max_row
                max_col = ws.max_column

                real_last_row = real_last_col = 1
                for row in ws.iter_rows(min_row=1, max_row=max_row, min_col=1, max_col=max_col):
                    row_idx = row[0].row
                    if ws.row_dimensions[row_idx].hidden:
                        continue
                    for cell in row:
                        col_idx = cell.column
                        col_letter = get_column_letter(col_idx)
                        if ws.column_dimensions[col_letter].hidden:
                            continue
                        if cell.value and str(cell.value).strip():
                            real_last_row = max(real_last_row, row_idx)
                            real_last_col = max(real_last_col, col_idx)

                for row in ws.iter_rows(min_row=1, max_row=real_last_row, min_col=1, max_col=real_last_col):
                    for cell in row:
                        if cell.value and isinstance(cell.value, (int, float)):
                            val = str(int(cell.value)) if isinstance(cell.value, float) else str(cell.value)
                            if val.isdigit() and len(val) >= 6:
                                cell.value = val
                                cell.number_format = "@"

            wb.save(xlsx_path)
            wb.close()
            sanitized_xlsx = normalize_print_settings(xlsx_path)

    # ── XLSX / XLSB branch ──────────────────────────────────────
    elif input_ext == ".xlsx":
        from openpyxl import load_workbook
        from openpyxl.utils import get_column_letter

        wb = load_workbook(filepath, data_only=True)

        # Preserve long numeric IDs as text
        for ws in wb.worksheets:
            for row in ws.iter_rows():
                for cell in row:
                    if cell.value and isinstance(cell.value, (int, float)):
                        val = str(int(cell.value)) if isinstance(cell.value, float) else str(cell.value)
                        if val.isdigit() and 6 <= len(val):
                            cell.value = val
                            cell.number_format = "@"

        # Expand Nike line-block label merges
        _expand_nike_line_label_merges(wb)

        # Remove hidden sheets
        for ws in list(wb.worksheets):
            if ws.sheet_state != "visible":
                wb.remove(ws)

        # Set print area to visible data bounds
        for ws in wb.worksheets:
            max_row = ws.max_row
            max_col = ws.max_column
            real_last_row = real_last_col = 1
            for row in ws.iter_rows(min_row=1, max_row=max_row, min_col=1, max_col=max_col):
                row_idx = row[0].row
                if ws.row_dimensions[row_idx].hidden:
                    continue
                for cell in row:
                    col_idx = cell.column
                    col_letter = get_column_letter(col_idx)
                    if ws.column_dimensions[col_letter].hidden:
                        continue
                    if cell.value and str(cell.value).strip():
                        real_last_row = max(real_last_row, row_idx)
                        real_last_col = max(real_last_col, col_idx)
            from openpyxl.utils import column_index_from_string, get_column_letter

            if ws.print_area:
                # Validate: expand if real data extends beyond the existing print area
                existing_end_col = column_index_from_string(
                    re.search(r'\$?([A-Z]+)\$?\d+$', ws.print_area).group(1)
                )
                if real_last_col > existing_end_col:
                    end_col_letter = get_column_letter(real_last_col)
                    ws.print_area = f"A1:{end_col_letter}{real_last_row}" 

        tmp_dir = tempfile.mkdtemp()
        temp_path = os.path.join(tmp_dir, os.path.basename(filepath))
        wb.save(temp_path)
        wb.close()

        sanitized_xlsx = normalize_print_settings(temp_path)

    # ── Final: XLSX/fixed → PDF via LibreOffice ──────────────────
    pdf_path = os.path.join(SAVE_DIR, os.path.splitext(os.path.basename(filepath))[0] + ".pdf")
    result = subprocess.run(
        [soffice_path, "--headless", "--nologo", "--nofirststartwizard",
         "--convert-to", "pdf:calc_pdf_Export", "--outdir", SAVE_DIR, sanitized_xlsx],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr)

    if not os.path.exists(pdf_path):
        pdfs = sorted(
            [os.path.join(SAVE_DIR, f) for f in os.listdir(SAVE_DIR) if f.lower().endswith(".pdf")],
            key=os.path.getmtime, reverse=True
        )
        if not pdfs:
            raise RuntimeError("PDF conversion failed.")
        pdf_path = pdfs[0]

    return pdf_path, filepath