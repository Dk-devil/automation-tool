import re


SUMMARY_KEYS = (
    "total", "matched", "different",
    "missing_in_a", "missing_in_b", "cross_key_matched",
)


def _empty_summary():
    return {key: 0 for key in SUMMARY_KEYS}


def _summary_for_status(status_internal):
    summary = _empty_summary()
    summary["total"] = 1
    if status_internal in summary:
        summary[status_internal] = 1
    return summary


def _merge_summary(target, source):
    for key in SUMMARY_KEYS:
        target[key] += source.get(key, 0)


def _display_status(status):
    if status in {"missing_in_a", "missing_in_b"}:
        return "missing"
    return status


def _stringify(value):
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return str(value)


def _collapse_spaces(value):
    return " ".join(_stringify(value).replace("\n", " ").split()).strip()


def _normalize_page_name(page_name):
    page_name = _collapse_spaces(page_name)
    if not page_name:
        return "page_1"
    return page_name


def _page_sort_key(page_name):
    match = re.search(r"(\d+)", _collapse_spaces(page_name))
    if match:
        return (0, int(match.group(1)))
    return (1, _collapse_spaces(page_name).lower())


def _is_placeholder_value(raw_value):
    """Detect template/placeholder values that should never be stored."""
    text = _collapse_spaces(raw_value).strip()
    if not text:
        return False
    if re.match(r'^\*[^*]+\*$', text):
        return True
    if re.match(r'^<[^>]+>$', text):
        return True
    if re.match(r'^\[[^\]]+\]$', text):
        return True
    if re.match(r'^\{\{[^}]+\}\}$', text):
        return True
    return False


def _split_plugin_cell_status(a_norm, b_norm):
    if not a_norm and not b_norm:
        return "matched"
    if not a_norm or not b_norm:
        return "missing"
    if a_norm == b_norm:
        return "matched"
    return "different"


def _pairs_from_unknown_object(obj):
    pairs = []
    if isinstance(obj, dict):
        for key, value in obj.items():
            pairs.append((key, value))
    elif isinstance(obj, list):
        for item in obj:
            if isinstance(item, dict):
                if "key" in item and "value" in item:
                    pairs.append((item.get("key"), item.get("value")))
                else:
                    for key, value in item.items():
                        pairs.append((key, value))
    return pairs


def _normalize_table_payload(payload):
    if payload is None:
        return []
    if isinstance(payload, dict):
        return [[payload]]
    if not isinstance(payload, list):
        return []
    if not payload:
        return []
    if all(isinstance(row, dict) for row in payload):
        return [payload]
    tables = []
    for item in payload:
        if isinstance(item, list):
            table_rows = []
            for row in item:
                if isinstance(row, dict):
                    table_rows.append(row)
                elif isinstance(row, list):
                    table_rows.append({f"col_{idx}": cell for idx, cell in enumerate(row)})
            if table_rows:
                tables.append(table_rows)
        elif isinstance(item, dict):
            tables.append([item])
    return tables


def _table_has_data(table):
    """Returns True if table has non-zero order data."""
    VALID_SIZES = {"XS", "S", "M", "L", "XL", "XXL", "XXS", "2XL", "3XL"}
    for row in table:
        if not isinstance(row, dict):
            continue
        vals = list(row.values())

        # Check 1: key contains "total" or "quantity" with numeric value > 0
        for k, v in row.items():
            k_lower = str(k).lower()
            v_str = str(v).strip().replace(",", "").replace(".0", "")
            if "total" in k_lower or "quantity" in k_lower:
                try:
                    if float(v_str or 0) > 0:
                        return True
                except Exception:
                    pass

        # Check 2: a VALUE is "Total:" and next cell has numeric qty > 0
        for i, v in enumerate(vals):
            if "total" in str(v).lower() and i + 1 < len(vals):
                try:
                    qty = float(str(vals[i + 1]).replace(",", "").replace(".0", "") or 0)
                    if qty > 0:
                        return True
                except Exception:
                    pass

        # Check 3: row contains a valid size token
        # Check 3: row contains a valid size token
        for v in vals:
            if str(v).strip().upper() in VALID_SIZES:
                return True
 
        # Check 4: row contains a valid item code (handles Total=0 tables)
        for k, v in row.items():
            k_lower = str(k).lower()
            v_str = str(v).strip()
            if "item" in k_lower or "code" in k_lower:
                if (
                    re.match(r"^\d{6,}$", v_str)
                    or re.match(r"^[A-Za-z0-9][A-Za-z0-9_\-]{3,39}$", v_str)
                ):
                    return True
            # Also check value directly for 6+ digit item codes
            if re.match(r"^\d{6,}$", v_str):
                return True
 
    return False

# REPLACE the existing _table_has_split_worthy_data with this:

def _table_has_split_worthy_data(table):
    """
    Stricter check used ONLY for the table-split decision in page_builder.py.

    A table qualifies for splitting only if it contains:
      - >= 2 distinct valid SIZE rows (excludes camelot artifact tables with 1 size + Total)
      - AND at least one of those size rows has a qty > 0 (excludes blank template rows)

    Handles two real cases:
      Case 1 (Nike PO 132034010): artifact table has 1 size row (XS) + Total
              → count=1 → FALSE → no phantom virtual pages created
      Case 2 (Nike 135771886): blank 3rd table has 0 sizes, Total=0
              → count=0 → FALSE → blank template not mapped as a virtual page
    """
    VALID_SIZES = {
        "XXS", "XS", "S", "M", "L", "XL", "XXL", "XXXL", "MTT",
        "2XL", "3XL", "4XL", "5XL", "1SIZE",
    }
    SKIP_TOKENS = {"total", "total:", "qty", "quantity", "-", "--", "—"}

    if not isinstance(table, list):
        return False

    size_row_count = 0
    has_nonzero_qty = False

    for row in table:
        if not isinstance(row, dict):
            continue

        row_size = None
        row_qty = None

        for key, val in row.items():
            key_norm = str(key).strip().upper().replace("*", "").strip()
            val_str = str(val).strip()
            val_norm = val_str.upper()

            if val_norm.lower() in SKIP_TOKENS:
                continue

            # detect SIZE column with valid size value
            if "SIZE" in key_norm and "MATRIX" not in key_norm and val_norm in VALID_SIZES:
                row_size = val_norm

            # detect QUANTITY column with nonzero value
            if "QUANTITY" in key_norm or key_norm in {"QTY", "QUANTITY (PCS)", "QUANTITY (pcs)"}:
                try:
                    qty = float(val_str.replace(",", "").replace(".0", "") or "0")
                    if qty > 0:
                        row_qty = qty
                except Exception:
                    pass

        if row_size:
            size_row_count += 1
            if row_qty is not None:
                has_nonzero_qty = True

    return size_row_count >= 2 and has_nonzero_qty

def _iter_table_rows(tables):
    for table_idx, table in enumerate(tables):
        if not isinstance(table, list):
            continue
        for row in table:
            if isinstance(row, dict):
                yield table_idx, row
