import re
from collections import defaultdict

from .field_rules import (
    ANCHOR_WEIGHTS, FIELD_LABELS, PRIORITY_FIELDS_SET, SKIP_TOP_LEVEL_KEYS,
    _DISPLAY_PRESERVE_FIELDS, _TABLE_ROW_KV_TARGETS,
    _canonical_field_for_key, _is_minimum_order_quantity_key,
    _is_valid_priority_value, _normalize_field_value, _normalize_key_text,
)
from .utils import (
    _collapse_spaces, _normalize_page_name, _page_sort_key,
    _pairs_from_unknown_object, _normalize_table_payload,
    _table_has_data, _iter_table_rows, _is_placeholder_value,
    _table_has_split_worthy_data,
)
from .comparator import _extract_table_meta_map

_EXCEL_COL_KEY_RE = re.compile(r"^col[_ ]?(\d+)$", re.IGNORECASE)
_ITEM_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9])([A-Z]{1,4}\d{5,}[A-Z]?)(?![A-Za-z0-9])", re.IGNORECASE)

_ROW_VALUE_SKIP_TOKENS = {"total", "total:", "qty", "quantity", "-", "--", "—"}
_TABLE_ENTRY_START_FIELDS = {"customer_po_no"}
_TABLE_ENTRY_FIELDS = {
    "customer_po_no",
    "order_number",
    "web_order_number",
    "ad_part_number",
    "ordered_item",
    "item_number",
    "line_number",
    "season_code",
    "size_matrix",
    "style",
    "size",
    "ordered_quantity",
    "garment_style",
    "country_of_origin",
    "coo_french",
    "inseam_style",
    "fit_modifier",
    "heel_drop_type",
    "is_no",
    "type_optional",
    "factory_code",
    "factory",
    "order_company",
    "color",
    "po_remark",
}
_STRONG_ANCHOR_FIELDS = {
    "customer_po_no",
    "order_number",
    "web_order_number",
    "ad_part_number",
    "ordered_item",
    "item_number",
    "line_number",
    "size_matrix",
}


def _extract_table_row_kv(tables):
    promoted = {}

    for table in tables:
        if not isinstance(table, list):
            continue

        for row in table:
            if not isinstance(row, dict):
                continue

            row_fields = {}
            for raw_key, raw_value in row.items():
                canonical = _canonical_field_for_key(raw_key, raw_value)
                if canonical not in _TABLE_ROW_KV_TARGETS:
                    continue
                display = _collapse_spaces(raw_value)
                if not display:
                    continue
                if display.lower() in {"total:", "total", "qty", "quantity"}:
                    continue
                row_fields[canonical] = display

            for canonical, display in row_fields.items():
                if canonical not in promoted:
                    promoted[canonical] = display

        header_row_index = None
        header_col_map = {}

        for idx, row in enumerate(table):
            if not isinstance(row, dict):
                continue

            candidate_map = {}
            for col_key, cell_value in row.items():
                header_label = _collapse_spaces(cell_value)
                if not header_label:
                    continue
                canonical = _canonical_field_for_key(header_label, "")
                if canonical in _TABLE_ROW_KV_TARGETS:
                    candidate_map[col_key] = canonical

            if len(candidate_map) >= 2:
                header_row_index = idx
                header_col_map = candidate_map
                break

        if header_col_map:
            for data_row in table[header_row_index + 1:]:
                if not isinstance(data_row, dict):
                    continue

                for col_key, canonical in header_col_map.items():
                    if canonical in promoted:
                        continue

                    display = _collapse_spaces(data_row.get(col_key, ""))
                    if not display:
                        continue

                    if display.lower() in {"total:", "total", "qty", "quantity", "-", "--"}:
                        continue

                    normalized = _normalize_field_value(canonical, display)
                    if not normalized:
                        continue

                    if canonical in PRIORITY_FIELDS_SET and not _is_valid_priority_value(canonical, normalized):
                        continue

                    promoted[canonical] = display

        if len(promoted) >= 4:
            break

    return promoted


def _table_row_field_for_key(raw_key, raw_value=None):
    canonical = _canonical_field_for_key(raw_key, raw_value)
    key_norm = _normalize_key_text(raw_key)

    if key_norm in {"po", "p o"} or key_norm.endswith(" po"):
        return "customer_po_no"
    if "item" in key_norm and "im" in key_norm:
        return "ordered_item"
    if key_norm == "coo":
        return "country_of_origin"
    if "sum" in key_norm and ("qty" in key_norm or "quantity" in key_norm):
        return "ordered_quantity"
    if "qty" in key_norm and "ordered" not in key_norm and "minimum" not in key_norm:
        return "ordered_quantity"

    return canonical


def _normalized_table_field_value(field, display_value):
    normalized = _normalize_field_value(field, display_value)
    if not normalized:
        return ""
    if field in PRIORITY_FIELDS_SET and not _is_valid_priority_value(field, normalized):
        return ""
    return normalized


def _extract_table_row_fields(row):
    fields = {}

    if not isinstance(row, dict):
        return fields

    for raw_key, raw_value in _ordered_row_items(row):
        field = _table_row_field_for_key(raw_key, raw_value)
        display = _collapse_spaces(raw_value)

        if field in _TABLE_ENTRY_FIELDS:
            if not display or _is_placeholder_value(display):
                continue
            if display.lower() in _ROW_VALUE_SKIP_TOKENS:
                continue

            normalized = _normalized_table_field_value(field, display)
            if not normalized:
                continue

            fields[field] = display

        if _normalize_key_text(raw_key) == "special" and display:
            for special_field, special_value in _parse_native_special_fields(raw_value).items():
                if special_field in fields:
                    continue
                normalized = _normalized_table_field_value(special_field, special_value)
                if normalized:
                    fields[special_field] = special_value

    return fields


