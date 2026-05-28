import re
from collections import Counter, defaultdict

from .field_rules import (
    SPLIT_PLUGIN_VALID_SIZES, SPLIT_PLUGIN_SIZE_RANK,
    SPLIT_PLUGIN_ORDER_HEADERS,
)
from .utils import (
    _collapse_spaces, _page_sort_key, _display_status,
    _summary_for_status, _merge_summary, _empty_summary,
    _iter_table_rows,
)
from .field_rules import _normalize_key_text, _normalize_split_plugin_order_value
from .comparator import _compare_kv, _extract_size_token, _extract_qty_value
from .page_mapper import _build_pair_signal


def _empty_split_plugin_page(page_name):
    return {
        "page": page_name,
        "kv_display": {},
        "kv_normalized": {},
        "kv_raw_keys": {},
        "anchor_values": defaultdict(set),
        "tables": [],
        "merged_pages": [],
        "split_plugin_profile": {},
    }


def _split_plugin_size_sort_key(size):
    normalized = _collapse_spaces(size).upper()
    return (SPLIT_PLUGIN_SIZE_RANK.get(normalized, 999), normalized)


def _row_has_total_marker(row):
    if not isinstance(row, dict):
        return False
    line_marker = _collapse_spaces(row.get("Line #", ""))
    if "total" in line_marker.lower():
        return True
    return any("total" in _collapse_spaces(value).lower() for value in row.values())


def _table_looks_like_split_plugin_order_table(table):
    if not isinstance(table, list):
        return False

    for row in table:
        if not isinstance(row, dict):
            continue

        keys = {_normalize_key_text(key) for key in row.keys()}
        advanced_header_count = sum(
            1 for key in keys
            if key in {
                "ce ukca mark", "style material", "style material#",
                "season and date", "upc a ean 13", "utah sterilization permit no",
            }
        )
        if (
            any(key in {"line", "line number", "line #", "line no"} for key in keys)
            and "size" in keys
            and any("quantity" in key or "qty" in key for key in keys)
            and any(key in {"part number", "item number", "color code", "upc a ean 13"} for key in keys)
            and advanced_header_count >= 2
        ):
            return True

    return False


def _table_looks_like_basic_split_plugin_order_table(table):
    if not isinstance(table, list):
        return False

    for row in table:
        if not isinstance(row, dict):
            continue

        keys = {_normalize_key_text(key) for key in row.keys()}
        if (
            any(key in {"line", "line number", "line #", "line no"} for key in keys)
            and "size" in keys
            and any("quantity" in key or "qty" in key for key in keys)
            and any(key in {"part number", "item number", "color code"} for key in keys)
        ):
            return True

    return False


def _table_looks_like_split_plugin_summary_table(table):
    if not isinstance(table, list):
        return False

    for row in table:
        if not isinstance(row, dict):
            continue

        keys = {_normalize_key_text(key) for key in row.keys()}
        if "seq" in keys and "size" in keys and any(
            key in {"entered qty", "ordered qty", "entered quantity", "ordered quantity"}
            for key in keys
        ):
            return True

    return False


def _page_looks_like_split_plugin_candidate(page):
    tables = page.get("tables", []) if isinstance(page, dict) else []
    has_rich_order_table = any(_table_looks_like_split_plugin_order_table(table) for table in tables)
    has_summary_table = any(_table_looks_like_split_plugin_summary_table(table) for table in tables)

    if has_rich_order_table:
        return True

    if not has_summary_table:
        return False

    merged_pages = page.get("merged_pages", [page.get("page", "")]) if isinstance(page, dict) else []
    if len(merged_pages) <= 1:
        return False

    if _split_plugin_kv_part_number(page.get("kv_display", {})):
        return True

    for _, row in _iter_table_rows(tables):
        if not isinstance(row, dict) or _row_has_total_marker(row):
            continue

        keys = {_normalize_key_text(key) for key in row.keys()}
        if (
            any(key in {"line", "line number", "line #", "line no"} for key in keys)
            and "size" in keys
            and any("quantity" in key or "qty" in key for key in keys)
            and any(key in {"part number", "item number", "color code"} for key in keys)
        ):
            return True

    return False


def _page_has_basic_split_plugin_order_table(page):
    tables = page.get("tables", []) if isinstance(page, dict) else []
    return any(_table_looks_like_basic_split_plugin_order_table(table) for table in tables)


