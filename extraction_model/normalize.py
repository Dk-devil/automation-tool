#normalize
import copy
import os
import re
import math
import tempfile

from openpyxl import load_workbook
from openpyxl.cell import MergedCell
from openpyxl.styles import Alignment, Border, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.page import PageMargins
from openpyxl.worksheet.properties import PageSetupProperties
from openpyxl.utils import range_boundaries


def find_spacer_cols(ws, last_row, last_col):
    """
    Identify columns that are pure visual spacers — no standalone (non-merged)
    data anywhere in the sheet.  We scan the FULL row range (1..last_row) so
    that columns like B, which carry header/letterhead values above the table,
    are never mistakenly classified as spacers.

    A column is a spacer if every non-MergedCell in it is blank.
    Additionally we skip col 1 (Part#) and any column whose original width
    suggests it was intentionally wide (≥ 8 chars) — those are content cols.
    """
    spacers = []
    for col in range(1, last_col + 1):
        has_own_data = any(
            not isinstance(ws.cell(r, col), MergedCell)
            and ws.cell(r, col).value is not None
            and str(ws.cell(r, col).value).strip() != ""
            for r in range(1, last_row + 1)
        )
        if not has_own_data:
            spacers.append(col)
    print(f"[DEBUG find_spacer_cols] last_row={last_row} last_col={last_col} → spacers={spacers}")
    return spacers


def collapse_spacer_cols(ws, spacer_cols):
    """
    Collapse pure-spacer columns to a minimal width (0.5) instead of deleting
    them or clearing their values.
    """
    for col in spacer_cols:
        col_letter = get_column_letter(col)
        ws.column_dimensions[col_letter].width = 0.5
    print(f"[COLLAPSE SPACER COLS] Set width=0.5 for spacer cols: {spacer_cols}")


def delete_cols_and_fix_merges(ws, cols_to_delete):
    """Delete columns and correctly remap all merge ranges."""
    if not cols_to_delete:
        return
    deleted = sorted(set(cols_to_delete))

    def remap(col_idx):
        if col_idx in deleted:
            return None
        return col_idx - sum(1 for d in deleted if d < col_idx)

    # Move values out of deleted merge anchors
    for m in ws.merged_cells.ranges:
        if m.min_col not in deleted:
            continue
        anchor_cell = ws.cell(m.min_row, m.min_col)
        if isinstance(anchor_cell, MergedCell):
            continue
        anchor_val = anchor_cell.value
        if anchor_val is None:
            continue
        for col in range(m.min_col + 1, m.max_col + 1):
            if col not in deleted:
                target = ws.cell(m.min_row, col)
                if not isinstance(target, MergedCell):
                    target.value = anchor_val
                    anchor_cell.value = None
                break

    # Snapshot merges, remove all, delete cols, re-add remapped merges
    old_merges = [(m.min_row, m.max_row, m.min_col, m.max_col)
                  for m in ws.merged_cells.ranges]
    for m in list(ws.merged_cells.ranges):
        ws.merged_cells.remove(m)

    for col in sorted(deleted, reverse=True):
        ws.delete_cols(col)

    for min_row, max_row, min_col, max_col in old_merges:
        new_min = remap(min_col)
        if new_min is None:
            surv = [remap(c) for c in range(min_col, max_col + 1) if remap(c)]
            if not surv:
                continue
            new_min = surv[0]
        new_max = remap(max_col)
        if new_max is None:
            surv = [remap(c) for c in range(min_col, max_col + 1) if remap(c)]
            if not surv:
                continue
            new_max = surv[-1]
        if new_min > new_max:
            continue
        if new_min == new_max and min_row == max_row:
            continue
        ws.merge_cells(
            f"{get_column_letter(new_min)}{min_row}:"
            f"{get_column_letter(new_max)}{max_row}"
        )


def _iter_print_area_ranges(print_area):
    """Yield coordinate ranges from openpyxl print_area values."""
    if not print_area:
        return

    areas = [print_area] if isinstance(print_area, str) else list(print_area)
    for area in areas:
        for part in str(area).split(","):
            coord = part.strip()
            if not coord:
                continue
            if "!" in coord:
                coord = coord.split("!", 1)[1]
            yield coord