def _parse_native_special_fields(text):
    fields = {}
    raw_text = str(text or "").replace("_x000D_", "\n")
    if not _collapse_spaces(raw_text):
        return fields

    parts = [
        part
        for part in re.split(
            r"\s*\n\s*|(?=\b(?:Made|Mad)\s+in\b)|(?=\bSize\s+Matrix\b)|(?=\bFit\s+Modifier\b)|(?=\bGarment\s+Style\s+Field\b)",
            raw_text,
            flags=re.IGNORECASE,
        )
        if _collapse_spaces(part)
    ]

    for part in parts:
        clean = _collapse_spaces(part)
        key_norm = _normalize_key_text(clean.split(":", 1)[0])

        if re.search(r"\bma(?:de|d)\s+in\b", clean, re.IGNORECASE):
            value = re.sub(r"^\s*ma(?:de|d)\s+in\s*:?\s*", "", clean, flags=re.IGNORECASE).strip()
            if value:
                fields["country_of_origin"] = f"MADE IN {value.upper()}"
            continue

        if key_norm.startswith("size matrix"):
            value = clean.split(":", 1)[1].strip() if ":" in clean else clean
            value = re.sub(r"(?i)^size\s+matrix\s*", "", value).strip()
            if value:
                fields["size_matrix"] = value
            continue

        if key_norm.startswith("fit modifier"):
            value = clean.split(":", 1)[1].strip() if ":" in clean else clean
            value = re.sub(r"(?i)^fit\s+modifier\s*", "", value).strip()
            if value:
                fields["fit_modifier"] = value
            continue

        if key_norm.startswith("garment style field"):
            value = clean.split(":", 1)[1].strip() if ":" in clean else clean
            value = re.sub(r"(?i)^garment\s+style\s+field\s*", "", value).strip()
            if value:
                fields["garment_style"] = value

    return fields


def _anchor_score_from_fields(fields):
    score = 0
    strong = 0

    for field, value in fields.items():
        if field not in ANCHOR_WEIGHTS:
            continue
        display = _collapse_spaces(value)
        if not display:
            continue
        normalized = _normalized_table_field_value(field, display)
        if not normalized:
            continue
        score += ANCHOR_WEIGHTS[field]
        if field in _STRONG_ANCHOR_FIELDS:
            strong += 1

    return score, strong


def _anchor_score_from_kv_pairs(kv_pairs):
    fields = {}

    for raw_key, raw_value in kv_pairs:
        if _is_minimum_order_quantity_key(_normalize_key_text(raw_key)):
            continue

        canonical = _canonical_field_for_key(raw_key, raw_value)
        if canonical not in ANCHOR_WEIGHTS:
            continue

        display = _collapse_spaces(raw_value)
        if not display or _is_placeholder_value(display):
            continue
        normalized = _normalized_table_field_value(canonical, display)
        if not normalized:
            continue

        if canonical == "order_number" and not normalized.isdigit():
            continue
        if canonical == "line_number" and "." not in normalized:
            continue

        fields.setdefault(canonical, display)

    return _anchor_score_from_fields(fields)


def _entry_quantity_from_rows(rows):
    total = 0

    for row in rows:
        if not isinstance(row, dict):
            continue
        for raw_key, raw_value in row.items():
            field = _table_row_field_for_key(raw_key, raw_value)
            if field != "ordered_quantity":
                continue
            normalized = _normalize_field_value("ordered_quantity", raw_value)
            if not normalized:
                continue
            try:
                qty = int(normalized)
            except Exception:
                continue
            if qty > 0:
                total += qty

    return str(total) if total > 0 else ""


def _extract_table_entry_groups(tables):
    groups = []

    for table in tables:
        if not isinstance(table, list):
            continue

        current = None
        for row in table:
            if not isinstance(row, dict):
                continue

            row_fields = _extract_table_row_fields(row)
            has_entry_start = any(row_fields.get(field) for field in _TABLE_ENTRY_START_FIELDS)

            if has_entry_start:
                if current is not None:
                    groups.append(current)
                current = {"fields": {}, "rows": []}

            if current is None:
                if not row_fields:
                    continue
                current = {"fields": {}, "rows": []}

            current["rows"].append(row)
            for field, display in row_fields.items():
                if field == "ordered_quantity":
                    continue
                if field not in current["fields"]:
                    current["fields"][field] = display

        if current is not None:
            groups.append(current)

    usable = []
    seen_signatures = set()
    for group in groups:
        rows = group.get("rows", [])
        fields = dict(group.get("fields", {}))
        quantity = _entry_quantity_from_rows(rows)
        if quantity:
            fields["ordered_quantity"] = quantity

        if not any(fields.get(field) for field in _TABLE_ENTRY_START_FIELDS):
            continue

        score, strong = _anchor_score_from_fields(fields)
        if score <= 0:
            continue
        if strong <= 0 and len(fields) < 2:
            continue

        signature = tuple(
            (field, _normalize_field_value(field, fields.get(field, "")))
            for field in (
                "customer_po_no",
                "ordered_item",
                "item_number",
                "ad_part_number",
                "season_code",
                "size_matrix",
                "ordered_quantity",
            )
            if _collapse_spaces(fields.get(field, ""))
        )
        if signature and signature in seen_signatures:
            continue
        if signature:
            seen_signatures.add(signature)

        usable.append({
            "fields": fields,
            "rows": rows,
            "score": score,
            "strong": strong,
        })

    return usable