def _extract_split_plugin_row_size(row):
    if not isinstance(row, dict):
        return ""

    for raw_key, raw_value in row.items():
        key_norm = _normalize_key_text(raw_key)
        if "size" not in key_norm:
            continue
        if "category" in key_norm or "matrix" in key_norm:
            continue

        raw_clean = _collapse_spaces(raw_value)
        if not raw_clean:
            continue

        # ── FIX: check for compound size value BEFORE token extraction ──
        # Compound values like "S ¿ P ¿ CH ¿ 27 ¿ 160/64A" must be
        # returned whole; checking after _extract_size_token() is too late
        # because a leading valid token (e.g. "S") would be returned first.
        if re.search(r'[¿–−—]', raw_clean) or len(raw_clean.split()) > 1:
            return raw_clean
        # ── END FIX ──

        token = _extract_size_token(raw_clean).upper()
        if token in SPLIT_PLUGIN_VALID_SIZES:
            return token

    return ""


def _extract_split_plugin_row_qty(row):
    if not isinstance(row, dict):
        return None

    preferred = []
    fallback = []

    for raw_key, raw_value in row.items():
        key_norm = _normalize_key_text(raw_key)
        qty = _extract_qty_value(raw_value)
        if qty is None:
            continue

        if "entered" in key_norm or "ordered" in key_norm:
            preferred.append(qty)
        elif "quantity" in key_norm or key_norm == "qty":
            fallback.append(qty)

    if preferred:
        return preferred[0]
    if fallback:
        return fallback[0]
    return None


def _extract_split_plugin_size_map(tables):
    size_map = {}

    for _, row in _iter_table_rows(tables):
        if not isinstance(row, dict) or _row_has_total_marker(row):
            continue

        size = _extract_split_plugin_row_size(row)
        qty = _extract_split_plugin_row_qty(row)
        if not size or qty is None:
            continue

        if size not in size_map:
            size_map[size] = qty

    return size_map


def _extract_split_plugin_total_qty(tables, kv_display=None):
    for _, row in _iter_table_rows(tables):
        if not isinstance(row, dict) or not _row_has_total_marker(row):
            continue

        for raw_value in row.values():
            qty = _extract_qty_value(raw_value)
            if qty is not None:
                return str(qty)

    display_total = _collapse_spaces((kv_display or {}).get("ordered_quantity", ""))
    if display_total:
        digits = re.sub(r"[^0-9]+", "", display_total)
        if digits:
            return digits

    size_map = _extract_split_plugin_size_map(tables)
    if size_map:
        return str(sum(size_map.values()))

    return ""


def _canonical_split_plugin_order_header(raw_key):
    key = _normalize_key_text(raw_key)
    if not key:
        return None

    if key in {"line", "line number", "line #", "line no"}:
        return "Line #"
    if key in {"part number", "item number"}:
        return "Part Number"
    if key in {"ce ukca mark", "ce ukca"}:
        return "CE & UKCA_Mark"
    if key in {"style material", "style material#", "style"}:
        return "Style/material#"
    if key in {"season and date", "season", "season code"}:
        return "Season and Date"
    if "utah sterilization permit" in key or "sterilization permit" in key:
        return "Utah Sterilization Permit No."
    if key == "color code":
        return "Color code"
    if key in {"upc a ean 13", "upc ean 13", "ean 13"}:
        return "UPC-A/EAN-13"
    if key == "size category":
        return "Size category"
    if key == "size":
        return "Size"
    if key in {"quantity", "qty", "entered qty", "ordered qty", "entered quantity", "ordered quantity"}:
        return "Quantity"

    return None


def _split_plugin_kv_part_number(kv_display=None):
    if not isinstance(kv_display, dict):
        return ""

    for field in ("item_number", "ad_part_number"):
        value = _collapse_spaces(kv_display.get(field, ""))
        if value:
            return value
    return ""