def get_sheet_used_range(ws):
    if ws.print_area:
        try:
            max_row = max_col = 1
            found = False
            for pa in _iter_print_area_ranges(ws.print_area):
                _, _, area_max_col, area_max_row = range_boundaries(pa)
                max_row = max(max_row, area_max_row)
                max_col = max(max_col, area_max_col)
                found = True
            if found:
                # ── Sanity-check: scan actual content to see if real data
                # extends beyond what the print_area claims.  This catches
                # XLS files whose print_area was hardcoded to a template
                # range (e.g. $A$1:$J$21) even though the sheet has more
                # populated rows.
                real_last_row = real_last_col = 1
                dim = ws.calculate_dimension()
                if dim:
                    min_c, min_r, scan_max_col, scan_max_row = range_boundaries(dim)
                else:
                    min_r = min_c = 1
                    scan_max_row = ws.max_row
                    scan_max_col = ws.max_column

                for row in ws.iter_rows(min_row=min_r, max_row=scan_max_row,
                                        min_col=min_c, max_col=scan_max_col):
                    for cell in row:
                        if isinstance(cell, MergedCell):
                            continue
                        if (cell.value is not None
                                and str(cell.value).strip() != ""):
                            real_last_row = max(real_last_row, cell.row)
                            real_last_col = max(real_last_col, cell.column)

                # If real content exceeds the print_area by more than 2 rows,
                # the print_area is stale/template — ignore it and use real bounds.
                if real_last_row > max_row + 2:
                    print(
                        f"[DEBUG get_sheet_used_range] print_area claims last_row={max_row} "
                        f"but real content ends at row {real_last_row} — using real bounds"
                    )
                    print(
                        f"[DEBUG get_sheet_used_range] real scan → "
                        f"last_row={real_last_row} last_col={real_last_col}"
                    )
                    return real_last_row, real_last_col

                print(
                    f"[DEBUG get_sheet_used_range] from print_area → "
                    f"last_row={max_row} last_col={max_col}"
                )
                return max_row, max_col
        except Exception as exc:
            print(
                f"[DEBUG get_sheet_used_range] could not parse "
                f"print_area={ws.print_area!r}: {exc}"
            )

    dim = ws.calculate_dimension()
    if dim:
        min_col, min_row, max_col, max_row = range_boundaries(dim)
    else:
        min_row = min_col = 1
        max_row = ws.max_row
        max_col = ws.max_column

    real_last_row = real_last_col = 1

    for row in ws.iter_rows(min_row=min_row, max_row=max_row,
                            min_col=min_col, max_col=max_col):
        leading_empty = 0
        for cell in row:
            if isinstance(cell, MergedCell):
                continue
            if cell.value is not None and str(cell.value).strip():
                break
            leading_empty += 1
        else:
            leading_empty = len(row)

        if leading_empty > 10:
            continue

        for cell in row:
            if isinstance(cell, MergedCell):
                continue
            if (cell.data_type == "f"
                    or (cell.value is not None
                        and not (isinstance(cell.value, str)
                                 and cell.value.strip() == ""))):
                real_last_row = max(real_last_row, cell.row)
                real_last_col = max(real_last_col, cell.column)
    print(
        f"[DEBUG get_sheet_used_range] scanned dim={dim} → "
        f"real_last_row={real_last_row} real_last_col={real_last_col}"
    )
    return real_last_row, real_last_col

def detect_border_state(ws, last_row, last_col):
    border_cells = full_cells = 0
    for row in ws.iter_rows(min_row=1, max_row=min(last_row, 80),
                            min_col=1, max_col=min(last_col, 30)):
        for cell in row:
            if isinstance(cell, MergedCell):
                continue
            b = cell.border
            if not b:
                continue
            sides = [b.left.style if b.left else None,
                     b.right.style if b.right else None,
                     b.top.style if b.top else None,
                     b.bottom.style if b.bottom else None]
            count = sum(bool(s) for s in sides)
            if count > 0:
                border_cells += 1
            if count == 4:
                full_cells += 1
    if full_cells > 20:
        print(f"[DEBUG detect_border_state] border_cells={border_cells} full_cells={full_cells} → FULL_GRID")
        return "FULL_GRID"
    if border_cells > 10:
        print(f"[DEBUG detect_border_state] border_cells={border_cells} full_cells={full_cells} → OUTER_BOX_ONLY")
        return "OUTER_BOX_ONLY"
    print(f"[DEBUG detect_border_state] border_cells={border_cells} full_cells={full_cells} → NO_BORDERS")
    return "NO_BORDERS"


