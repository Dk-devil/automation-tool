from __future__ import annotations

import re
from typing import Any

from .comparator import _collect_mapped_kv, _compare_kv, _compare_tables
from .field_rules import _normalize_field_value
from .page_builder import _build_pages
from .page_mapper import _build_pair_signal, _map_pages
from .utils import _collapse_spaces, _empty_summary, _merge_summary


_CNC_TEXT_LIMIT = 250_000
_CNC_OPTIONAL_FIELDS = {
    "rubber": "nike_woven_rubber_chloroprene",
    "polyurethane": "nike_woven_polyurethane",
    "leather_content": "nike_woven_leather_content",
    "leather_statement": "nike_woven_leather_statement",
    "nfhs_magnetic": "nike_woven_nfhs_magnetic",
    "ce_logo": "nike_woven_ce_logo",
}

_CNC_ORDER_FIELDS = {
    "production_date":    "nike_cnc_production_date",
    "country_of_origin":  "nike_cnc_country_of_origin",
    "factory_code":       "nike_cnc_factory_code",
    "care_set":           "nike_cnc_care_set",
    "fiber_polyester":    "nike_cnc_fiber_polyester",
    "fiber_spandex":      "nike_cnc_fiber_spandex",
    "fiber_polystyrene":  "nike_cnc_fiber_polystyrene",
    "fiber_polyethylene": "nike_cnc_fiber_polyethylene_pe",
}
_CNC_SHORT_LABELS = {
    _CNC_ORDER_FIELDS["production_date"]:   "Production Date",
    _CNC_ORDER_FIELDS["country_of_origin"]: "Country of Origin",
    _CNC_ORDER_FIELDS["factory_code"]:      "Factory Code",
    _CNC_ORDER_FIELDS["care_set"]:          "Care Set",
}
_CNC_EXCEL_BELOW_FIELDS = set(_CNC_SHORT_LABELS)
_CNC_LEATHER_OPTIONAL_TOKENS = (
    "cow leather",
    "goat leather",
    "goatskin",
    "pig leather",
    "sheep leather",
    "kangaroo leather",
    "buffalo leather",
    "leather optional",
)
_CNC_OPTIONAL_COMPARE_FIELDS = set(_CNC_OPTIONAL_FIELDS.values())

_CNC_ORDER_LEVEL_FIELD_MAP = {
    "PRODUCTION DATE":   _CNC_ORDER_FIELDS["production_date"],
    "COUNTRY OF ORIGIN": _CNC_ORDER_FIELDS["country_of_origin"],
    "FACTORY CODE":      _CNC_ORDER_FIELDS["factory_code"],
    "CARE_SET":          _CNC_ORDER_FIELDS["care_set"],
    "CARE SET":          _CNC_ORDER_FIELDS["care_set"],   
    "PRODUCTION":        _CNC_ORDER_FIELDS["production_date"],
}

_CNC_FIBRE_MATERIAL_MAP = {
    "POLYESTER":    _CNC_ORDER_FIELDS["fiber_polyester"],
    "SPANDEX":      _CNC_ORDER_FIELDS["fiber_spandex"],
    "POLYSTYRENE":  _CNC_ORDER_FIELDS["fiber_polystyrene"],
    "POLYETHYLENE": _CNC_ORDER_FIELDS["fiber_polyethylene"],  # matches "POLYETHYLENE (PE)"
}

_CNC_STYLE_RE = re.compile(r"\bP\.\d{3}\.\d{4}\.\d{3}\.[A-Z0-9]+\b", re.IGNORECASE)


def _iter_payload_strings(value: Any):
    if value is None:
        return

    if isinstance(value, str):
        if value:
            yield value
        return

    if isinstance(value, (int, float, bool)):
        yield str(value)
        return

    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(key, str):
                yield key
            yield from _iter_payload_strings(item)
        return

    if isinstance(value, (list, tuple, set)):
        for item in value:
            yield from _iter_payload_strings(item)


def _payload_text(data: dict | None) -> str:
    parts = []
    total = 0

    for text in _iter_payload_strings(data or {}):
        cleaned = _collapse_spaces(text)
        if not cleaned:
            continue

        parts.append(cleaned)
        total += len(cleaned)
        if total >= _CNC_TEXT_LIMIT:
            break

    return " ".join(parts)


def is_cnc_label_order_form(data_a: dict | None, data_b: dict | None) -> bool:
    """
    True when either extracted payload looks like an ENIJR/CNC label order form.

    This intentionally detects from extracted content, not from a filename or a
    fixed local path, so uploads with different names still route here.
    """
    text = _payload_text(data_a) + " " + _payload_text(data_b)
    normalized = re.sub(r"[^A-Z0-9#]+", " ", text.upper())

    has_cnc = " CNC " in f" {normalized} " or "CNC IM# LIST" in text.upper()
    has_label_form = (
        "LABEL ORDER FORM" in normalized
        or "LABEL ORDER FORMS" in normalized
        or "CNC LABEL" in normalized
    )
    has_order_grid = "CUSTOMER PO" in normalized and "ORDER QUANTITY" in normalized

    return bool(has_cnc and (has_label_form or has_order_grid))