def _fill_split_plugin_order_row_from_kv(canonical_row, kv_display=None):
    if not isinstance(canonical_row, dict):
        return canonical_row

    kv_display = kv_display or {}
    kv_defaults = {
        "Style/material#": ("style", "style_or_material_number"),
        "Season and Date": ("season_code",),
        "Color code": ("color",),
        "CE & UKCA_Mark": ("nike_woven_ce_logo",),
    }

    if not _collapse_spaces(canonical_row.get("Part Number", "")):
        part_number = _split_plugin_kv_part_number(kv_display)
        if part_number:
            canonical_row["Part Number"] = part_number

    for header, fields in kv_defaults.items():
        if _collapse_spaces(canonical_row.get(header, "")):
            continue
        value = ""
        for field in fields:
            value = _collapse_spaces(kv_display.get(field, ""))
            if value:
                break
        if value:
            canonical_row[header] = value

    return canonical_row


def _split_plugin_detail_header(field_name):
    key = _normalize_key_text(field_name)
    if not key:
        return None

    if "style" in key and ("material" in key or "number" in key):
        return "Style/material#"
    if key in {"season", "season code"}:
        return "Season and Date"
    if key == "color code":
        return "Color code"
    if key == "size":
        return "Size"
    if "ce logo" in key or "ukca mark" in key:
        return "CE & UKCA_Mark"
    if "sterilization permit" in key:
        return "Utah Sterilization Permit No."
    if "upc" in key and "ean" in key:
        return "UPC-A/EAN-13"
    return None


def _extract_split_plugin_detail_rows_by_line(tables):
    details_by_line = defaultdict(dict)

    for _, row in _iter_table_rows(tables):
        if not isinstance(row, dict) or _row_has_total_marker(row):
            continue

        seq = ""
        field_name = ""
        value = ""
        fallback_value = ""

        for raw_key, raw_value in row.items():
            key_norm = _normalize_key_text(raw_key)
            cell_value = _collapse_spaces(raw_value)

            if key_norm == "seq" and cell_value.isdigit():
                seq = str(int(cell_value))
            elif "field name" in key_norm:
                field_name = cell_value
            elif "default value" in key_norm or "code value" in key_norm:
                if cell_value:
                    value = cell_value
            elif key_norm in {"value", "description"} and cell_value:
                fallback_value = cell_value

        if not seq or not field_name:
            continue

        header = _split_plugin_detail_header(field_name)
        if not header:
            continue

        value = value or fallback_value
        if not value:
            continue

        if header == "CE & UKCA_Mark":
            existing = _collapse_spaces(details_by_line[seq].get(header, ""))
            if existing and existing != value:
                details_by_line[seq][header] = f"{existing} {value}"
            elif not existing:
                details_by_line[seq][header] = value
            continue

        details_by_line[seq].setdefault(header, value)

    return details_by_line


def _merge_split_plugin_line_details(canonical_row, details_by_line):
    line_number = _collapse_spaces(canonical_row.get("Line #", ""))
    if not line_number.isdigit():
        return canonical_row

    details = details_by_line.get(str(int(line_number)), {})
    for header, value in details.items():
        if value and not _collapse_spaces(canonical_row.get(header, "")):
            canonical_row[header] = value
    return canonical_row


def _extract_split_plugin_summary_order_rows(tables, kv_display=None):
    rows = []
    used_line_numbers = set()
    details_by_line = _extract_split_plugin_detail_rows_by_line(tables)

    for table in tables:
        if not _table_looks_like_split_plugin_summary_table(table):
            continue

        for row in table:
            if not isinstance(row, dict) or _row_has_total_marker(row):
                continue

            qty = _extract_split_plugin_row_qty(row)
            if qty is None:
                continue
            size = _extract_split_plugin_row_size(row)

            line_number = ""
            for raw_key, raw_value in row.items():
                if _normalize_key_text(raw_key) == "seq":
                    seq = _collapse_spaces(raw_value)
                    if seq.isdigit():
                        line_number = str(int(seq))
                    break

            if not line_number:
                line_number = str(len(rows) + 1)
            while line_number in used_line_numbers:
                line_number = str(len(rows) + 1)
            used_line_numbers.add(line_number)

            canonical_row = {header: "" for header in SPLIT_PLUGIN_ORDER_HEADERS}
            canonical_row["Line #"] = line_number
            canonical_row["Size"] = size
            canonical_row["Quantity"] = str(qty)
            _merge_split_plugin_line_details(canonical_row, details_by_line)
            _fill_split_plugin_order_row_from_kv(canonical_row, kv_display)
            rows.append(canonical_row)

    return rows