def find_rectangular_blocks(ws, last_row, last_col):
    blocks, visited = [], set()
    for r in range(1, last_row + 1):
        for c in range(1, last_col + 1):
            if (r, c) in visited:
                continue
            cell = ws.cell(r, c)
            if isinstance(cell, MergedCell):
                continue
            b = cell.border
            if not b:
                continue
            top  = b.top.style  if b.top  else None
            left = b.left.style if b.left else None
            if not (top and left):
                continue
            c2 = c
            while c2 <= last_col:
                b2 = ws.cell(r, c2).border
                if not b2 or not (b2.top and b2.top.style):
                    break
                c2 += 1
            r2 = r
            while r2 <= last_row:
                b2 = ws.cell(r2, c).border
                if not b2 or not (b2.left and b2.left.style):
                    break
                r2 += 1
            if (c2 - c) >= 3 and (r2 - r) >= 3:
                blocks.append((r, r2 - 1, c, c2 - 1))
                for rr in range(r, r2):
                    for cc in range(c, c2):
                        visited.add((rr, cc))
    print(f"[DEBUG find_rectangular_blocks] found {len(blocks)} block(s): {blocks}")
    return blocks


def find_qty_split_cols(ws, last_row):
    """
    Detect the split-qty pattern where a Qty header spans 3 columns:
      col_a = number (e.g. 25), col_b = label (e.g. "kit(s)").
    Returns (header_row, number_col, label_col) or None if not found.
    """
    for r in range(1, min(last_row, 30)):
        for m in ws.merged_cells.ranges:
            if m.min_row != r or m.max_row < r:
                continue
            if m.max_col - m.min_col < 1:
                continue
            anchor = ws.cell(m.min_row, m.min_col)
            if isinstance(anchor, MergedCell):
                continue
            if str(anchor.value or "").strip().lower() == "qty":
                print(f"[DEBUG find_qty_split_cols] found 'Qty' merge at row={r} col={m.min_col}..{m.max_col}")
                return r, m.min_col, m.max_col
    print(f"[DEBUG find_qty_split_cols] no split-Qty header found")
    return None


def consolidate_qty_column(ws, last_row, qty_header_row, num_col, label_col):
    """
    Consolidate a split Qty column into a single column (num_col).
    """
    data_rows = []
    for r in range(qty_header_row + 1, last_row + 1):
        label_cell = ws.cell(r, label_col)
        if isinstance(label_cell, MergedCell):
            continue
        val = str(label_cell.value or "").strip()
        if val:
            data_rows.append(r)

    if not data_rows:
        return

    for r in data_rows:
        qty_num = None
        for c in range(num_col, label_col):
            cell = ws.cell(r, c)
            if not isinstance(cell, MergedCell) and cell.value is not None:
                qty_num = cell.value
                break

        g_cell = ws.cell(r, num_col)
        if qty_num is not None and str(qty_num).strip():
            try:
                g_cell.value = float(qty_num) if "." in str(qty_num) else int(qty_num)
                g_cell.number_format = '0" kit(s)"'
            except (ValueError, TypeError):
                g_cell.value = qty_num
        else:
            g_cell.value = 0
            g_cell.number_format = '0" kit(s)"'

        for c in range(num_col + 1, label_col + 1):
            cell = ws.cell(r, c)
            if not isinstance(cell, MergedCell):
                cell.value = None

    cols_to_delete = list(range(num_col + 1, label_col + 1))
    shift = len(cols_to_delete)

    # ── Rescue header-area data from cols about to be deleted ───
    first_col_after = label_col + 1
    for r in range(1, qty_header_row):
        for c in cols_to_delete:
            cell = ws.cell(r, c)
            if isinstance(cell, MergedCell) or not cell.value:
                continue
            if not str(cell.value).strip():
                continue
            target_col = first_col_after
            while target_col <= ws.max_column:
                tgt = ws.cell(r, target_col)
                if not isinstance(tgt, MergedCell) and (tgt.value is None or str(tgt.value).strip() == ''):
                    tgt.value = cell.value
                    cell.value = None
                    print(f"[RESCUE] R{r}C{c} -> C{target_col}: {repr(str(tgt.value)[:40])}")
                    break
                target_col += 1

    for r in data_rows:
        for c in range(1, ws.max_column + 1):
            cell = ws.cell(r, c)
            if isinstance(cell, MergedCell) or not cell.value:
                continue
            val = str(cell.value)
            if not val.startswith("="):
                continue
            import re
            def shift_ref(m):
                col_letter = m.group(1)
                row_num    = m.group(2)
                col_idx    = sum(
                    (ord(ch) - ord("A") + 1) * (26 ** i)
                    for i, ch in enumerate(reversed(col_letter.upper()))
                )
                if num_col < col_idx <= label_col:
                    col_idx = num_col
                elif col_idx > label_col:
                    col_idx -= shift
                return get_column_letter(col_idx) + row_num

            new_val = re.sub(r"([A-Z]+)(\d+)", shift_ref, val)
            cell.value = new_val

    merges_to_remove = [
        str(m) for m in ws.merged_cells.ranges
        if m.min_col <= label_col and m.max_col >= num_col
        and m.min_col != m.max_col
        and (m.min_row <= qty_header_row <= m.max_row)
    ]
    for mr in merges_to_remove:
        ws.merged_cells.remove(mr)

    for m_str in merges_to_remove:
        try:
            parts = m_str.split(":")
            from openpyxl.utils import column_index_from_string
            def parse_ref(ref):
                import re
                m = re.match(r"([A-Z]+)(\d+)", ref)
                return column_index_from_string(m.group(1)), int(m.group(2))
            _, r1 = parse_ref(parts[0])
            _, r2 = parse_ref(parts[1])
            if r1 != r2:
                ws.merge_cells(
                    f"{get_column_letter(num_col)}{r1}:"
                    f"{get_column_letter(num_col)}{r2}"
                )
        except Exception:
            pass

    for m in list(ws.merged_cells.ranges):
        if any(m.min_col <= c <= m.max_col for c in cols_to_delete):
            try:
                ws.merged_cells.remove(str(m))
            except Exception:
                pass

    for col in sorted(cols_to_delete, reverse=True):
        ws.delete_cols(col)

    print(f"[QTY CONSOLIDATE] Merged cols {num_col}–{label_col} into col {num_col}; "
          f"deleted {len(cols_to_delete)} column(s).")