def _norm_label(value: Any) -> str:
    text = str(value or "").upper()
    text = re.sub(r"[\r\n]+", " ", text)
    text = re.sub(r"[^A-Z0-9#]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _cnc_field_for_label(label: Any) -> str | None:
    norm = _norm_label(label)
    if not norm:
        return None

    if "ORACLE PART" in norm:
        return "item_number"
    if "ITEM CODE" in norm and "ORACLE" not in norm:
        return "ordered_item"
    if "TOTAL ORDER" in norm and ("QTY" in norm or "QUANTITY" in norm):
        return "ordered_quantity"
    if norm in {"ORDER TYPE", "ORDER TYPES"}:
        return "order_type"
    if "NIKE PO" in norm:
        return "customer_po_no"
    if "RUBBER" in norm and "CHLOROPRENE" in norm:
        return _CNC_OPTIONAL_FIELDS["rubber"]
    if norm.startswith("RUBBER OPTIONAL") or " RUBBER OPTIONAL" in f" {norm}":
        return _CNC_OPTIONAL_FIELDS["rubber"]
    if "POLYURETHANE" in norm or " PU " in f" {norm} ":
        return _CNC_OPTIONAL_FIELDS["polyurethane"]
    if "LEATHER STATEMENT" in norm:
        return _CNC_OPTIONAL_FIELDS["leather_statement"]
    if "NFHS" in norm or "NCAA" in norm or "MAGNETIC" in norm:
        return _CNC_OPTIONAL_FIELDS["nfhs_magnetic"]
    if "CE LOGO" in norm:
        return _CNC_OPTIONAL_FIELDS["ce_logo"]
    if "COW" in norm and "PIG" in norm and ("GOAT" in norm or "GOATSKIN" in norm) and "LEATHER" in norm:
        return _CNC_OPTIONAL_FIELDS["leather_content"]
    if any(token.upper() in norm for token in _CNC_LEATHER_OPTIONAL_TOKENS):
        return _CNC_OPTIONAL_FIELDS["leather_content"]
    if "PRODUCTION DATE" in norm or norm == "PRODUCTION DATE":
        return _CNC_ORDER_FIELDS["production_date"]
    if "COUNTRY OF ORIGIN" in norm or norm in {"COO", "COUNTRY"}:
        return _CNC_ORDER_FIELDS["country_of_origin"]
    if "FACTORY CODE" in norm and "FIBER" not in norm and "FIBRE" not in norm:
        return _CNC_ORDER_FIELDS["factory_code"]
    if norm in {"CARE SET", "CARE_SET"} or (
        "CARE" in norm and "SET" in norm and "INSTRUCTION" not in norm
        and "SYMBOL" not in norm
    ):
        return _CNC_ORDER_FIELDS["care_set"]
    return None


def _clean_cnc_item_number(value: Any) -> str:
    display = re.sub(r"[\u2010-\u2015\u2212]", "-", _collapse_spaces(value))
    display = re.sub(r"(?<=[A-Z0-9])\?(?=[A-Z0-9])", "-", display, flags=re.IGNORECASE)
    display = re.sub(r"\(\s*internal\s*use\s*only\s*\)", "", display, flags=re.IGNORECASE)
    display = re.sub(r"\(\s*internaluseonly\s*\)", "", display, flags=re.IGNORECASE)
    display = re.sub(r"\s*\([^)]*\)\s*$", "", display).strip()

    im_match = re.search(r"\bIM\s*#?\s*(\d+[A-Z0-9]*(?:\s*-\s*[A-Z0-9]+)*)", display, re.IGNORECASE)
    if im_match:
        im_code = re.sub(r"\s+", "", im_match.group(1)).upper()
        return f"IM#{im_code}"
    # ↓ NEW: also strip any parenthetical annotation after the part number
    display = re.sub(r"([A-Z]{1,4}\d{5,}[A-Z]?)\s*\(.*?\)", r"\1", display, flags=re.IGNORECASE)
    match = re.search(r"\b([A-Z]{1,4}\d{5,}[A-Z]?)\b", display, re.IGNORECASE)
    return match.group(1).upper() if match else _collapse_spaces(display)


def _clean_cnc_order_type(value: Any) -> str:
    display = _collapse_spaces(value)
    if not display:
        return ""

    # Match SS CODE with optional OPTIONAL keyword — discard everything after
    match = re.search(
        r"\bSS\s*CODE(?:\s*(?:\(?\s*OPTIONAL\s*\)?))?\b",
        display,
        re.IGNORECASE,
    )
    if match:
        token = _collapse_spaces(match.group(0)).upper()
        # Normalise to canonical forms
        if "OPTIONAL" in token:
            return "SS CODE OPTIONAL"
        return "SS CODE"

    match = re.search(r"\bSSCODE(?:\(?OPTIONAL\)?)?", display, re.IGNORECASE)
    if match:
        return "SS CODE OPTIONAL" if "OPTIONAL" in match.group(0).upper() else "SS CODE"

    return display


def _clean_cnc_field_value(field: str, value: Any) -> str:
    if field == "item_number":
        return _clean_cnc_item_number(value)
    if field == "ordered_item":           # ← ADD THIS
        return _clean_cnc_item_number(value)   # same cleaner strips the parenthetical
    if field == "order_type":
        return _clean_cnc_order_type(value)
    return _collapse_spaces(value)


def _is_cnc_code_cell(value: Any) -> bool:
    display = _collapse_spaces(value)
    return bool(re.fullmatch(r"\d{1,3}", display))


def _row_value_for_pdf_default(row: dict, field_name_key: str) -> str:
    for key, value in row.items():
        if key == field_name_key:
            continue
        if _norm_label(key) != "DEFAULT VALUE":
            continue
        return _collapse_spaces(value)
    return ""


def _row_value_after_key(row: dict, label_key: str, field: str | None = None) -> str:
    seen_label = False
    for key, value in row.items():
        if key == label_key:
            seen_label = True
            continue
        if not seen_label:
            continue
        display = _collapse_spaces(value)
        if field in _CNC_OPTIONAL_COMPARE_FIELDS and _is_cnc_code_cell(display):
            continue
        if display:
            return display
    return ""


def _cnc_raw_key(field: str, raw_key: str) -> str:
    return _CNC_SHORT_LABELS.get(field, raw_key)


def _set_page_field(page: dict, field: str, value: Any, raw_key: str, *, replace: bool = False) -> None:
    display = _clean_cnc_field_value(field, value)
    if not display and not replace:
        return
    if not replace and _collapse_spaces(page.get("kv_display", {}).get(field, "")):
        return

    page.setdefault("kv_display", {})[field] = display
    page.setdefault("kv_normalized", {})[field] = _normalize_field_value(field, display)
    page.setdefault("kv_raw_keys", {})[field] = _cnc_raw_key(field, raw_key)
    normalized = page["kv_normalized"].get(field, "")
    if replace:
        page.setdefault("anchor_values", {}).pop(field, None)
    if normalized:
        page.setdefault("anchor_values", {}).setdefault(field, set()).add(normalized)


def _valid_cnc_below_value(field: str, value: Any) -> str:
    display = _collapse_spaces(value)
    if not display:
        return ""
    if _cnc_field_for_label(display) is not None:
        return ""

    norm = _norm_label(display)
    if field == _CNC_ORDER_FIELDS["factory_code"]:
        if len(display) > 12:
            return ""
        if not re.search(r"[A-Z0-9]", norm):
            return ""
    elif field == _CNC_ORDER_FIELDS["production_date"]:
        if not re.search(r"\b\d{1,2}\s*/\s*\d{4}\b", display):
            return ""
    elif field == _CNC_ORDER_FIELDS["country_of_origin"]:
        if not re.search(r"[A-Z]", norm):
            return ""
    elif field == _CNC_ORDER_FIELDS["care_set"]:
        if len(display) > 20:
            return ""

    return display


def _append_unique_cnc_material(parts: list[str], value: Any) -> None:
    display = _collapse_spaces(value)
    if display and display.lower() not in {part.lower() for part in parts}:
        parts.append(display)


def _append_cnc_material_tokens(parts: list[str], value: Any) -> None:
    for token in re.split(r"\s*,\s*", _collapse_spaces(value)):
        _append_unique_cnc_material(parts, token)


def _row_value_by_norm_key(row: dict, names: set[str]) -> str:
    for key, value in row.items():
        if _norm_label(key) in names:
            return _collapse_spaces(value)
    return ""


def _cnc_percent_is_nonzero(value: Any) -> bool:
    display = _collapse_spaces(value).replace("%", "")
    if not display:
        return False
    try:
        return float(display) != 0
    except (ValueError, TypeError):
        return True


def _format_cnc_material_line(percent: Any, material: Any) -> str:
    percent_display = _collapse_spaces(percent)
    material_display = _collapse_spaces(material).upper()
    if not percent_display:
        return material_display
    suffix = "" if percent_display.endswith("%") else "%"
    return f"{percent_display}{suffix} {material_display}"


def _harvest_cnc_excel_material_content(page: dict, table: list) -> None:
    """
    Collect all values below the Excel Material Content column and compare
    them as one Material Content KV field.
    """
    for row_idx, row in enumerate(table):
        if not isinstance(row, dict):
            continue

        row_text = " ".join(_norm_label(value) for value in row.values())
        if "CUSTOMER PO" not in row_text or "STYLE NUMBER" not in row_text:
            continue  # only act on the header row to find the material column key

        material_col = None
        for col_key, cell_value in row.items():
            if "MATERIAL CONTENT" in _norm_label(cell_value) or "MATERIAL CONTENT" in _norm_label(col_key):
                material_col = col_key
                break
        if material_col is None:
            continue

        material_values = []
        for next_row in table[row_idx + 1:]:
            if not isinstance(next_row, dict):
                continue
            raw_material = _collapse_spaces(next_row.get(material_col, ""))
            if _cnc_field_for_label(raw_material) is not None:
                continue
            _append_cnc_material_tokens(material_values, raw_material)

        if material_values:
            _set_page_field(
                page,
                "material_content",
                "; ".join(material_values),
                "Material Content",
                replace=True,
            )
            return


def _harvest_cnc_excel_below_table_fields(page: dict, table: list) -> None:
    for row_idx, row in enumerate(table):
        if not isinstance(row, dict):
            continue

        row_text = " ".join(_norm_label(value) for value in row.values())
        looks_like_order_header = (
            "CUSTOMER PO" in row_text
            and ("STYLE NUMBER" in row_text or "ORDER QUANTITY" in row_text)
        ) or (
            "FACTORY CODE" in row_text
            and "CARE" in row_text
            and "PRODUCTION DATE" in row_text
        )
        if not looks_like_order_header:
            continue

        # ← ADD: extract fibre content from Material Content column (COL_4)
        _harvest_cnc_excel_material_content(page, table)   # ← NEW CALL

        for col_key, cell_value in row.items():
            field = _cnc_field_for_label(cell_value) or _cnc_field_for_label(col_key)

            if field == "ordered_item":
                for next_row in table[row_idx + 1: row_idx + 4]:
                    if not isinstance(next_row, dict):
                        continue
                    raw_val = _collapse_spaces(next_row.get(col_key, ""))
                    cleaned = _clean_cnc_item_number(raw_val)
                    if cleaned:
                        _set_page_field(page, "ordered_item", cleaned, "Item code", replace=False)
                        break
                continue

            if field not in _CNC_EXCEL_BELOW_FIELDS:
                continue

            for next_row in table[row_idx + 1: row_idx + 8]:
                if not isinstance(next_row, dict):
                    continue
                below_value = _valid_cnc_below_value(field, next_row.get(col_key, ""))
                if below_value:
                    _set_page_field(page, field, below_value, _CNC_SHORT_LABELS[field], replace=True)
                    break


def _prefer_total_order_quantity(page: dict) -> None:
    for raw_field in list(page.get("kv_display", {}).keys()):
        raw_key = page.get("kv_raw_keys", {}).get(raw_field, raw_field)
        if _cnc_field_for_label(raw_key) != "ordered_quantity":
            continue
        if "TOTAL ORDER" not in _norm_label(raw_key):
            continue
        _set_page_field(
            page,
            "ordered_quantity",
            page["kv_display"].get(raw_field, ""),
            raw_key,
            replace=True,
        )
        return


def _harvest_cnc_fields_from_tables(page: dict) -> None:
    source_type = _collapse_spaces(page.get("source_type", "")).lower()
    is_pdf_source = source_type != "excel"

    for table in page.get("tables", []) or []:
        if not isinstance(table, list):
            continue
        if not is_pdf_source:
            _harvest_cnc_excel_below_table_fields(page, table)

        for row in table:
            if not isinstance(row, dict):
                continue

            field_name_key = None
            field_name_value = ""
            for key, value in row.items():
                if _norm_label(key) == "FIELD NAME":
                    field_name_key = key
                    field_name_value = value
                    break

            if field_name_key is not None:
                field = _cnc_field_for_label(field_name_value)
                if is_pdf_source and field in _CNC_EXCEL_BELOW_FIELDS:
                    field = None
                if field:
                    _set_page_field(
                        page,
                        field,
                        _row_value_for_pdf_default(row, field_name_key),
                        str(field_name_value),
                        replace=False,
                    )

            for key, value in row.items():
                field = _cnc_field_for_label(key)
                if not field:
                    continue
                if is_pdf_source and (field in _CNC_OPTIONAL_COMPARE_FIELDS or field in _CNC_EXCEL_BELOW_FIELDS):
                    continue
                # ← ADD: skip if value itself maps to a different CNC field (it's a header row)
                if _cnc_field_for_label(value) is not None:
                    continue
                _set_page_field(page, field, value, str(key), replace=False)

            for key, value in row.items():
                field = _cnc_field_for_label(value)
                if not field:
                    continue
                if is_pdf_source and (field in _CNC_OPTIONAL_COMPARE_FIELDS or field in _CNC_EXCEL_BELOW_FIELDS):
                    continue
                # ← ADD: skip if the next value also maps to a CNC field (header-to-header row)
                next_val = _row_value_after_key(row, key, field)
                if _cnc_field_for_label(next_val) is not None:
                    continue
                _set_page_field(page, field, next_val, str(value), replace=False)


def _move_or_copy_cnc_kv_fields(page: dict) -> None:
    raw_order_key = _collapse_spaces(page.get("kv_raw_keys", {}).get("ordered_item", ""))
    if raw_order_key and _cnc_field_for_label(raw_order_key) == "item_number":
        value = page.get("kv_display", {}).get("ordered_item", "")
        _set_page_field(page, "item_number", value, raw_order_key, replace=True)
        page["kv_display"].pop("ordered_item", None)
        page["kv_normalized"].pop("ordered_item", None)
        page["kv_raw_keys"].pop("ordered_item", None)
        page.get("anchor_values", {}).pop("ordered_item", None)

    for raw_field in list(page.get("kv_display", {}).keys()):
        raw_key = page.get("kv_raw_keys", {}).get(raw_field, raw_field)
        mapped = _cnc_field_for_label(raw_key)
        if mapped:
            _set_page_field(
                page,
                mapped,
                page["kv_display"].get(raw_field, ""),
                raw_key,
                replace=(mapped == raw_field),
            )


def _normalize_existing_cnc_identifiers(page: dict) -> None:
    for field in ("ordered_item", "item_number"):
        value = _collapse_spaces(page.get("kv_display", {}).get(field, ""))
        if not value:
            continue
        raw_key = page.get("kv_raw_keys", {}).get(field, field)
        _set_page_field(page, field, value, raw_key, replace=True)


def _harvest_cnc_order_level_summary(page: dict) -> None:
    for table in page.get("tables", []) or []:
        if not isinstance(table, list):
            continue
        for row in table:
            if not isinstance(row, dict):
                continue

            # PDF format A: named columns "Field Name" + "Code Value"
            field_name_raw = _collapse_spaces(
                row.get("Field Name") or row.get("field name") or ""
            )
            explicit_code_value = _collapse_spaces(
                row.get("Code Value") or row.get("code value") or
                row.get("Default Value") or row.get("default value") or ""
            )
            if field_name_raw and explicit_code_value:
                norm_fn = _norm_label(field_name_raw)
                for label, field in _CNC_ORDER_LEVEL_FIELD_MAP.items():
                    if label in norm_fn:
                        _set_page_field(
                            page,
                            field,
                            explicit_code_value,
                            _CNC_SHORT_LABELS.get(field, field_name_raw),
                            replace=True,
                        )
                        break
                continue
            if field_name_raw:
                continue
            code_value = _collapse_spaces(
                row.get("Code Value") or row.get("code value") or
                row.get("Code Description") or row.get("code description") or  # ← ADD
                row.get("Default Value") or row.get("default value") or ""      # ← ADD
            )
            if field_name_raw and code_value:
                norm_fn = _norm_label(field_name_raw)
                for label, field in _CNC_ORDER_LEVEL_FIELD_MAP.items():
                    if label in norm_fn:
                        _set_page_field(page, field, code_value, field_name_raw, replace=False)
                        break
                continue

            # Excel format: "188\nPRODUCTION DATE" in COL_0, value in COL_1
            col0 = _collapse_spaces(row.get("COL_0") or "")
            col1 = _collapse_spaces(row.get("COL_1") or "")
            if col0 and col1:
                norm_col0 = _norm_label(col0)
                for label, field in _CNC_ORDER_LEVEL_FIELD_MAP.items():
                    if label in norm_col0:
                        _set_page_field(
                            page,
                            field,
                            col1,
                            _CNC_SHORT_LABELS.get(field, col0),
                            replace=True,
                        )
                        break


def _harvest_cnc_fibre_summary(page: dict) -> None:
    for table in page.get("tables", []) or []:
        if not isinstance(table, list) or not table:
            continue

        header_row = table[0] if isinstance(table[0], dict) else {}
        all_values = " ".join(_norm_label(v) for v in header_row.values() if v)
        all_keys = " ".join(_norm_label(k) for k in header_row.keys() if k)
        has_named_fibre_columns = (
            ("PER" in all_keys or "PERCENT" in all_keys)
            and ("VALUE" in all_keys or "MATERIAL" in all_keys)
        )
        if not has_named_fibre_columns and "FIBRE" not in all_values and "FIBER" not in all_values:
            continue

        material_values = []
        rows = table if has_named_fibre_columns else table[1:]
        for row in rows:
            if not isinstance(row, dict):
                continue

            # PDF format: named columns
            material = _row_value_by_norm_key(row, {"VALUE", "MATERIAL"}).upper()
            percent = _row_value_by_norm_key(row, {"PER", "PERCENT", "PERCENTAGE"})

            # Excel format: COL_2 = material, COL_1 = percent
            if not material:
                material = _collapse_spaces(row.get("COL_2") or "").upper()
                percent = _collapse_spaces(row.get("COL_1") or "")

            if not material:
                continue

            # ← ADD: skip zero-percent fibres
            if not _cnc_percent_is_nonzero(percent):
                    continue   # no percentage at all — skip

            _append_unique_cnc_material(
                material_values,
                _format_cnc_material_line(percent, material),
            )

        if material_values:
            _set_page_field(
                page,
                "material_content",
                "; ".join(material_values),
                "Fibre Summary",
                replace=True,
            )

def _fill_ordered_quantity_from_table(page: dict, pages: list[dict]) -> None:
    if _collapse_spaces(page.get("kv_display", {}).get("ordered_quantity", "")):
        return

    source_type = _collapse_spaces(page.get("source_type", "")).lower()
    total = 0
    found_any = False

    if source_type == "excel":
        for table in page.get("tables", []) or []:
            if not isinstance(table, list):
                continue
            qty_col = None
            for row in table:
                if not isinstance(row, dict):
                    continue
                if qty_col is None:
                    for col_key, cell_value in row.items():
                        if "ORDER QUANTITY" in _norm_label(cell_value) or "ORDER QUANTITY" in _norm_label(col_key):
                            qty_col = col_key
                            break
                    continue
                if qty_col is None:
                    continue
                cleaned = _clean_cnc_qty(row.get(qty_col, ""))
                if cleaned:
                    try:
                        total += int(cleaned)
                        found_any = True
                    except ValueError:
                        pass
    else:
        target_po = _cnc_page_po(page)
        rows, _ = _extract_cnc_pdf_order_rows(pages, target_po)
        for row in rows:
            cleaned = _clean_cnc_qty(row.get("quantity", ""))
            if cleaned:
                try:
                    total += int(cleaned)
                    found_any = True
                except ValueError:
                    pass

    if found_any and total > 0:
        _set_page_field(page, "ordered_quantity", str(total), "Total Order Quantity", replace=False)

def _normalize_cnc_pages(pages: list[dict]) -> list[dict]:
    for page in pages:
        _move_or_copy_cnc_kv_fields(page)
        _normalize_existing_cnc_identifiers(page)
        _harvest_cnc_fields_from_tables(page)
        _harvest_cnc_order_level_summary(page)
        _harvest_cnc_fibre_summary(page)
        _prefer_total_order_quantity(page)
        _fill_ordered_quantity_from_table(page, pages)  
    return pages


def _cnc_identity(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", _collapse_spaces(value).lower())


def _clean_cnc_po(value: Any) -> str:
    return _collapse_spaces(value).replace("\u2212", "-")


def _clean_cnc_style(value: Any) -> str:
    match = _CNC_STYLE_RE.search(_collapse_spaces(value).upper())
    return match.group(0).upper() if match else ""


def _clean_cnc_size(value: Any) -> str:
    text = _collapse_spaces(value).upper()
    text = re.sub(r"^\s*SIZE\s*:?\s*", "", text)
    match = re.search(r"\b(?:XXS|XS|S/M|L/XL|S|M|L|XL|XXL|XXXL|OSFM|OS|1SIZE|[2-5]XL)(?:/[A-Z0-9]+)?\b", text)
    return match.group(0).upper() if match else ""


def _clean_cnc_qty(value: Any) -> str:
    text = _collapse_spaces(value).replace(",", "")
    match = re.search(r"\b\d+\b", text)
    return str(int(match.group(0))) if match else ""


def _cnc_page_po(page: dict) -> str:
    return _clean_cnc_po(page.get("kv_display", {}).get("customer_po_no", ""))


def _cnc_target_po(page_a: dict, page_b: dict) -> str:
    po_a = _cnc_page_po(page_a)
    po_b = _cnc_page_po(page_b)
    if po_a and po_b and _cnc_identity(po_a) == _cnc_identity(po_b):
        return po_a
    return po_a or po_b


def _cnc_page_matches_po(page: dict, target_po_norm: str) -> bool:
    if not target_po_norm:
        return True
    if target_po_norm in _cnc_identity(_cnc_page_po(page)):
        return True
    for value in page.get("kv_display", {}).values():
        if target_po_norm in _cnc_identity(value):
            return True
    return False


def _cnc_order_row_key(row: dict) -> str:
    style_key = _cnc_identity(row.get("style_number", ""))
    size_key = _cnc_identity(row.get("size", ""))
    return style_key or f"missingstyle{size_key}{_cnc_identity(row.get('quantity', ''))}"


def _dedupe_cnc_rows(rows: list[dict]) -> list[dict]:
    deduped = {}
    for row in rows:
        key = (_cnc_order_row_key(row), _cnc_identity(row.get("size", "")))
        if not key[0]:
            continue
        deduped[key] = row
    return list(deduped.values())


def _cnc_page_name_parts(page_name: Any) -> set[str]:
    return {
        _collapse_spaces(part)
        for part in str(page_name or "").split(",")
        if _collapse_spaces(part)
    }


def _cnc_current_page_used(current_page: Any, used_pages: list[str]) -> bool:
    current_parts = _cnc_page_name_parts(current_page)
    if not current_parts:
        return False

    for used_page in used_pages or []:
        used_parts = _cnc_page_name_parts(used_page)
        if current_parts & used_parts:
            return True
        if _collapse_spaces(used_page) in current_parts:
            return True
    return False


def _extract_cnc_excel_order_rows(pages: list[dict], target_po: str) -> tuple[list[dict], list[str]]:
    target_po_norm = _cnc_identity(target_po)
    rows = []
    used_pages = []

    for page in pages:
        page_rows = []
        for table in page.get("tables", []) or []:
            if not isinstance(table, list):
                continue

            header_map = {}
            for row in table:
                if not isinstance(row, dict):
                    continue
                found_header_cell = False
                for col_key, cell_value in row.items():
                    label = _norm_label(cell_value)
                    if "CUSTOMER PO" in label:
                        header_map[col_key] = "po"
                        found_header_cell = True
                    elif "STYLE NUMBER" in label:
                        header_map[col_key] = "style_number"
                        found_header_cell = True
                    elif label == "SIZE" or label.startswith("SIZE "):
                        header_map[col_key] = "size"
                        found_header_cell = True
                    elif "ORDER QUANTITY" in label:
                        header_map[col_key] = "quantity"
                        found_header_cell = True
                if found_header_cell and {"po", "style_number", "size", "quantity"} <= set(header_map.values()):
                    continue

                po_col = next((key for key, field in header_map.items() if field == "po"), "COL_0")
                style_col = next((key for key, field in header_map.items() if field == "style_number"), "COL_2")
                size_col = next((key for key, field in header_map.items() if field == "size"), "COL_7")
                qty_col = next((key for key, field in header_map.items() if field == "quantity"), "COL_13")

                po_value = _clean_cnc_po(row.get(po_col, ""))
                if not po_value or (target_po_norm and _cnc_identity(po_value) != target_po_norm):
                    continue

                style = _clean_cnc_style(row.get(style_col, ""))
                size = _clean_cnc_size(row.get(size_col, ""))
                qty = _clean_cnc_qty(row.get(qty_col, ""))
                if not (style or size or qty):
                    continue

                page_rows.append({
                    "po": po_value,
                    "style_number": style,
                    "size": size,
                    "quantity": qty,
                })

        if page_rows:
            used_pages.append(page.get("page", ""))
            rows.extend(page_rows)

    return _dedupe_cnc_rows(rows), used_pages


def _extract_cnc_pdf_order_rows(pages: list[dict], target_po: str) -> tuple[list[dict], list[str]]:
    target_po_norm = _cnc_identity(target_po)
    sizes_by_seq = {}
    styles_by_seq = {}
    kv_styles = []
    kv_styles_seen = set()
    used_pages = []

    for page in pages:
        if not _cnc_page_matches_po(page, target_po_norm):
            continue

        page_used = False
        for kv in page.get("kv_pairs", []) or []:
            if isinstance(kv, dict):
                raw_key = kv.get("key")
                raw_value = kv.get("value")
            elif isinstance(kv, (list, tuple)) and len(kv) >= 2:
                raw_key, raw_value = kv[0], kv[1]
            else:
                continue
            if _norm_label(raw_key) != "STYLE":
                continue
            style = _clean_cnc_style(raw_value)
            style_key = _cnc_identity(style)
            if style and style_key not in kv_styles_seen:
                kv_styles.append(style)
                kv_styles_seen.add(style_key)
                page_used = True

        for table in page.get("tables", []) or []:
            if not isinstance(table, list):
                continue
            for row in table:
                if not isinstance(row, dict):
                    continue
                seq = _clean_cnc_qty(row.get("Seq", "") or row.get("seq", ""))
                if not seq:
                    continue

                size = _clean_cnc_size(row.get("Size", "") or row.get("size", ""))
                qty = _clean_cnc_qty(row.get("Ordered Qty", "") or row.get("Entered Qty", ""))
                if size or qty:
                    sizes_by_seq[seq] = {"size": size, "quantity": qty}
                    page_used = True

                field_name = _norm_label(row.get("Field Name", "") or row.get("field name", ""))
                style = _clean_cnc_style(row.get("Default Value", "") or row.get("default value", ""))
                if "STYLE NUMBER" in field_name and style:
                    styles_by_seq[seq] = style
                    page_used = True

        if page_used:
            used_pages.append(page.get("page", ""))

    sorted_seqs = sorted(sizes_by_seq.keys(), key=lambda value: int(value))
    if len(kv_styles) >= len(sorted_seqs):
        styles_by_seq.update({seq: kv_styles[idx] for idx, seq in enumerate(sorted_seqs)})

    rows = []
    for seq in sorted(set(sizes_by_seq) | set(styles_by_seq), key=lambda value: int(value)):
        size_qty = sizes_by_seq.get(seq, {})
        rows.append({
            "po": target_po,
            "seq": seq,
            "style_number": styles_by_seq.get(seq, ""),
            "size": size_qty.get("size", ""),
            "quantity": size_qty.get("quantity", ""),
        })

    return _dedupe_cnc_rows(rows), used_pages


def _extract_cnc_order_rows(pages: list[dict], target_po: str) -> tuple[list[dict], list[str]]:
    if any(_collapse_spaces(page.get("source_type", "")).lower() == "excel" for page in pages):
        return _extract_cnc_excel_order_rows(pages, target_po)
    return _extract_cnc_pdf_order_rows(pages, target_po)


def _compare_cnc_order_table(page_a: dict, page_b: dict, pages_a: list[dict], pages_b: list[dict]) -> tuple[list[dict], dict]:
    target_po = _cnc_target_po(page_a, page_b)
    rows_a, used_pages_a = _extract_cnc_order_rows(pages_a, target_po)
    rows_b, used_pages_b = _extract_cnc_order_rows(pages_b, target_po)
    current_uses_table = (
        _cnc_current_page_used(page_a.get("page", ""), used_pages_a)
        or _cnc_current_page_used(page_b.get("page", ""), used_pages_b)
    )
    if (used_pages_a or used_pages_b) and not current_uses_table:
        return [], _empty_summary()

    by_key_a = {_cnc_order_row_key(row): row for row in rows_a}
    by_key_b = {_cnc_order_row_key(row): row for row in rows_b}

    compare_rows = []
    matched = different = only_in_a = only_in_b = 0

    for key in sorted(set(by_key_a) | set(by_key_b)):
        a_row = by_key_a.get(key, {})
        b_row = by_key_b.get(key, {})
        cells = []

        for field, label in (
            ("style_number", "Style Number"),
            ("size", "Size"),
            ("quantity", "Quantity"),
        ):
            a_value = a_row.get(field, "")
            b_value = b_row.get(field, "")
            has_a = bool(a_value)
            has_b = bool(b_value)
            if has_a and has_b:
                status = "matched" if _cnc_identity(a_value) == _cnc_identity(b_value) else "different"
            else:
                status = "missing"
            cells.append({
                "field": field,
                "label": label,
                "a_value": a_value,
                "b_value": b_value,
                "status": status,
            })

        if not a_row:
            row_status = "missing"
            only_in_b += 1
        elif not b_row:
            row_status = "missing"
            only_in_a += 1
        elif any(cell["status"] == "different" for cell in cells):
            row_status = "different"
            different += 1
        elif any(cell["status"] == "missing" for cell in cells):
            row_status = "missing"
            different += 1
        else:
            row_status = "matched"
            matched += 1

        compare_rows.append({
            "key": key,
            "po": target_po,
            "a_style_number": a_row.get("style_number", ""),
            "b_style_number": b_row.get("style_number", ""),
            "a_size": a_row.get("size", ""),
            "b_size": b_row.get("size", ""),
            "a_quantity": a_row.get("quantity", ""),
            "b_quantity": b_row.get("quantity", ""),
            "status": row_status,
            "cells": cells,
        })

    if not rows_a and rows_b:
        status = "missing"
    elif rows_a and not rows_b:
        status = "missing"
    elif different or only_in_a or only_in_b:
        status = "different"
    else:
        status = "matched"

    row_summary = {
        "comparison_type": "cnc_label_order_table",
        "table_path": f"{page_a['page']} <-> {page_b['page']}",
        "status": status,
        "po": target_po,
        "matched_rows": matched,
        "different_rows": different,
        "only_in_a_rows": only_in_a,
        "only_in_b_rows": only_in_b,
        "total_rows": len(compare_rows),
        "cnc_rows": compare_rows,
        "table_pages_used_a": used_pages_a,
        "table_pages_used_b": used_pages_b,
        "size_rows": [],
    }

    summary = _empty_summary()
    summary["total"] = 1 if compare_rows else 0
    if compare_rows:
        if status == "matched":
            summary["matched"] = 1
        elif status == "different":
            summary["different"] = 1
        else:
            summary["missing_in_a" if not rows_a and rows_b else "missing_in_b"] = 1
    return ([row_summary] if compare_rows else []), summary


def _compare_page_sets(pages_a: list[dict], pages_b: list[dict]) -> dict:
    mappings, unmapped_a, unmapped_b = _map_pages(pages_a, pages_b)

    page_comparisons = []
    global_kv_summary = _empty_summary()
    global_table_summary = _empty_summary()
    flat_kv_rows = []
    flat_table_rows = []

    for mapping in mappings:
        page_a = pages_a[mapping["idx_a"]]
        page_b = pages_b[mapping["idx_b"]]

        for field in ("ordered_item", "item_number", *_CNC_EXCEL_BELOW_FIELDS):
            if not _collapse_spaces(page_a["kv_display"].get(field, "")):
                val = _collect_mapped_kv(page_a, pages_a, field)
                if val:
                    page_a["kv_display"][field] = val
                    page_a["kv_normalized"][field] = _normalize_field_value(field, val)
                    page_a.setdefault("kv_raw_keys", {})[field] = _CNC_SHORT_LABELS.get(field, field)

            if not _collapse_spaces(page_b["kv_display"].get(field, "")):
                val = _collect_mapped_kv(page_b, pages_b, field)
                if val:
                    page_b["kv_display"][field] = val
                    page_b["kv_normalized"][field] = _normalize_field_value(field, val)
                    page_b.setdefault("kv_raw_keys", {})[field] = _CNC_SHORT_LABELS.get(field, field)

        kv_rows, kv_summary = _compare_kv(page_a, page_b)
        matched_kv_rows = [
            row for row in kv_rows
            if row.get("status") in {"matched", "different", "missing", "cross_key_matched"}
        ]
        table_rows, table_summary = _compare_cnc_order_table(page_a, page_b, pages_a, pages_b)

        _merge_summary(global_kv_summary, kv_summary)
        _merge_summary(global_table_summary, table_summary)

        for row in matched_kv_rows:
            row_copy = dict(row)
            row_copy["page_pair"] = f"{mapping['page_a']} -> {mapping['page_b']}"
            flat_kv_rows.append(row_copy)

        for row in table_rows:
            row_copy = dict(row)
            row_copy["page_pair"] = f"{mapping['page_a']} -> {mapping['page_b']}"
            flat_table_rows.append(row_copy)

        page_comparisons.append({
            "page_a": mapping["page_a"],
            "page_b": mapping["page_b"],
            "score": mapping["score"],
            "confidence": mapping["confidence"],
            "prominent_signal": _build_pair_signal(page_a, page_b),
            "matched_anchors": mapping["matched_anchors"],
            "kv_rows": matched_kv_rows,
            "kv_summary": kv_summary,
            "table_rows": table_rows,
            "table_summary": table_summary,
        })

    return {
        "mode": "cnc_label_order_form_mapping_v1",
        "summary": {
            "kv": global_kv_summary,
            "tables": global_table_summary,
            "page_mapping": {
                "mapped_pairs": len(mappings),
                "unmapped_in_a": len(unmapped_a),
                "unmapped_in_b": len(unmapped_b),
            },
        },
        "page_mappings": [
            {
                "page_a": m["page_a"],
                "page_b": m["page_b"],
                "score": m["score"],
                "confidence": m["confidence"],
                "matched_anchors": m["matched_anchors"],
            }
            for m in mappings
        ],
        "page_comparisons": page_comparisons,
        "unmapped_pages": {"file_a": unmapped_a, "file_b": unmapped_b},
        "kv_rows": flat_kv_rows,
        "table_rows": flat_table_rows,
    }


def compare_cnc_label_order_form(data_a, data_b, source_type_a=None, source_type_b=None):
    """
    CNC label order forms use the existing page builder and page mapper, but
    skip the generic continuation-page merge so each extracted form page can
    map independently.
    """
    pages_a = _normalize_cnc_pages(_build_pages(data_a or {}, source_type=source_type_a))
    pages_b = _normalize_cnc_pages(_build_pages(data_b or {}, source_type=source_type_b))

    return _compare_page_sets(pages_a, pages_b)