def _extract_split_plugin_order_rows(tables, kv_display=None):
    row_map = {}
    details_by_line = _extract_split_plugin_detail_rows_by_line(tables)

    for table in tables:
        if not (
            _table_looks_like_split_plugin_order_table(table)
            or _table_looks_like_basic_split_plugin_order_table(table)
        ):
            continue

        for row in table:
            if not isinstance(row, dict) or _row_has_total_marker(row):
                continue

            canonical_row = {header: "" for header in SPLIT_PLUGIN_ORDER_HEADERS}
            for raw_key, raw_value in row.items():
                header = _canonical_split_plugin_order_header(raw_key)
                if not header:
                    continue
                canonical_row[header] = _collapse_spaces(raw_value)

            _fill_split_plugin_order_row_from_kv(canonical_row, kv_display)

            line_number = _collapse_spaces(canonical_row.get("Line #", ""))
            if not line_number.isdigit():
                continue

            line_number = str(int(line_number))
            canonical_row["Line #"] = line_number
            _merge_split_plugin_line_details(canonical_row, details_by_line)

            if line_number not in row_map:
                row_map[line_number] = canonical_row
                continue

            existing = row_map[line_number]
            for header in SPLIT_PLUGIN_ORDER_HEADERS:
                if not existing.get(header) and canonical_row.get(header):
                    existing[header] = canonical_row[header]

    for row in row_map.values():
        _merge_split_plugin_line_details(row, details_by_line)

    order_rows = [
        row_map[line]
        for line in sorted(
            row_map.keys(),
            key=lambda value: int(value) if str(value).isdigit() else 999999,
        )
    ]
    if order_rows:
        return order_rows

    return _extract_split_plugin_summary_order_rows(tables, kv_display=kv_display)


def _split_plugin_line_span_from_rows(order_rows):
    line_numbers = [
        int(_collapse_spaces(row.get("Line #", "")))
        for row in order_rows
        if _collapse_spaces(row.get("Line #", "")).isdigit()
    ]
    if not line_numbers:
        return None
    return (min(line_numbers), max(line_numbers))


def _collect_split_plugin_signal_values(tables, kv_display=None, order_rows=None):
    if order_rows is None:
        order_rows = _extract_split_plugin_order_rows(tables, kv_display=kv_display)
    part_numbers = set()
    style_materials = set()
    color_codes = set()

    for row in order_rows:
        part_number = _normalize_split_plugin_order_value("Part Number", row.get("Part Number", ""))
        style_material = _normalize_split_plugin_order_value("Style/material#", row.get("Style/material#", ""))
        color_code = _normalize_split_plugin_order_value("Color code", row.get("Color code", ""))

        if part_number:
            part_numbers.add(part_number)
        if style_material:
            style_materials.add(style_material)
        if color_code:
            color_codes.add(color_code)

    return {
        "part_numbers": part_numbers,
        "style_materials": style_materials,
        "color_codes": color_codes,
    }


def _build_split_plugin_profile(tables, kv_display=None):
    size_map = _extract_split_plugin_size_map(tables)
    order_rows = _extract_split_plugin_order_rows(tables, kv_display=kv_display)
    signal_values = _collect_split_plugin_signal_values(
        tables,
        kv_display=kv_display,
        order_rows=order_rows,
    )

    return {
        "size_map": size_map,
        "total_qty": _extract_split_plugin_total_qty(tables, kv_display=kv_display),
        "order_rows": order_rows,
        "part_numbers": signal_values["part_numbers"],
        "style_materials": signal_values["style_materials"],
        "color_codes": signal_values["color_codes"],
    }