def find_description_header(ws, last_row):
    """
    Locate the Description column header merge.
    Returns (header_row, anchor_col, max_col) or None.
    The header is identified by a merged cell whose value is 'Description'
    (case-insensitive) or 'Desc' within the first 30 rows.
    """
    for m in ws.merged_cells.ranges:
        if m.min_row > 30:
            continue
        anchor = ws.cell(m.min_row, m.min_col)
        if isinstance(anchor, MergedCell):
            continue
        val = str(anchor.value or "").strip().lower()
        if val in ("description", "desc"):
            print(f"[DEBUG find_description_header] found '{val}' at row={m.min_row} col={m.min_col}..{m.max_col}")
            return m.min_row, m.min_col, m.max_col
    print(f"[DEBUG find_description_header] no Description header found in first 30 rows")
    return None


def fix_description_col_merges(ws, last_row, desc_header_row, desc_min_col, desc_max_col):
    """
    Ensure all description data rows and sub-rows are merged to start at
    desc_min_col (matching the header), rather than one column to the right.

    Problem: The 'Description' header is anchored at col B (desc_min_col=2)
    spanning B:F, but individual data merges start at col C (desc_min_col+1).
    Sub-rows (detail lines) have data in C with no merge at all.
    Fix: extend every description merge and unmerged detail row so they start
    at desc_min_col, giving visual alignment with the header.
    """
    data_col = desc_min_col + 1  # where data currently sits (one col right of header anchor)

    # ── Step 1: Fix existing merges that start one col too far right ──
    merges_to_fix = [
        (m.min_row, m.max_row, m.min_col, m.max_col)
        for m in ws.merged_cells.ranges
        if m.min_col == data_col and m.max_col == desc_max_col
        and m.min_row > desc_header_row
    ]

    for min_row, max_row, min_col, max_col in merges_to_fix:
        old_ref = f"{get_column_letter(min_col)}{min_row}:{get_column_letter(max_col)}{max_row}"
        ws.merged_cells.remove(old_ref)

        # Move value from data_col -> desc_min_col if anchor is empty
        anchor_cell = ws.cell(min_row, desc_min_col)
        src_cell    = ws.cell(min_row, data_col)
        if (not isinstance(anchor_cell, MergedCell)
                and (anchor_cell.value is None or str(anchor_cell.value).strip() == "")):
            anchor_cell.value = src_cell.value
            if src_cell.font:
                anchor_cell.font = copy.copy(src_cell.font)
            src_cell.value = None

        new_ref = f"{get_column_letter(desc_min_col)}{min_row}:{get_column_letter(max_col)}{max_row}"
        ws.merge_cells(new_ref)
        print(f"[DESC FIX] Merge extended: {old_ref} -> {new_ref}")

    # ── Step 2: Fix unmerged sub-rows (detail lines) ──
    # These rows have content in data_col only (no merge, no Part# in col A).
    for r in range(desc_header_row + 1, last_row + 1):
        src_cell    = ws.cell(r, data_col)
        anchor_cell = ws.cell(r, desc_min_col)
        a_cell      = ws.cell(r, 1)  # Part# / item column

        # Skip if src is already merged (handled above)
        if isinstance(src_cell, MergedCell):
            continue
        # Skip if no data in the source cell
        if src_cell.value is None or str(src_cell.value).strip() == "":
            continue
        # Legacy prenormalize behavior: do not merge main item rows into the
        # description block when column A has its own item/part value.
        if not isinstance(a_cell, MergedCell) and a_cell.value and str(a_cell.value).strip():
            continue
        # Move value to anchor column and add merge across full description width
        if (not isinstance(anchor_cell, MergedCell)
                and (anchor_cell.value is None or str(anchor_cell.value).strip() == "")):
            anchor_cell.value = src_cell.value
            if src_cell.font:
                anchor_cell.font = copy.copy(src_cell.font)
            src_cell.value = None

        new_ref = f"{get_column_letter(desc_min_col)}{r}:{get_column_letter(desc_max_col)}{r}"
        ws.merge_cells(new_ref)
        print(f"[DESC FIX] Sub-row merged: row {r} -> {new_ref}")