def _entry_kv_pairs(fields):
    labels = {
        "customer_po_no": "PO#",
        "ordered_item": "Item Code",
        "item_number": "Item Number",
        "ad_part_number": "Part Number",
        "season_code": "SEASON",
        "size_matrix": "Size Matrix",
        "garment_style": "Garment Style",
        "country_of_origin": "COO",
        "coo_french": "COO French",
        "inseam_style": "Inseam Style",
        "fit_modifier": "Fit Modifier",
        "ordered_quantity": "Ordered Quantity",
        "line_number": "Line Number",
        "style": "Style",
        "heel_drop_type": "Heel Drop Type",
        "is_no": "IS No",
        "type_optional": "Type Optional",
        "factory_code": "Factory Code",
        "factory": "Factory",
        "order_company": "Order Company",
        "color": "Color",
        "po_remark": "PO Remark",
    }

    pairs = []
    for field, display in fields.items():
        if _collapse_spaces(display):
            pairs.append((labels.get(field, field), display))
    return pairs


def _should_use_table_entries(kv_score, kv_strong, table_entries):
    if not table_entries:
        return False

    best_table_score = max(entry.get("score", 0) for entry in table_entries)
    best_table_strong = max(entry.get("strong", 0) for entry in table_entries)

    if len(table_entries) > 1 and best_table_strong > 0:
        return True
    if kv_score <= 0 and best_table_score > 0:
        return True
    if kv_strong <= 0 and best_table_strong > 0:
        return True
    if best_table_score > kv_score and best_table_strong >= kv_strong:
        return True

    return False


def _build_table_entry_virtual_pages(page_name, parent_payload):
    table_entries = _extract_table_entry_groups(parent_payload.get("tables", []))
    kv_score, kv_strong = _anchor_score_from_kv_pairs(parent_payload.get("kv_pairs", []))

    if not _should_use_table_entries(kv_score, kv_strong, table_entries):
        return [], False

    base_kv_pairs = []
    row_scoped_fields = {
        "customer_po_no",
        "ordered_item",
        "item_number",
        "ad_part_number",
        "season_code",
        "size_matrix",
        "garment_style",
        "country_of_origin",
        "coo_french",
        "inseam_style",
        "fit_modifier",
        "ordered_quantity",
    }

    for raw_key, raw_value in parent_payload.get("kv_pairs", []):
        canonical = _canonical_field_for_key(raw_key, raw_value)
        if canonical in row_scoped_fields:
            continue
        base_kv_pairs.append((raw_key, raw_value))

    if len(table_entries) == 1:
        return [(
            page_name,
            {
                "kv_pairs": base_kv_pairs + _entry_kv_pairs(table_entries[0]["fields"]),
                "tables": parent_payload.get("tables", []),
                "comparison_template": parent_payload.get("comparison_template", ""),
            },
        )], False

    virtual_pages = []
    for idx, entry in enumerate(table_entries, start=1):
        virtual_pages.append((
            f"{page_name}_entry_{idx}",
            {
                "kv_pairs": base_kv_pairs + _entry_kv_pairs(entry["fields"]),
                "tables": [entry["rows"]],
                "comparison_template": parent_payload.get("comparison_template", ""),
            },
        ))

    return virtual_pages, True


def _native_excel_order_table_rows(table):
    if not isinstance(table, list):
        return []

    # Fields that are only filled on the first size-row of each PO group
    # and should be carried forward (forward-filled) to continuation rows.
    _FORWARD_FILL_FIELDS = {
        "customer_po_no",
        "ordered_item",
        "item_number",
        "size_matrix",
        "inseam_style",
        "season_code",
        "garment_style",
        "country_of_origin",
        "coo_french",
        "fit_modifier",
        "color",
    }

    rows = []
    last_header_fields = {}  # carries forward header values across continuation rows

    for row in table:
        if not isinstance(row, dict):
            continue

        fields = _extract_table_row_fields(row)

        # Update the forward-fill cache with any non-empty header fields seen
        for field in _FORWARD_FILL_FIELDS:
            if _collapse_spaces(fields.get(field, "")):
                last_header_fields[field] = fields[field]

        # If this row has a size and quantity but is missing the PO/item
        # (i.e. it is a continuation row), inject the cached header values.
        if (
            fields.get("size")
            and fields.get("ordered_quantity")
            and not fields.get("customer_po_no")
            and last_header_fields.get("customer_po_no")
        ):
            for field, value in last_header_fields.items():
                fields.setdefault(field, value)

        if not fields.get("customer_po_no"):
            continue
        if not fields.get("size") or not fields.get("ordered_quantity"):
            continue
        if not fields.get("ordered_item"):
            continue
        rows.append((row, fields))

    return rows