def _merge_pages_for_split_plugin(pages_subset):
    if not pages_subset:
        return None

    merged_tables = []
    merged_kv_display = {}
    merged_kv_normalized = {}
    merged_anchor_values = defaultdict(set)
    merged_pages = []
    source_type = _collapse_spaces(pages_subset[0].get("source_type", ""))

    for page in pages_subset:
        merged_tables.extend(page.get("tables", []))

        for field, display_value in page.get("kv_display", {}).items():
            if field not in merged_kv_display and _collapse_spaces(display_value):
                merged_kv_display[field] = display_value

        for field, normalized_value in page.get("kv_normalized", {}).items():
            if field not in merged_kv_normalized and normalized_value:
                merged_kv_normalized[field] = normalized_value

        for field, values in page.get("anchor_values", {}).items():
            merged_anchor_values[field].update(values)

        merged_pages.extend(page.get("merged_pages", [page.get("page", "")]))

    merged_pages = [page for page in merged_pages if _collapse_spaces(page)]
    profile = _build_split_plugin_profile(merged_tables, kv_display=merged_kv_display)

    # ── FIX: backfill color_code from order table rows into kv_display ──
    if "color" not in merged_kv_display and "color_code" not in merged_kv_display:
        for row in profile.get("order_rows", []):
            color_val = _collapse_spaces(row.get("Color code", ""))
            if color_val:
                merged_kv_display["color"] = color_val
                merged_kv_normalized["color"] = re.sub(r"[^a-z0-9]+", "", color_val.lower())
                break
    # ── END FIX ──
    if not profile["order_rows"]:
        return None
    if not profile["size_map"] and not (
        profile.get("total_qty")
        and profile.get("part_numbers")
        and any(_table_looks_like_split_plugin_summary_table(table) for table in merged_tables)
    ):
        return None

    return {
        "page": ", ".join(merged_pages) or pages_subset[0].get("page", "page_1"),
        "tables": merged_tables,
        "kv_display": merged_kv_display,
        "kv_normalized": merged_kv_normalized,
        "anchor_values": merged_anchor_values,
        "source_type": source_type,
        "merged_pages": merged_pages or [pages_subset[0].get("page", "page_1")],
        "split_plugin_profile": profile,
    }


def _build_split_plugin_bundles(pages):
    candidate_pages = [page for page in pages if _page_looks_like_split_plugin_candidate(page)]
    if not candidate_pages:
        basic_pages = [page for page in pages if _page_has_basic_split_plugin_order_table(page)]
        if len(basic_pages) < 2:
            return []

        has_continuation = False
        previous_span = None
        for page in basic_pages:
            page_rows = _extract_split_plugin_order_rows(page.get("tables", []))
            page_span = _split_plugin_line_span_from_rows(page_rows)
            if previous_span and page_span and page_span[0] == previous_span[1] + 1:
                has_continuation = True
                break
            previous_span = page_span

        if not has_continuation:
            return []

        candidate_pages = basic_pages

    already_merged_pages = any(
        page.get("kv_normalized", {}).get("line_number")
        or len(page.get("merged_pages", [page.get("page", "")])) > 1
        for page in candidate_pages
    )

    if already_merged_pages:
        page_groups = [[page] for page in candidate_pages]
    else:
        page_groups = []
        current_group = []
        current_span = None

        for page in candidate_pages:
            page_rows = _extract_split_plugin_order_rows(page.get("tables", []))
            page_span = _split_plugin_line_span_from_rows(page_rows)
            if not page_rows or not page_span:
                if current_group:
                    page_groups.append(current_group)
                    current_group = []
                    current_span = None
                continue

            if not current_group:
                current_group = [page]
                current_span = page_span
                continue

            previous_max = current_span[1] if current_span else None
            next_min, next_max = page_span
            is_continuation = previous_max is not None and next_min == previous_max + 1

            if is_continuation:
                current_group.append(page)
                current_span = (current_span[0], max(previous_max, next_max))
            else:
                page_groups.append(current_group)
                current_group = [page]
                current_span = page_span

        if current_group:
            page_groups.append(current_group)

    bundles = []
    for group in page_groups:
        bundle = _merge_pages_for_split_plugin(group)
        if bundle is not None:
            bundles.append(bundle)

    return bundles

def _normalize_compound_size_key(size_str):
    """Normalize compound size strings for cross-document matching.
    Converts all separator variants (¿, –, −, -) to a canonical form."""
    return re.sub(r'\s*[¿–−—\-]\s*', '-', _collapse_spaces(size_str).upper())