def find_size_qty_tables(ws, last_row, last_col):
    """
    Detect all Size/Quantity input table sections in the worksheet.

    These tables have a repeating pattern of alternating 'Size' and
    'QUANTITY (in pcs)' column headers, with size labels in the Size columns
    and blank quantity input cells beside them.

    Returns a list of dicts, each describing one table section:
        {
            'header_row': int,
            'end_row':    int,
            'groups':     [(size_col, qty_col), ...]
        }
    """
    tables = []
    r = 1
    while r <= last_row:
        # Scan for a header row that contains multiple 'Size' values
        size_cols = []
        qty_cols  = []
        for c in range(1, last_col + 1):
            cell = ws.cell(r, c)
            if isinstance(cell, MergedCell):
                continue
            val = str(cell.value or "").strip().lower()
            if val == "size" or val == "size 1\n(e.g. s,m,l etc)":
                size_cols.append(c)
            elif "quantity" in val and "pcs" in val:
                qty_cols.append(c)

        if len(size_cols) >= 1 and len(qty_cols) >= 1 and len(size_cols) == len(qty_cols):
            header_row = r
            groups = list(zip(size_cols, qty_cols))

            # Find the end of this table — last consecutive non-empty data row
            end_row = header_row
            for dr in range(header_row + 1, last_row + 1):
                row_has_data = False
                for sc, _ in groups:
                    cell = ws.cell(dr, sc)
                    if not isinstance(cell, MergedCell) and cell.value is not None:
                        row_has_data = True
                        break
                if row_has_data:
                    end_row = dr
                else:
                    # Allow one blank row gap (some tables have gaps)
                    next_has_data = False
                    for dr2 in range(dr + 1, min(dr + 3, last_row + 1)):
                        for sc, _ in groups:
                            cell = ws.cell(dr2, sc)
                            if not isinstance(cell, MergedCell) and cell.value is not None:
                                next_has_data = True
                                break
                        if next_has_data:
                            break
                    if not next_has_data:
                        break

            tables.append({
                'header_row': header_row,
                'end_row':    end_row,
                'groups':     groups,
            })
            print(f"[DEBUG find_size_qty_tables] table at row {header_row}–{end_row} "
                  f"groups={groups}")
            r = end_row + 1
        else:
            r += 1

    print(f"[DEBUG find_size_qty_tables] total tables found: {len(tables)}")
    return tables


def fix_missing_qty_borders(ws, last_row, last_col):
    """
    Fix Size/Quantity input tables where quantity cells are missing borders.

    Root cause observed in Nike size-strip order forms: some column groups
    (typically the first 1–2 groups) have no borders at all on their Size and
    Quantity input cells, while later groups have partial or full borders.
    This makes those cells visually invisible / appear merged when printed.

    Strategy:
    1. Detect all Size/Quantity header rows in the sheet.
    2. For each table, apply consistent thin borders to every Size and Quantity
       cell from the header row through the last data row.
    """
    thin = Side(style="thin")
    full_border = Border(left=thin, right=thin, top=thin, bottom=thin)

    tables = find_size_qty_tables(ws, last_row, last_col)
    if not tables:
        print("[DEBUG fix_missing_qty_borders] no Size/Qty tables found — skipping")
        return

    total_fixed = 0
    for tbl in tables:
        header_row = tbl['header_row']
        end_row    = tbl['end_row']
        groups     = tbl['groups']

        for r in range(header_row, end_row + 1):
            for sc, qc in groups:
                for c in [sc, qc]:
                    cell = ws.cell(r, c)
                    if isinstance(cell, MergedCell):
                        continue
                    # Check whether all four sides are already set
                    b = cell.border
                    already_full = (
                        b and
                        (b.left  and b.left.style)  and
                        (b.right and b.right.style) and
                        (b.top   and b.top.style)   and
                        (b.bottom and b.bottom.style)
                    )
                    if not already_full:
                        cell.border = full_border
                        total_fixed += 1

        print(f"[fix_missing_qty_borders] table rows {header_row}–{end_row}: "
              f"fixed {total_fixed} cells so far")

    print(f"[fix_missing_qty_borders] DONE — total cells fixed: {total_fixed}")