def _build_native_excel_order_virtual_pages(page_name, parent_payload, candidate_tables):
    grouped = {}
    order = []

    for table in candidate_tables:
        for row, fields in _native_excel_order_table_rows(table):
            po_norm = _normalize_field_value("customer_po_no", fields.get("customer_po_no", ""))
            if not po_norm:
                continue

            if po_norm not in grouped:
                grouped[po_norm] = {
                    "fields": {},
                    "rows": [],
                    "row_sigs": set(),
                    "qty_total": 0,
                }
                order.append(po_norm)

            group = grouped[po_norm]
            row_sig = tuple((str(k), _collapse_spaces(v)) for k, v in row.items())
            if row_sig in group["row_sigs"]:
                continue
            group["row_sigs"].add(row_sig)
            group["rows"].append(row)

            for field, display in fields.items():
                if field in {"size", "ordered_quantity"}:
                    continue
                if not _collapse_spaces(display):
                    continue
                if field in {"po_remark"}:
                    existing = group["fields"].get(field, "")
                    values = [
                        value.strip()
                        for value in existing.split(" | ")
                        if value.strip()
                    ] if existing else []
                    if display not in values:
                        values.append(display)
                    group["fields"][field] = " | ".join(values)
                    continue
                group["fields"].setdefault(field, display)

            qty_norm = _normalize_field_value("ordered_quantity", fields.get("ordered_quantity", ""))
            if qty_norm.isdigit():
                group["qty_total"] += int(qty_norm)

    if not grouped:
        return []

    virtual_pages = []
    for idx, po_norm in enumerate(order, start=1):
        group = grouped[po_norm]
        fields = dict(group["fields"])
        if group["qty_total"] > 0:
            fields["ordered_quantity"] = str(group["qty_total"])

        kv_pairs = _entry_kv_pairs(fields)
        if not kv_pairs:
            continue

        virtual_pages.append((
            f"{page_name}_po_{idx}",
            {
                "kv_pairs": kv_pairs,
                "tables": [group["rows"]],
                "comparison_template": "native_excel_order_grid",
            },
        ))

    return virtual_pages


def _ordered_row_items(row):
    items = list(row.items())
    if not items:
        return items

    parsed = []
    for key, value in items:
        match = _EXCEL_COL_KEY_RE.match(str(key).strip())
        if not match:
            return items
        parsed.append((int(match.group(1)), key, value))

    parsed.sort(key=lambda item: item[0])
    return [(key, value) for _, key, value in parsed]


def _excel_template_field_from_header(text):
    key_norm = _normalize_key_text(text)
    if not key_norm:
        return None

    if "heel drop type" in key_norm:
        return "heel_drop_type"
    if "factory code" in key_norm:
        return "factory_code"
    if key_norm in {"is", "is no", "is number"} or key_norm.startswith("is no"):
        return "is_no"
    if "type optional" in key_norm or key_norm == "type":
        return "type_optional"
    if "quantity ordered" in key_norm or (key_norm == "quantity" or ("quantity" in key_norm and "ordered" in key_norm)):
        return "ordered_quantity"

    return None


def _matched_excel_template_name(fields):
    field_set = set(fields)
    if {"heel_drop_type", "ordered_quantity"} <= field_set:
        return "heel_drop"
    if {"is_no", "factory_code", "ordered_quantity"} <= field_set:
        return "bis"
    return ""


def _detect_excel_template_table(table):
    if not isinstance(table, list):
        return None

    for row in table:
        if not isinstance(row, dict):
            continue

        key_map = {}
        for raw_key, _ in _ordered_row_items(row):
            field = _excel_template_field_from_header(raw_key)
            if field:
                key_map[raw_key] = field

        template_name = _matched_excel_template_name(key_map.values())
        if template_name:
            return {
                "template": template_name,
                "column_map": key_map,
                "data_rows": table,
            }

    for row_idx, row in enumerate(table):
        if not isinstance(row, dict):
            continue

        header_map = {}
        for col_key, cell_value in _ordered_row_items(row):
            field = _excel_template_field_from_header(cell_value)
            if field:
                header_map[col_key] = field

        template_name = _matched_excel_template_name(header_map.values())
        if template_name:
            return {
                "template": template_name,
                "column_map": header_map,
                "data_rows": table[row_idx + 1:],
            }

    return None


def _extract_excel_template_row(column_map, data_row):
    extracted = {}
    for col_key, field in column_map.items():
        display = _collapse_spaces(data_row.get(col_key, ""))
        if not display or display.lower() in _ROW_VALUE_SKIP_TOKENS:
            continue
        if field == "ordered_quantity":
            normalized_qty = _normalize_field_value(field, display)
            if not normalized_qty:
                continue
            display = normalized_qty
        extracted[field] = display
    return extracted


def _extract_excel_template_rows(tables):
    best_match = None

    for table in tables:
        detected = _detect_excel_template_table(table)
        if not detected:
            continue

        template_name = detected["template"]
        column_map = detected["column_map"]
        rows = []

        for data_row in detected["data_rows"]:
            if not isinstance(data_row, dict):
                continue

            extracted = _extract_excel_template_row(column_map, data_row)
            if not extracted.get("ordered_quantity", ""):
                continue

            if template_name == "heel_drop":
                if not extracted.get("heel_drop_type", ""):
                    continue
            else:
                if not extracted.get("is_no", ""):
                    continue
                if not extracted.get("factory_code", ""):
                    continue
                extracted.setdefault("type_optional", "")

            rows.append(extracted)

        if rows and (best_match is None or len(rows) > len(best_match["rows"])):
            best_match = {
                "template": template_name,
                "rows": rows,
            }

    return best_match