def _score_split_plugin_bundle_pair(bundle_a, bundle_b):
    profile_a = bundle_a.get("split_plugin_profile", {})
    profile_b = bundle_b.get("split_plugin_profile", {})

    # NEW:
    size_map_a = profile_a.get("size_map", {})
    size_map_b = profile_b.get("size_map", {})
    has_size_maps = bool(size_map_a and size_map_b)

    # ── FIX: normalize compound size keys before matching ──
    norm_map_a = {_normalize_compound_size_key(k): (k, v) for k, v in size_map_a.items()}
    norm_map_b = {_normalize_compound_size_key(k): (k, v) for k, v in size_map_b.items()}
    shared_norm_keys = set(norm_map_a.keys()) & set(norm_map_b.keys())
    exact_matches = [norm_map_a[nk][0] for nk in shared_norm_keys
                     if norm_map_a[nk][1] == norm_map_b[nk][1]]
    qty_conflicts = [norm_map_a[nk][0] for nk in shared_norm_keys
                     if norm_map_a[nk][1] != norm_map_b[nk][1]]
    # ── END FIX ──

    total_a = _collapse_spaces(profile_a.get("total_qty", ""))
    total_b = _collapse_spaces(profile_b.get("total_qty", ""))
    total_match = bool(total_a and total_b and total_a == total_b)

    shared_parts = sorted(profile_a.get("part_numbers", set()) & profile_b.get("part_numbers", set()))
    shared_styles = sorted(profile_a.get("style_materials", set()) & profile_b.get("style_materials", set()))
    shared_colors = sorted(profile_a.get("color_codes", set()) & profile_b.get("color_codes", set()))

    score = 0
    score += len(exact_matches) * 12
    score -= len(qty_conflicts) * 6
    if has_size_maps:
        score -= abs(len(size_map_a) - len(size_map_b))
    if total_match:
        score += 8
    if shared_parts:
        score += 3
    if shared_styles:
        score += 5
    if shared_colors:
        score += 4

    if not exact_matches and not (total_match and shared_parts):
        return None
    if score <= 0:
        return None

    if exact_matches:
        denominator = max(len(size_map_a), len(size_map_b), 1)
        confidence = int(round((len(exact_matches) / denominator) * 100))
        if total_match:
            confidence = min(100, confidence + 10)
    else:
        confidence = 75

    signals = []
    if exact_matches:
        signals.append({
            "field": "size_quantity_map",
            "label": "Matching Sizes",
            "a_value": ", ".join(exact_matches),
            "b_value": ", ".join(exact_matches),
        })
    if total_match:
        signals.append({"field": "ordered_quantity", "label": "Total Quantity", "a_value": total_a, "b_value": total_b})
    if shared_styles:
        signals.append({"field": "style", "label": "Style/Material", "a_value": shared_styles[0], "b_value": shared_styles[0]})
    if shared_colors:
        signals.append({"field": "color_code", "label": "Color Code", "a_value": shared_colors[0], "b_value": shared_colors[0]})
    if shared_parts:
        signals.append({"field": "item_number", "label": "Part Number", "a_value": shared_parts[0], "b_value": shared_parts[0]})

    return {
        "score": score,
        "confidence": confidence,
        "matched_signals": signals,
        "exact_match_count": len(exact_matches),
    }


def _split_plugin_order_row_size_token(row):
    if not isinstance(row, dict):
        return ""
    return _extract_size_token(row.get("Size", "")).upper()


def _split_plugin_order_row_defaults(order_rows):
    defaults = {}
    tracked_headers = [
        "Part Number", "CE & UKCA_Mark", "Style/material#",
        "Season and Date", "Utah Sterilization Permit No.",
        "Color code", "Size category",
    ]

    for header in tracked_headers:
        values = [_collapse_spaces(row.get(header, "")) for row in order_rows if _collapse_spaces(row.get(header, ""))]
        if values:
            defaults[header] = Counter(values).most_common(1)[0][0]

    return defaults