#2
def _resolve_fit_to_height(ws, last_row, last_col, layout_mode="auto"):
    """
    Blend normalize.py and prenormalize.py PDF layout behavior.

    normalize.py used fitToHeight=0 so tall sheets can spill to multiple pages.
    prenormalize.py used fitToHeight=True, which works better for compact sheets
    that should stay on one PDF page.  Auto keeps both behaviors available.
    """
    mode = str(layout_mode or "auto").strip().lower()
    if mode in {"prenormalize", "legacy", "single_page", "single-page"}:
        return 1
    if mode in {"normalize", "multi_page", "multi-page"}:
        return 0

    populated_cells = 0
    for row in ws.iter_rows(
        min_row=1,
        max_row=last_row,
        min_col=1,
        max_col=last_col,
    ):
        for cell in row:
            if isinstance(cell, MergedCell):
                continue
            if cell.value is not None and str(cell.value).strip():
                populated_cells += 1

    # Compact sheets usually render better with the old prenormalize one-page
    # height. Taller or denser sheets need normalize.py's multi-page height.
    if last_row <= 90 and last_col <= 18 and populated_cells <= 420:
        return 1
    return 0


def normalize_print_settings(src_xlsx: str, layout_mode: str = "auto") -> str:

    wb = load_workbook(src_xlsx)

    for ws in wb.worksheets:
        print(f"\n{'='*60}")
        print(f"[DEBUG NORMALIZE] Sheet: '{ws.title}'  file: {src_xlsx}")
        print(f"[DEBUG NORMALIZE] Raw max_row={ws.max_row}  max_column={ws.max_column}")
        print(f"[DEBUG NORMALIZE] Total merged ranges: {len(list(ws.merged_cells.ranges))}")
        print(f"{'='*60}")

        last_row, last_col = get_sheet_used_range(ws)
        print(f"[DEBUG NORMALIZE] STEP 0 — used range: last_row={last_row}  last_col={last_col}")

        # ── 0a. Fix description column merges BEFORE qty consolidation ──
        desc_info = find_description_header(ws, last_row)
        if desc_info:
            hdr_row, d_min_col, d_max_col = desc_info
            print(f"[DEBUG NORMALIZE] STEP 0a — fixing desc merges: header_row={hdr_row} cols={d_min_col}..{d_max_col}")
            fix_description_col_merges(ws, last_row, hdr_row, d_min_col, d_max_col)
            last_row, last_col = get_sheet_used_range(ws)
            print(f"[DEBUG NORMALIZE] STEP 0a DONE — new used range: last_row={last_row}  last_col={last_col}")
        else:
            print(f"[DEBUG NORMALIZE] STEP 0a — no Description header found, skipping desc fix")

        # ── 0b. Consolidate split Qty columns ──────────────────────────
        qty_info = find_qty_split_cols(ws, last_row)
        if qty_info:
            hdr_row, num_col, label_col = qty_info
            if label_col > num_col:
                print(f"[DEBUG NORMALIZE] STEP 0b — consolidating Qty cols {num_col}..{label_col}")
                consolidate_qty_column(ws, last_row, hdr_row, num_col, label_col)
                last_row, last_col = get_sheet_used_range(ws)
                print(f"[DEBUG NORMALIZE] STEP 0b DONE — new used range: last_row={last_row}  last_col={last_col}")
            else:
                print(f"[DEBUG NORMALIZE] STEP 0b — Qty merge found but label_col <= num_col, skipping")
        else:
            print(f"[DEBUG NORMALIZE] STEP 0b — no split-Qty found, skipping")

        # ── 0c. Fix missing borders on Size/Quantity input tables ──────
        print(f"[DEBUG NORMALIZE] STEP 0c — fixing missing qty cell borders")
        fix_missing_qty_borders(ws, last_row, last_col)
        print(f"[DEBUG NORMALIZE] STEP 0c DONE")

        # ── 1. Identify spacer columns ─────────────────────────────────
        spacers = find_spacer_cols(ws, last_row, last_col)

        # Convert booleans to text so LibreOffice doesn't convert them to 1/0
        bool_count = 0
        for r in range(1, last_row + 1):
            for c in range(1, last_col + 1):

                cell = ws.cell(row=r, column=c)

                if isinstance(cell, MergedCell):
                    continue

                if isinstance(cell.value, bool):
                    cell.value = "TRUE" if cell.value else "FALSE"
                    bool_count += 1

        print(f"[DEBUG NORMALIZE] STEP 1 — spacers={spacers}  booleans converted={bool_count}")

        end_col = get_column_letter(max(1, last_col))
        ws.print_area = f"A1:{end_col}{max(1, last_row)}"
        print(f"[DEBUG NORMALIZE] STEP 2 — print_area set to A1:{end_col}{max(1, last_row)}")

        ws.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)

        ws.page_setup.fitToWidth = 1
        ws.page_setup.fitToHeight = _resolve_fit_to_height(ws, last_row, last_col, layout_mode)
        ws.page_setup.scale = None
        ws.page_setup.orientation = ws.ORIENTATION_LANDSCAPE
        ws.page_setup.paperSize = ws.PAPERSIZE_A3

        ws.page_margins = PageMargins(
            left=0.4,
            right=0.4,
            top=0.4,
            bottom=0.4,
            header=0.2,
            footer=0.2
        )
        print(
            "[DEBUG NORMALIZE] STEP 2 — page setup: "
            f"Landscape A3, fitToWidth=1, fitToHeight={ws.page_setup.fitToHeight}"
        )

        # --------------------------------------------------
        # SMART COLUMN AUTO WIDTH (handles multiline cells)
        # --------------------------------------------------
        spacer_set = set(spacers)
        col_widths = {}
        for col_idx in range(1, last_col + 1):

            col_letter = get_column_letter(col_idx)

            if col_idx in spacer_set:
                continue

            max_length = 0

            for row in ws.iter_rows(
                min_row=1,
                max_row=last_row,
                min_col=col_idx,
                max_col=col_idx
            ):

                cell = row[0]

                if isinstance(cell, MergedCell):
                    continue

                if cell.value:

                    text = str(cell.value)
                    nf = cell.number_format or ""
                    if '"' in nf:
                        quoted = "".join(re.findall(r'"([^"]*)"', nf))
                        if quoted.strip():
                            text = text + quoted

                    for part in text.split("\n"):
                        max_length = max(max_length, len(part))

            width = min(max(max_length * 1.05, 10), 40)
            ws.column_dimensions[col_letter].width = width
            col_widths[col_letter] = round(width, 1)

        print(f"[DEBUG NORMALIZE] STEP 3 — column widths set: {col_widths}")

        # Collapse spacer cols to near-zero AFTER all other sizing
        if spacers:
            collapse_spacer_cols(ws, spacers)

        # --------------------------------------------------
        # MATRIX DETECTION (UNCHANGED)
        # --------------------------------------------------
        apply_border = False
        header_row_index = None

        for r in range(1, min(last_row, 30)):

            row_values = [
                ws.cell(row=r, column=c).value
                for c in range(1, last_col + 1)
            ]

            filled = [str(v).strip() for v in row_values if v not in (None, "")]

            if len(filled) >= 4:
                header_row_index = r
                break

        print(f"[DEBUG NORMALIZE] STEP 4 — matrix detection: header_row_index={header_row_index}")

        if header_row_index:

            fill_counts = []
            numeric_hits = 0
            checked_rows = 0

            for r in range(header_row_index + 1, min(last_row, header_row_index + 15)):

                row_vals = [
                    ws.cell(row=r, column=c).value
                    for c in range(1, last_col + 1)
                ]

                filled = [v for v in row_vals if v not in (None, "")]

                if not filled:
                    continue

                fill_counts.append(len(filled))
                checked_rows += 1

                if sum(str(v).replace(".", "", 1).isdigit() for v in filled) >= 2:
                    numeric_hits += 1

            if fill_counts:

                most_common = max(set(fill_counts), key=fill_counts.count)
                consistency_ratio = fill_counts.count(most_common) / len(fill_counts)

                if consistency_ratio > 0.6 and numeric_hits / max(1, checked_rows) > 0.5:
                    apply_border = True

            print(f"[DEBUG NORMALIZE] STEP 4 — fill_counts={fill_counts[:5]}  consistency={round(consistency_ratio,2) if fill_counts else 'N/A'}  numeric_ratio={round(numeric_hits/max(1,checked_rows),2)}  apply_border={apply_border}")

        # --------------------------------------------------
        # BORDER HANDLING (UNCHANGED)
        # --------------------------------------------------
        border_state = detect_border_state(ws, last_row, last_col)
        print(f"[DEBUG NORMALIZE] STEP 5 — border_state={border_state}")

        thin = Side(style="thin")

        if border_state == "FULL_GRID":

            print("[SKIP] Grid already exists")

        elif border_state == "OUTER_BOX_ONLY":

            print("[ADDING INNER GRID TO BOXES]")

            blocks = find_rectangular_blocks(ws, last_row, last_col)

            for r1, r2, c1, c2 in blocks:

                for r in range(r1, r2 + 1):
                    for c in range(c1, c2 + 1):

                        cell = ws.cell(row=r, column=c)

                        if isinstance(cell, MergedCell):
                            continue

                        cell.border = Border(
                            left=thin,
                            right=thin,
                            top=thin,
                            bottom=thin
                        )

        elif border_state == "NO_BORDERS":

            borderless_table = False

            if header_row_index:

                fill_counts = []
                numeric_rows = 0
                checked_rows = 0

                for r in range(header_row_index + 1, min(last_row, header_row_index + 30)):

                    row_vals = [
                        ws.cell(row=r, column=c).value
                        for c in range(1, last_col + 1)
                    ]

                    filled = [v for v in row_vals if v not in (None, "")]

                    if len(filled) < 4:
                        continue

                    fill_counts.append(len(filled))
                    checked_rows += 1

                    if sum(str(v).replace(".", "", 1).isdigit() for v in filled) >= 2:
                        numeric_rows += 1

                if fill_counts:

                    most_common = max(set(fill_counts), key=fill_counts.count)

                    consistency = fill_counts.count(most_common) / len(fill_counts)

                    numeric_ratio = numeric_rows / max(1, checked_rows)

                    if (
                        most_common >= 5
                        and consistency > 0.6
                        and numeric_ratio > 0.4
                    ):
                        borderless_table = True

                    print(f"[DEBUG NORMALIZE] STEP 5 NO_BORDERS check — most_common={most_common}  consistency={round(consistency,2)}  numeric_ratio={round(numeric_ratio,2)}  borderless_table={borderless_table}")

            print(f"[DEBUG NORMALIZE] STEP 5 — apply_border={apply_border}  borderless_table={borderless_table}")

            if apply_border or borderless_table:

                start = header_row_index
                end = min(last_row, header_row_index + 200)
                print(f"[DEBUG NORMALIZE] STEP 5 — applying full thin border from row {start} to {end}")

                for r in range(start, end + 1):
                    for c in range(1, last_col + 1):

                        cell = ws.cell(row=r, column=c)

                        if isinstance(cell, MergedCell):
                            continue

                        cell.border = Border(
                            left=thin,
                            right=thin,
                            top=thin,
                            bottom=thin
                        )

        # --------------------------------------------------
        # CENTER ALIGNMENT
        # --------------------------------------------------
        center_align = Alignment(
            horizontal="center",
            vertical="center",
            wrap_text=True
        )

        for r in range(1, last_row + 1):
            for c in range(1, last_col + 1):

                cell = ws.cell(row=r, column=c)

                if isinstance(cell, MergedCell):
                    continue

                cell.alignment = center_align

        # --------------------------------------------------
        # AUTO ROW HEIGHT (IMPROVED WRAP CALCULATION)
        # --------------------------------------------------
        import math

        for r in range(1, last_row + 1):

            max_height = 18

            for c in range(1, last_col + 1):

                cell = ws.cell(row=r, column=c)

                if isinstance(cell, MergedCell):
                    continue

                if not cell.value:
                    continue

                text = str(cell.value)

                col_letter = get_column_letter(c)
                col_width = ws.column_dimensions[col_letter].width or 12

                chars_per_line = max(int(col_width * 1.15), 8)

                line_count = 0

                for part in text.split("\n"):
                    line_count += max(1, math.ceil(len(part) / chars_per_line))

                height = line_count * 16

                if height > max_height:
                    max_height = height

            ws.row_dimensions[r].height = max_height

    tmp_dir = tempfile.mkdtemp()

    out_path = os.path.join(
        tmp_dir,
        os.path.basename(src_xlsx).replace(".xlsx", "_printfixed.xlsx")
    )

    wb.save(out_path)
    wb.close()

    print(f"\n[DEBUG NORMALIZE] DONE — saved to: {out_path}")
    return out_path