def _parse_item_code_fields(text):
    raw = _collapse_spaces(text)
    if "item code" not in raw.lower():
        return {}

    candidate = raw.split(":", 1)[1] if ":" in raw else raw
    candidate = _collapse_spaces(candidate).strip(" _-:")
    if not candidate:
        return {}

    fields = {}
    item_match = _ITEM_NUMBER_RE.search(candidate)
    if item_match:
        item_number = _collapse_spaces(item_match.group(1)).upper()
        if item_number:
            fields["item_number"] = item_number
        return fields

    fields["ordered_item"] = candidate
    return fields


def _extract_excel_item_code_fields(parent_kv_pairs, tables):
    derived = {}

    for raw_key, raw_value in parent_kv_pairs:
        canonical = _canonical_field_for_key(raw_key, raw_value)
        if canonical not in {"ordered_item", "item_number"}:
            continue
        display = _collapse_spaces(raw_value)
        if display and canonical not in derived:
            derived[canonical] = display

    def capture(text):
        parsed = _parse_item_code_fields(text)
        for field, value in parsed.items():
            if value and field not in derived:
                derived[field] = value

    for table in tables:
        if not isinstance(table, list):
            continue
        for row in table:
            if not isinstance(row, dict):
                continue
            for raw_key, raw_value in _ordered_row_items(row):
                capture(raw_key)
                capture(raw_value)

    return derived


def _excel_template_table_row(template_name, row_values):
    if template_name == "heel_drop":
        return {
            "Heel Drop Type": row_values.get("heel_drop_type", ""),
            "Ordered Quantity": row_values.get("ordered_quantity", ""),
        }

    return {
        "IS No": row_values.get("is_no", ""),
        "Type Optional": row_values.get("type_optional", ""),
        "Factory Code": row_values.get("factory_code", ""),
        "Ordered Quantity": row_values.get("ordered_quantity", ""),
    }


def _build_excel_template_virtual_pages(page_name, parent_payload, template_tables):
    detected = _extract_excel_template_rows(template_tables)
    if not detected:
        return []

    parent_kv_pairs = list(parent_payload.get("kv_pairs", []))
    derived_fields = _extract_excel_item_code_fields(parent_kv_pairs, template_tables)
    row_scoped_fields = {
        "ordered_quantity",
        "total_quantity",
        "line_number",
        "heel_drop_type",
        "is_no",
        "type_optional",
        "factory_code",
    }

    base_kv_pairs = []
    existing_fields = set()
    for raw_key, raw_value in parent_kv_pairs:
        canonical = _canonical_field_for_key(raw_key, raw_value)
        if canonical in row_scoped_fields:
            continue
        base_kv_pairs.append((raw_key, raw_value))
        if canonical:
            existing_fields.add(canonical)

    if derived_fields.get("ordered_item") and "ordered_item" not in existing_fields:
        base_kv_pairs.append(("Item code", derived_fields["ordered_item"]))
    if derived_fields.get("item_number") and "item_number" not in existing_fields:
        base_kv_pairs.append(("Item Number", derived_fields["item_number"]))

    template_key_labels = {
        "heel_drop_type": "Heel Drop Type",
        "is_no": "IS No",
        "type_optional": "Type Optional",
        "factory_code": "Factory Code",
        "ordered_quantity": "Ordered Quantity",
    }

    virtual_pages = []
    for row_index, row_values in enumerate(detected["rows"], start=1):
        kv_pairs = list(base_kv_pairs)
        if detected["template"] in {"bis", "heel_drop"} and not row_values.get("line_number"):
            kv_pairs.append(("Line Number", f"{row_index}.1"))
        for field in ("heel_drop_type", "is_no", "type_optional", "factory_code", "ordered_quantity"):
            display = _collapse_spaces(row_values.get(field, ""))
            if not display:
                continue
            kv_pairs.append((template_key_labels[field], display))

        virtual_pages.append((
            f"{page_name}_row_{row_index}",
            {
                "kv_pairs": kv_pairs,
                "tables": [[_excel_template_table_row(detected["template"], row_values)]],
                "comparison_template": detected["template"],
            },
        ))

    return virtual_pages