def _expand_split_plugin_order_rows(profile, reference_profile=None):
    rows = [dict(row) for row in profile.get("order_rows", [])]
    if not rows:
        return rows

    size_map = profile.get("size_map", {})
    defaults = _split_plugin_order_row_defaults(rows)
    row_by_size = {}
    for row in rows:
        size_token = _split_plugin_order_row_size_token(row)
        if size_token and size_token not in row_by_size:
            row_by_size[size_token] = row

    reference_rows = (reference_profile or {}).get("order_rows", [])
    reference_by_size = {}
    for row in reference_rows:
        size_token = _split_plugin_order_row_size_token(row)
        if size_token and size_token not in reference_by_size:
            reference_by_size[size_token] = row

    for size_token, qty in size_map.items():
        normalized_token = _extract_size_token(size_token).upper() or size_token
        if normalized_token in row_by_size:
            existing_qty = _collapse_spaces(row_by_size[normalized_token].get("Quantity", ""))
            if not existing_qty:
                row_by_size[normalized_token]["Quantity"] = str(qty)
            continue

        synthesized = {header: "" for header in SPLIT_PLUGIN_ORDER_HEADERS}
        reference_row = reference_by_size.get(size_token, {})
        for header in SPLIT_PLUGIN_ORDER_HEADERS:
            synthesized[header] = _collapse_spaces(reference_row.get(header, ""))

        for header, value in defaults.items():
            if value:
                synthesized[header] = value

        synthesized["Quantity"] = str(qty)
        if not _collapse_spaces(synthesized.get("Size", "")):
            synthesized["Size"] = f"SIZE : {size_token}"
        if not _collapse_spaces(synthesized.get("Line #", "")):
            synthesized["Line #"] = str(len(rows) + 1)

        rows.append(synthesized)
        row_by_size[size_token] = synthesized

    rows.sort(
        key=lambda row: int(_collapse_spaces(row.get("Line #", "")))
        if _collapse_spaces(row.get("Line #", "")).isdigit()
        else 999999
    )
    return rows


def _compare_split_plugin_order_table(page_a, page_b):
    from .utils import _split_plugin_cell_status

    profile_a = page_a.get("split_plugin_profile", {})
    profile_b = page_b.get("split_plugin_profile", {})

    rows_a = _expand_split_plugin_order_rows(profile_a, reference_profile=profile_b)
    rows_b = _expand_split_plugin_order_rows(profile_b, reference_profile=profile_a)

    map_a = {row.get("Line #", ""): row for row in rows_a if _collapse_spaces(row.get("Line #", "")).isdigit()}
    map_b = {row.get("Line #", ""): row for row in rows_b if _collapse_spaces(row.get("Line #", "")).isdigit()}

    all_lines = sorted(
        set(map_a.keys()) | set(map_b.keys()),
        key=lambda value: int(value) if str(value).isdigit() else 999999,
    )

    order_rows = []
    matched_rows = 0
    different_rows = 0
    only_in_a_rows = 0
    only_in_b_rows = 0

    for line in all_lines:
        row_a = map_a.get(line)
        row_b = map_b.get(line)

        cells = []
        row_status_internal = "matched"

        if row_a and row_b:
            row_missing_side = None
            for header in SPLIT_PLUGIN_ORDER_HEADERS:
                a_value = _collapse_spaces(row_a.get(header, ""))
                b_value = _collapse_spaces(row_b.get(header, ""))
                a_norm = _normalize_split_plugin_order_value(header, a_value)
                b_norm = _normalize_split_plugin_order_value(header, b_value)
                cell_status = _split_plugin_cell_status(a_norm, b_norm)

                if cell_status == "different":
                    row_status_internal = "different"
                elif cell_status == "missing" and row_status_internal != "different":
                    missing_side = "missing_in_a" if not a_norm else "missing_in_b"
                    if row_missing_side and row_missing_side != missing_side:
                        row_status_internal = "different"
                    else:
                        row_status_internal = missing_side
                        row_missing_side = missing_side

                cells.append({
                    "header": header,
                    "a_value": a_value,
                    "b_value": b_value,
                    "display": a_value if a_norm == b_norm else "",
                    "status": cell_status,
                })

            if row_status_internal == "matched":
                matched_rows += 1
            else:
                different_rows += 1

        elif row_a:
            row_status_internal = "missing_in_b"
            only_in_a_rows += 1
            for header in SPLIT_PLUGIN_ORDER_HEADERS:
                cells.append({
                    "header": header,
                    "a_value": _collapse_spaces(row_a.get(header, "")),
                    "b_value": "",
                    "display": "",
                    "status": "missing",
                })
        else:
            row_status_internal = "missing_in_a"
            only_in_b_rows += 1
            for header in SPLIT_PLUGIN_ORDER_HEADERS:
                cells.append({
                    "header": header,
                    "a_value": "",
                    "b_value": _collapse_spaces(row_b.get(header, "")),
                    "display": "",
                    "status": "missing",
                })

        order_rows.append({
            "line_number": line,
            "cells": cells,
            "status": _display_status(row_status_internal),
        })

    if not map_a and not map_b:
        status_internal = "matched"
    elif map_a and not map_b:
        status_internal = "missing_in_b"
    elif map_b and not map_a:
        status_internal = "missing_in_a"
    elif different_rows:
        status_internal = "different"
    elif only_in_a_rows:
        status_internal = "missing_in_b"
    elif only_in_b_rows:
        status_internal = "missing_in_a"
    else:
        status_internal = "matched"

    row_summary = {
        "table_path": f"{page_a['page']} <-> {page_b['page']}",
        "status": _display_status(status_internal),
        "comparison_type": "semantic_order_table",
        "matched_rows": matched_rows,
        "different_rows": different_rows,
        "only_in_a_rows": only_in_a_rows,
        "only_in_b_rows": only_in_b_rows,
        "tables_in_a": len(page_a.get("tables", [])),
        "tables_in_b": len(page_b.get("tables", [])),
        "headers_in_a": SPLIT_PLUGIN_ORDER_HEADERS,
        "headers_in_b": SPLIT_PLUGIN_ORDER_HEADERS,
        "table_pages_used_a": page_a.get("merged_pages", [page_a.get("page", "")]),
        "table_pages_used_b": page_b.get("merged_pages", [page_b.get("page", "")]),
        "order_headers": SPLIT_PLUGIN_ORDER_HEADERS,
        "order_rows": order_rows,
    }

    summary = _summary_for_status(status_internal)
    return [row_summary], summary