def _build_pages(doc_data, source_type=None):
    source_type_norm = _collapse_spaces(source_type).lower()
    is_excel_source = source_type_norm == "excel"
    raw_pages = {}
    suppressed_base_pages = set()   # ← ADD THIS LINE

    def ensure_page(page_name):
        key = _normalize_page_name(page_name)
        if key not in raw_pages:
            raw_pages[key] = {"kv_pairs": [], "tables": [], "supplemental_tables": []}
        return raw_pages[key]

    page_wise = doc_data.get("page_wise")
    if isinstance(page_wise, dict):
        for page_name, page_payload in page_wise.items():
            bucket = ensure_page(page_name)
            if isinstance(page_payload, dict):
                bucket["kv_pairs"].extend(_pairs_from_unknown_object(page_payload.get("header_information")))
                bucket["kv_pairs"].extend(_pairs_from_unknown_object(page_payload.get("other_information")))
                bucket["tables"].extend(_normalize_table_payload(page_payload.get("tables")))

    pdf_kv_pairs = doc_data.get("pdf_kv_pairs")
    if isinstance(pdf_kv_pairs, dict):
        for page_name, payload in pdf_kv_pairs.items():
            bucket = ensure_page(page_name)
            bucket["kv_pairs"].extend(_pairs_from_unknown_object(payload))

    for table_key in ("tables_json", "pdf_tables"):
        page_tables = doc_data.get(table_key)
        if isinstance(page_tables, dict):
            for page_name, payload in page_tables.items():
                normalized = _normalize_table_payload(payload)

                print(f"\n[TABLE SPLIT] key={table_key} page={page_name} total_tables={len(normalized)}")
                for ti, t in enumerate(normalized):
                    has_data = _table_has_data(t)
                    total_rows = len(t) if isinstance(t, list) else 0
                    print(f"  table[{ti}]: rows={total_rows} has_data={has_data}")

                data_tables = [t for t in normalized if t and _table_has_split_worthy_data(t)]
                print(f"   data_tables kept: {len(data_tables)}")

                if len(data_tables) > 1:
                    print(f"   SPLITTING into {len(data_tables)} virtual pages")
                    for idx, table in enumerate(data_tables):
                        vpage = f"{page_name}_table_{idx + 1}"
                        print(f"     virtual page: {vpage}")
                        bucket = ensure_page(vpage)
                        bucket["tables"].append(table)

                        print(f"     TABLE ROWS SAMPLE for {vpage}:")
                        for ri, row in enumerate(table):
                            if not isinstance(row, dict):
                                continue
                            print(f"      row[{ri}]: {dict(list(row.items()))}")

                        parent_bucket = raw_pages.get(_normalize_page_name(page_name), {})
                        for raw_key, raw_value in parent_bucket.get("kv_pairs", []):
                            canon = _canonical_field_for_key(raw_key, raw_value)
                            if canon == "ordered_quantity":
                                continue
                            bucket["kv_pairs"].append((raw_key, raw_value))

                        VALID_SIZES = {"XS", "S", "M", "L", "XL", "XXL", "XXS", "2XL", "3XL"}
                        table_total = None

                        for row in table:
                            if not isinstance(row, dict):
                                continue
                            vals = list(row.values())
                            if any("total" in str(v).lower() for v in vals):
                                for v in vals:
                                    v_str = str(v).strip().replace(",", "")
                                    try:
                                        qty = int(float(v_str))
                                        if qty > 0:
                                            table_total = str(qty)
                                            break
                                    except Exception:
                                        pass
                                if table_total:
                                    break

                        if not table_total:
                            summed = 0
                            counted_sizes = set()
                            for row in table:
                                if not isinstance(row, dict):
                                    continue
                                size_found = None
                                for k, v in row.items():
                                    if "size" in str(k).lower() and "matrix" not in str(k).lower():
                                        m = re.search(r'\b(XS|S|M|L|XL|XXL|XXS|2XL|3XL)\b', str(v).upper())
                                        if m:
                                            size_found = m.group(1)
                                    if str(v).strip().upper() in VALID_SIZES:
                                        size_found = str(v).strip().upper()

                                if not size_found or size_found in counted_sizes:
                                    continue

                                for k, v in row.items():
                                    k_lower = str(k).lower()
                                    if "entered" in k_lower or ("qty" in k_lower and "ordered" not in k_lower):
                                        try:
                                            qty = int(float(str(v).replace(",", "").strip()))
                                            if qty > 0:
                                                summed += qty
                                                counted_sizes.add(size_found)
                                                break
                                        except Exception:
                                            pass

                            if summed > 0:
                                table_total = str(summed)

                        if table_total:
                            bucket["kv_pairs"].append(("ordered_quantity", table_total))
                            print(f"     injected total={table_total} as ordered_quantity")

                    # ── FIX: suppress base page when virtual pages were created ──
                    # Base page is now superseded by its virtual children.
                    # Remove it so it doesn't compete as a 3rd B-side candidate.
                    base_key = _normalize_page_name(page_name)
                    if base_key in raw_pages and not raw_pages[base_key].get("tables"):
                        suppressed_base_pages.add(base_key)
                    # ── END FIX ──

                else:
                    bucket = ensure_page(page_name)
                    existing_sigs = {
                        tuple(
                            tuple(sorted(row.items())) if isinstance(row, dict) else str(row)
                            for row in t
                        )
                        for t in bucket["tables"]
                    }
                    for table in normalized:
                        if not isinstance(table, list):
                            bucket["tables"].append(table)
                            continue
                        sig = tuple(
                            tuple(sorted(row.items())) if isinstance(row, dict) else str(row)
                            for row in table
                        )
                        if sig not in existing_sigs:
                            bucket["tables"].append(table)
                            existing_sigs.add(sig)

    if not is_excel_source:
        excel_tables = doc_data.get("excel_tables")
        if isinstance(excel_tables, dict):
            for page_name, payload in excel_tables.items():
                normalized = _normalize_table_payload(payload)
                if not normalized:
                    continue
                bucket = ensure_page(page_name)
                bucket["supplemental_tables"].extend(normalized)

    suppressed_excel_pages = set()
    if is_excel_source and raw_pages:
        excel_tables = doc_data.get("excel_tables")
        original_page_names = list(raw_pages.keys())

        for page_name in original_page_names:
            parent_payload = raw_pages.get(page_name, {"kv_pairs": [], "tables": []})
            candidate_tables = []

            if isinstance(excel_tables, dict):
                excel_payload = excel_tables.get(page_name)
                candidate_tables = _normalize_table_payload(excel_payload)

            if not candidate_tables:
                candidate_tables = list(parent_payload.get("tables", []))

            virtual_pages = _build_native_excel_order_virtual_pages(page_name, parent_payload, candidate_tables)
            if virtual_pages:
                suppressed_excel_pages.add(page_name)
                for virtual_page_name, virtual_payload in virtual_pages:
                    raw_pages[virtual_page_name] = virtual_payload
                continue

            virtual_pages = _build_excel_template_virtual_pages(page_name, parent_payload, candidate_tables)
            if not virtual_pages:
                if candidate_tables and not parent_payload.get("tables"):
                    parent_payload["tables"] = list(candidate_tables)
                continue

            suppressed_excel_pages.add(page_name)
            for virtual_page_name, virtual_payload in virtual_pages:
                raw_pages[virtual_page_name] = virtual_payload

    suppressed_table_entry_pages = set()
    if raw_pages:
        original_page_names = list(raw_pages.keys())
        for page_name in original_page_names:
            if page_name in suppressed_excel_pages:
                continue

            parent_payload = raw_pages.get(page_name, {"kv_pairs": [], "tables": []})
            if _collapse_spaces(parent_payload.get("comparison_template", "")).lower() == "native_excel_order_grid":
                continue

            virtual_pages, suppress_parent = _build_table_entry_virtual_pages(page_name, parent_payload)
            if not virtual_pages:
                continue

            if suppress_parent:
                suppressed_table_entry_pages.add(page_name)

            for virtual_page_name, virtual_payload in virtual_pages:
                raw_pages[virtual_page_name] = virtual_payload

    if not raw_pages:
        bucket = ensure_page("page_1")
        for key, value in doc_data.items():
            if key in SKIP_TOP_LEVEL_KEYS:
                continue
            bucket["kv_pairs"].extend(_pairs_from_unknown_object(value))
        if "table_data" in doc_data:
            bucket["tables"].extend(_normalize_table_payload(doc_data.get("table_data")))

    pages = []
    for page_name, payload in raw_pages.items():
        if page_name in suppressed_excel_pages or page_name in suppressed_table_entry_pages or page_name in suppressed_base_pages:
            continue

        kv_display = {}
        kv_normalized = {}
        kv_raw_keys = {}
        anchor_values = defaultdict(set)

        # PHASE 1: raw KV pairs
        for raw_key, raw_value in payload["kv_pairs"]:
            if _is_minimum_order_quantity_key(_normalize_key_text(raw_key)):
                continue

            canonical = _canonical_field_for_key(raw_key, raw_value)
            if canonical is None:
                canonical = _normalize_key_text(raw_key).replace(" ", "_")

            display_value = _collapse_spaces(raw_value)

            if _is_placeholder_value(display_value):
                continue

            normalized_value = (
                _normalize_field_value(canonical, display_value)
                if canonical in FIELD_LABELS
                else display_value.lower()
            )
            if not normalized_value:
                continue

            priority_value_valid = True
            if canonical in PRIORITY_FIELDS_SET:
                priority_value_valid = _is_valid_priority_value(canonical, normalized_value)
                if not priority_value_valid and canonical not in _DISPLAY_PRESERVE_FIELDS:
                    continue

            if canonical not in kv_display:
                kv_display[canonical] = display_value
                kv_normalized[canonical] = normalized_value
                kv_raw_keys[canonical] = _collapse_spaces(raw_key)
            elif canonical == "style":
                old_val = kv_display.get("style", "").lower()
                new_val = display_value.lower()
                if "inseam" in old_val:
                    kv_display["style"] = display_value
                    kv_normalized["style"] = normalized_value
                elif "newfit" in new_val or "oldfit" in new_val:
                    kv_display["style"] = display_value
                    kv_normalized["style"] = normalized_value

            if canonical in ANCHOR_WEIGHTS:
                if canonical in PRIORITY_FIELDS_SET and not priority_value_valid:
                    continue
                if canonical == "customer_po_no":
                    if not _is_valid_priority_value("customer_po_no", normalized_value):
                        continue
                if canonical == "order_number":
                    if not normalized_value.isdigit():
                        continue
                if canonical == "line_number":
                    if "." not in normalized_value:
                        continue
                anchor_values[canonical].add(normalized_value)


        # PHASE 1.5: promote total_quantity → ordered_quantity
        if "total_quantity" in kv_display:
            total_val  = kv_display.pop("total_quantity")
            total_norm = kv_normalized.pop("total_quantity", "")
            total_raw  = kv_raw_keys.pop("total_quantity", "")
            oq_norm  = kv_normalized.get("ordered_quantity", "")
            oq_valid = _is_valid_priority_value("ordered_quantity", oq_norm)
            if "ordered_quantity" not in kv_display or not oq_valid:
                kv_display["ordered_quantity"]    = total_val
                kv_normalized["ordered_quantity"] = total_norm
                kv_raw_keys["ordered_quantity"]   = total_raw
        # ── FIX: extract size_matrix from SIZE PALLETS KV line (Nike AD PDF only) ──
        if "size_matrix" not in kv_display:
            sm_candidates = []
            for raw_key, raw_value in payload["kv_pairs"]:
                key_norm = _normalize_key_text(raw_key)
                if "size" not in key_norm:
                    continue
                val_text = _collapse_spaces(raw_value)
                # Handles "95245S/M", "9687S", "476192 1SIZE"
                sm_match = re.match(
                    r"^(\d{3,})\s*(?:1SIZE|XXS|XS|S/M|M/L|L/XL|S|M|L|XL|XXL|XXXL|MTT|[2-5]XL)",
                    val_text,
                    re.IGNORECASE,
                )
                if sm_match:
                    sm_candidates.append(sm_match.group(1))
                    continue
                # Handles "4761921" = "476192" + "1" from "1SIZE" concatenated
                sm_match2 = re.match(r"^(\d{4,})1$", val_text)
                if sm_match2:
                    sm_candidates.append(sm_match2.group(1))
            if sm_candidates:
                sm_val = max(set(sm_candidates), key=sm_candidates.count)
                kv_display["size_matrix"] = sm_val
                kv_normalized["size_matrix"] = sm_val
                anchor_values["size_matrix"].add(sm_val)
        # ── END FIX ──
        
        # PHASE 2: table meta OVERWRITES priority fields
        meta_display, meta_norm = _extract_table_meta_map(payload["tables"])

        META_TO_CANONICAL = {
            "season_code":       "season_code",
            "garment_style":     "garment_style",
            "size_matrix":       "size_matrix",
            "category_logo":     "category_logo",
            "fit_system_logo":   "fit_system_logo",
            "silhouette_optional": "silhouette_optional",
            "fit_modifier":      "fit_modifier",
            "inseam_style":      "inseam_style",
            "country_of_origin": "country_of_origin",
            "coo_french":        "coo_french",
        }
        for meta_key, canonical in META_TO_CANONICAL.items():
            display_value = meta_display.get(meta_key, "")
            if not display_value:
                continue
            norm_kv = _normalize_field_value(canonical, display_value)
            if not norm_kv:
                continue
            kv_display[canonical] = display_value
            kv_normalized[canonical] = norm_kv
            if canonical in ANCHOR_WEIGHTS:
                anchor_values[canonical].add(norm_kv)

        # PHASE 3: backfill item identifiers from table rows when header KV misses them.
        for field in ("ordered_item", "item_number"):
            if field in kv_display:
                continue

            found_item = False
            for table in payload["tables"]:
                if not isinstance(table, list) or found_item:
                    break
                for row in table:
                    if not isinstance(row, dict):
                        continue
                    for raw_key, raw_value in row.items():
                        canonical = _canonical_field_for_key(raw_key, raw_value)
                        if canonical != field:
                            continue
                        display = _collapse_spaces(raw_value)
                        if not display or _is_placeholder_value(display):
                            continue
                        if display.lower() in _ROW_VALUE_SKIP_TOKENS:
                            continue

                        normalized = _normalize_field_value(field, display)
                        if not normalized:
                            continue

                        priority_value_valid = True
                        if field in PRIORITY_FIELDS_SET:
                            priority_value_valid = _is_valid_priority_value(field, normalized)
                            if not priority_value_valid and field not in _DISPLAY_PRESERVE_FIELDS:
                                continue

                        kv_display[field] = display
                        kv_normalized[field] = normalized
                        kv_raw_keys[field] = _collapse_spaces(raw_key)
                        if field in ANCHOR_WEIGHTS and priority_value_valid:
                            anchor_values[field].add(normalized)
                        found_item = True
                        break
                    if found_item:
                        break

        pages.append({
            "page": page_name,
            "kv_display": kv_display,
            "kv_normalized": kv_normalized,
            "kv_raw_keys": kv_raw_keys,
            "kv_pairs": payload["kv_pairs"],
            "anchor_values": anchor_values,
            "tables": payload["tables"],
            "supplemental_tables": payload.get("supplemental_tables", []),
            "source_type": source_type_norm,
            "comparison_template": payload.get("comparison_template", ""),
        })

    pages.sort(key=lambda p: _page_sort_key(p["page"]))
    return pages


def _merge_continuation_pages(pages):
    merged = []
    i = 0

    while i < len(pages):
        current = pages[i]
        current_line = current["kv_normalized"].get("line_number", "")
        merged_tables = list(current["tables"])
        merged_supplemental_tables = list(current.get("supplemental_tables", []))
        merged_kv_display = dict(current.get("kv_display", {}))
        merged_kv_normalized = dict(current.get("kv_normalized", {}))
        merged_kv_raw_keys = dict(current.get("kv_raw_keys", {}))
        merged_anchor_values = defaultdict(set)
        for field, values in current.get("anchor_values", {}).items():
            merged_anchor_values[field].update(values)
        used_pages = [current["page"]]
        j = i + 1

        while j < len(pages):
            next_page = pages[j]
            next_line = next_page["kv_normalized"].get("line_number", "")

            if current_line and next_line and current_line == next_line:
                print(f"MERGING: {current['page']} + {next_page['page']}")

                merged_tables.extend(next_page["tables"])
                merged_supplemental_tables.extend(next_page.get("supplemental_tables", []))
                for field, display_value in next_page.get("kv_display", {}).items():
                    if field in merged_kv_display:
                        continue
                    if not _collapse_spaces(display_value):
                        continue
                    merged_kv_display[field] = display_value
                    normalized_value = next_page.get("kv_normalized", {}).get(field, "")
                    if normalized_value:
                        merged_kv_normalized[field] = normalized_value
                    raw_key = next_page.get("kv_raw_keys", {}).get(field, "")
                    if raw_key:
                        merged_kv_raw_keys[field] = raw_key

                for field, values in next_page.get("anchor_values", {}).items():
                    merged_anchor_values[field].update(values)
                used_pages.append(next_page["page"])
                j += 1
            else:
                break

        merged.append({
            **current,
            "page": ", ".join(used_pages),
            "tables": merged_tables,
            "supplemental_tables": merged_supplemental_tables,
            "kv_display": merged_kv_display,
            "kv_normalized": merged_kv_normalized,
            "kv_raw_keys": merged_kv_raw_keys,
            "anchor_values": merged_anchor_values,
            "merged_pages": used_pages
        })

        i = j

    return merged