def _compare_split_plugin_bundles(bundles_a, bundles_b):
    candidates = []

    for idx_a, bundle_a in enumerate(bundles_a):
        for idx_b, bundle_b in enumerate(bundles_b):
            scored = _score_split_plugin_bundle_pair(bundle_a, bundle_b)
            if not scored:
                continue
            candidates.append({"idx_a": idx_a, "idx_b": idx_b, **scored})

    if not candidates:
        return None

    candidates.sort(
        key=lambda item: (
            -item["score"], -item["exact_match_count"],
            -item["confidence"], abs(item["idx_a"] - item["idx_b"]),
        )
    )

    used_a = set()
    used_b = set()
    mappings = []

    for candidate in candidates:
        if candidate["idx_a"] in used_a or candidate["idx_b"] in used_b:
            continue

        used_a.add(candidate["idx_a"])
        used_b.add(candidate["idx_b"])

        bundle_a = bundles_a[candidate["idx_a"]]
        bundle_b = bundles_b[candidate["idx_b"]]
        mappings.append({
            "page_a": bundle_a["page"],
            "page_b": bundle_b["page"],
            "score": candidate["score"],
            "confidence": candidate["confidence"],
            "matched_anchors": candidate["matched_signals"],
            "idx_a": candidate["idx_a"],
            "idx_b": candidate["idx_b"],
        })

    if not mappings:
        return None

    mappings.sort(key=lambda item: _page_sort_key(item["page_a"]))
    unmapped_a = [bundle["page"] for idx, bundle in enumerate(bundles_a) if idx not in used_a]
    unmapped_b = [bundle["page"] for idx, bundle in enumerate(bundles_b) if idx not in used_b]

    page_comparisons = []
    global_kv_summary = _empty_summary()
    global_table_summary = _empty_summary()
    flat_kv_rows = []
    flat_table_rows = []

    for mapping in mappings:
        page_a = bundles_a[mapping["idx_a"]]
        page_b = bundles_b[mapping["idx_b"]]

        kv_rows, kv_summary = _compare_kv(page_a, page_b)
        matched_kv_rows = [
            row for row in kv_rows
            if row.get("status") in {"matched", "different", "missing", "cross_key_matched"}
        ]
        table_rows, table_summary = _compare_split_plugin_order_table(page_a, page_b)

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
        "mode": "split_table_plugin_v1",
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
                "page_a": m["page_a"], "page_b": m["page_b"],
                "score": m["score"], "confidence": m["confidence"],
                "matched_anchors": m["matched_anchors"],
            }
            for m in mappings
        ],
        "page_comparisons": page_comparisons,
        "unmapped_pages": {"file_a": unmapped_a, "file_b": unmapped_b},
        "kv_rows": flat_kv_rows,
        "table_rows": flat_table_rows,
    }


def _maybe_run_split_table_plugin(pages_a, pages_b):
    bundles_a = _build_split_plugin_bundles(pages_a)
    bundles_b = _build_split_plugin_bundles(pages_b)
    if not bundles_a or not bundles_b:
        return None

    return _compare_split_plugin_bundles(bundles_a, bundles_b)
