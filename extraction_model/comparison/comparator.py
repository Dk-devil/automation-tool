import re
from collections import Counter

from .field_rules import (
    ALWAYS_SHOW_FIELDS,
    ATTRIBUTE_TABLE_FIELDS,
    CONDITIONAL_FIELDS,
    FIELD_LABELS,
    PRIORITY_KV_FIELDS,
    ROW_KEY_FIELDS,
    SKIP_IF_ONE_SIDE_MISSING_FIELDS,
    TABLE_META_LABELS,
    _ITEM_PLACEHOLDER_VALUES,
    _PLACEHOLDER_DISPLAY_VALUES,
)
from .field_rules import (
    _canonical_field_for_key,
    _canonical_table_meta_field,
    _normalize_country_of_origin,
    _normalize_field_value,
    _normalize_key_text,
)

from .utils import (
    _collapse_spaces,
    _display_status,
    _iter_table_rows,
    _is_placeholder_value,
    _summary_for_status,
)


def _debug_text(value):
    return _collapse_spaces(value).encode("ascii", "backslashreplace").decode("ascii")


def _extract_meta_from_text(field, text):
    raw = _collapse_spaces(text)
    if not raw:
        return ""

    upper = raw.upper()

    if field == "season_code":
        match = re.search(r"\bSEASON\s*CODE\b\s*:?\s*([A-Z0-9]{2,10})", upper)
        if match:
            return match.group(1)

    if field == "garment_style":
        match = re.search(r"\bGARMENT\s*STYLE\s*FIELD\b\s*:?\s*(NEW\s*FIT|OLD\s*FIT)\b", upper)
        if match:
            return _collapse_spaces(match.group(1))
        match = re.search(r"\bGARMENT\s*STYLE\b\s*:?\s*([A-Z][A-Z ]{1,25})", upper)
        if match:
            value = match.group(1).strip()
            value = re.sub(r"^FIELD\s*:?\s*", "", value).strip()
            if "OLD OR NEW FIT" in value:
                return ""
            return value

    if field == "size_matrix":
        match = re.search(r"\bSIZE\s*MATRIX(?:\s*/\s*PERFORMANCE\s*MATRIX#?)?\b\s*:?\s*([A-Z0-9-]{3,20})", upper)
        if match:
            return match.group(1)
        match = re.search(r"\bPERFORMANCE_SIZE_MATRIX_N\b\s*:?\s*([A-Z0-9-]{3,20})", upper)
        if match:
            return match.group(1)
        # Extract number before size label in "SIZE PALLETS : <number> <size>" (any number length)
        match = re.search(r"\bSIZE\s*PALLETS?\b\s*:?\s*(\d+)", upper)
        if match:
            return match.group(1)

    if field == "inseam_style":
        # Handles "INSEAM STYLE : REGULAR" and "INSEAM_STYLE_OPTIONAL 9687 TALL"
        match = re.search(
            r"\bINSEAM[_\s]*STYLE[_\w]*\b\s*:?\s*[\w\s]*?\b(REGULAR|SHORT|LONG|TALL)\b",
            upper
        )
        if match:
            return match.group(1)

    if field == "country_of_origin":
        match = re.search(r"\bCOO\s*IN\s*ENGLISH\b\s*:?\s*([A-Z ]{4,40})", upper)
        if match:
            return match.group(1).strip()
        match = re.search(r"\bCOUNTRY\s*OF\s*ORIGIN\b\s*:?\s*([A-Z ]{4,40})", upper)
        if match:
            return match.group(1).strip()

    if field == "coo_french":
        match = re.search(r"\bCOO\s*IN\s*FRENCH\b\s*:?\s*([A-Z ]{4,60})", upper)
        if match:
            return match.group(1).strip()

    return ""


def _normalize_table_meta_value(field, value):
    text = _collapse_spaces(value)
    if not text:
        return ""
    lower = text.lower()

    if field in {"season_code", "size_matrix"}:
        if field == "size_matrix":
            digits = re.findall(r"\d{3,}", lower)
            if digits:
                return digits[0]
        return re.sub(r"[^a-z0-9]+", "", lower)

    if field in {"garment_style"}:
        return re.sub(r"[^a-z0-9]+", "", lower)
    
    if field in {"category_logo", "fit_system_logo", "silhouette_optional"}:
        return _normalize_field_value("ordered_item", text)

    if field == "inseam_style":
        upper = text.upper().strip()
        if "OPTIONAL" in upper and not any(kw in upper for kw in ("REGULAR", "SHORT", "LONG", "TALL")):
            return ""
        for kw in ("REGULAR", "SHORT", "LONG", "TALL"):
            if kw in upper:
                return kw.lower()
        return ""

    if field == "country_of_origin":
        return _normalize_country_of_origin(text)

    if field == "coo_french":
        return re.sub(r"\s+", " ", lower).strip()

    if field == "fit_modifier":
        cleaned = re.sub(r"\s+", " ", lower).strip()
        compact = re.sub(r"[^a-z0-9]+", "", cleaned)
        bare = re.sub(r"[^a-z]+", "", cleaned)
        if bare == "optional":
            return ""
        if re.fullmatch(r"\d*(fitname|descriptionline\d*)order", compact):
            return ""
        if "fa20" in bare or "garmentfit" in bare or "performancewoven" in bare:
            return ""
        return cleaned

    if field == "heel_drop_type":
        return re.sub(r"[^a-z0-9+]+", "", lower)

    if field in {"factory_code", "factory", "is_no"}:
        return re.sub(r"[^a-z0-9]+", "", lower)

    if field == "po_remark":
        return re.sub(r"\s+", " ", lower).strip()

    if field == "type_optional":
        return re.sub(r"\s+", " ", lower).strip()

    return lower


def _upsert_meta_field(meta_display, meta_norm, field, display_value):
    normalized = _normalize_table_meta_value(field, display_value)
    if not normalized:
        return

    if len(display_value) > 150:
        return

    if field == "size_matrix":
        digits = re.findall(r"\d{3,}", display_value)
        if digits:
            display_value = digits[0]
        else:
            return

    def score(field_name, raw_display, norm):
        score_value = len(norm)
        upper = _collapse_spaces(raw_display).upper()

        if field_name == "fit_modifier":
            if re.match(r"^im#\s*\d+", _collapse_spaces(raw_display).lower()):
                score_value += 200
            if len(upper) > 60:
                score_value -= 20

        if field_name == "season_code":
            if re.match(r"^[A-Z]{2}\d{2,4}$", upper):
                score_value += 80
            if "SEASON" in upper:
                score_value -= 20

        if field_name == "garment_style":
            if "NEW FIT" in upper or "NEWFIT" in upper or "OLD FIT" in upper or "OLDFIT" in upper:
                score_value += 60
            if "PLS SELECT" in upper:
                score_value -= 30

        if field_name == "size_matrix":
            if re.search(r"\d{3,}", upper):
                score_value += 90
            if "MATRIX#" in upper and not re.search(r"\d{3,}", upper):
                score_value -= 40

        if field_name in {"category_logo", "fit_system_logo", "silhouette_optional"}:
            if re.match(r"^IM\d{5,}$", upper):
                score_value += 80

        if field_name == "inseam_style":
            if upper in {"REGULAR", "SHORT", "LONG", "TALL"}:
                score_value += 80
            if "OPTIONAL" in upper:
                score_value -= 100

        if field_name in {"country_of_origin", "coo_french"} and ("MADE IN" in upper or "FABRIQUE EN" in upper):
            score_value += 40

        if field_name == "fit_modifier" and len(upper) > 60:
            score_value -= 20

        if field_name == "factory_code" and re.fullmatch(r"\d{8,12}", re.sub(r"[^0-9]+", "", upper)):
            score_value += 70

        if field_name == "is_no" and "IS" in upper:
            score_value += 40

        if field_name == "type_optional" and upper.startswith("TYPE"):
            score_value += 25

        if field_name == "heel_drop_type" and "HEEL" not in upper:
            score_value += 15

        return score_value

    new_score = score(field, display_value, normalized)
    old_display = meta_display.get(field, "")
    old_norm = meta_norm.get(field, "")
    old_score = score(field, old_display, old_norm) if old_norm else -999

    if new_score > old_score:
        meta_display[field] = _collapse_spaces(display_value)
        meta_norm[field] = normalized


def _extract_table_meta_map(tables):
    meta_display = {}
    meta_norm = {}

    for _, row in _iter_table_rows(tables):
        if not isinstance(row, dict):
            continue

        field_name_val = ""
        code_value_val = ""
        default_value_val = ""
        for raw_key, raw_value in row.items():
            key_norm = _normalize_key_text(raw_key)
            value_text = _collapse_spaces(raw_value)
            if not value_text:
                continue
            if "field name" in key_norm:
                field_name_val = value_text
            elif "code value" in key_norm:
                code_value_val = value_text
            elif "default value" in key_norm:
                default_value_val = value_text

        if field_name_val:
            field = _canonical_table_meta_field(field_name_val)
            candidate_value = ""
            if code_value_val and not _is_placeholder_value(code_value_val):
                candidate_value = code_value_val
            elif default_value_val and not _is_placeholder_value(default_value_val):
                candidate_value = default_value_val
            if field and candidate_value:
                _upsert_meta_field(meta_display, meta_norm, field, candidate_value)

        for raw_value in row.values():
            text = _collapse_spaces(raw_value)
            if not text or _is_placeholder_value(text):
                continue
            # Strip leading asterisk/bullet markers (e.g. "* COO : ..." → "COO : ...")
            text = re.sub(r"^\*\s*", "", text)

            if ":" in text:
                left, right = text.split(":", 1)
                field = _canonical_table_meta_field(left)
                if field:
                    candidate = _extract_meta_from_text(field, text) or right
                    if _is_placeholder_value(candidate):
                        continue
                    if field == "inseam_style":
                        upper = _collapse_spaces(candidate).upper()
                        if "OPTIONAL" in upper:
                            continue
                    _upsert_meta_field(meta_display, meta_norm, field, candidate)
                    continue

            for probe_label in (
                "season code",
                "garment style",
                "size matrix",
                "fit modifier",
                "inseam style",
                "coo in english",
                "coo in french",
                "country of origin",
            ):
                if probe_label in text.lower():
                    field = _canonical_table_meta_field(probe_label)
                    if not field:
                        continue
                    candidate = text
                    lower = text.lower()
                    idx = lower.find(probe_label)
                    if idx >= 0:
                        candidate = text[idx + len(probe_label):].strip(" :-")
                    if _is_placeholder_value(candidate):
                        break
                    refined = _extract_meta_from_text(field, text) or candidate
                    _upsert_meta_field(meta_display, meta_norm, field, refined)
                    break

        for raw_key, raw_value in row.items():
            field = _canonical_table_meta_field(raw_key)
            if field:
                display = _collapse_spaces(raw_value)
                if display and not _is_placeholder_value(display):
                    _upsert_meta_field(meta_display, meta_norm, field, display)

        for raw_value in row.values():
            value_text = _collapse_spaces(raw_value)
            if _is_placeholder_value(value_text):
                continue
            if re.match(r"^IM#\s*\d+\s*[-]\s*\S+", value_text, re.IGNORECASE):
                _upsert_meta_field(meta_display, meta_norm, "fit_modifier", value_text)
                break

        # ── FIX: fit modifier value stored as column HEADER key (Nike Excel) ──
        for raw_key in row.keys():
            key_text = _collapse_spaces(raw_key)
            if re.match(r"^IM#\s*\d+\s*[-]\s*\S+", key_text, re.IGNORECASE):
                _upsert_meta_field(meta_display, meta_norm, "fit_modifier", key_text)
                break
        # ── END FIX ──

    return meta_display, meta_norm


def _canonical_size_token(size):
    token = _collapse_spaces(size).upper()
    aliases = {
        "2XS": "XXS",
        "2XL": "XXL",
    }
    return aliases.get(token, token)


def _extract_size_token(raw):
    text = _collapse_spaces(raw).upper()
    if not text:
        return ""

    if "SIZE" in text and ":" in text:
        text = text.split(":", 1)[1].strip()
    text = text.replace("*", " ").strip()
    text = text.replace("ONE SIZE", "1SIZE").replace("ONESIZE", "1SIZE")

    match = re.search(
        r"\b((?:1SIZE|2XS|XXS|XS|S|M|L|XL|XXL|XXXL|MTT|[2-5]XL)(?:/(?:1SIZE|2XS|XXS|XS|S|M|L|XL|XXL|XXXL|MTT|[2-5]XL))*)\b",
        text,
    )
    if match:
        return "/".join(_canonical_size_token(part) for part in match.group(1).split("/"))

    tokens = [tok for tok in re.findall(r"[A-Z0-9]+(?:/[A-Z0-9]+)*", text) if tok]
    for candidate in reversed(tokens):
        if candidate == "1SIZE":
            return candidate
        if "/" in candidate:
            parts = [part for part in candidate.split("/") if part]
            if parts and all(re.fullmatch(r"(?:2XS|XXS|XS|S|M|L|XL|XXL|XXXL|MTT|[2-5]XL|1SIZE)", part) for part in parts):
                return "/".join(_canonical_size_token(part) for part in parts)
        if re.fullmatch(r"(?:2XS|XXS|XS|S|M|L|XL|XXL|XXXL|MTT|[2-5]XL)", candidate):
            return _canonical_size_token(candidate)
    return ""


def _extract_qty_value(raw):
    text = _collapse_spaces(raw)
    if not text:
        return None

    # Strip thousands-separator commas (e.g. "4,000" → "4000", "39,500" → "39500")
    text = re.sub(r'(\d),(\d{3})(?!\d)', r'\1\2', text)

    # Find all individual numbers
    numbers = re.findall(r'\b\d+\b', text)
    if not numbers:
        return None

    if len(numbers) == 1:
        return int(numbers[0])

    # Multiple numbers — sum them (e.g. "465 1085 1155 495" → 3200)
    return sum(int(n) for n in numbers)


def _add_with_suffix(size_map, size, qty):
    """Insert size→qty into size_map. If size already present, use size_2, size_3 etc."""
    if size not in size_map:
        size_map[size] = qty
    else:
        count = sum(1 for k in size_map if k == size or k.startswith(f"{size}_"))
        size_map[f"{size}_{count + 1}"] = qty


def _extract_horizontal_size_qty_map(tables):
    size_map = {}

    for table in tables:
        if not isinstance(table, list):
            continue
        for row_idx in range(len(table) - 1):
            size_row = table[row_idx]
            qty_row = table[row_idx + 1]
            if not isinstance(size_row, dict) or not isinstance(qty_row, dict):
                continue

            size_values = list(size_row.values())
            qty_values = list(qty_row.values())
            if not size_values or not qty_values:
                continue

            first_size = _collapse_spaces(size_values[0]).lower()
            first_qty = _collapse_spaces(qty_values[0]).lower()
            if "size range" not in first_size and first_size != "size":
                continue
            if "quantity" not in first_qty and "qty" not in first_qty:
                continue

            for col_key in size_row.keys():
                if _collapse_spaces(size_row.get(col_key, "")).lower() in {"size range:", "size range", "size:", "size"}:
                    continue

                size_val = _extract_size_token(size_row.get(col_key, ""))
                qty_val = _extract_qty_value(qty_row.get(col_key, ""))
                if not size_val or qty_val is None:
                    continue
                _add_with_suffix(size_map, size_val.upper(), qty_val)

    return size_map


def _extract_stacked_seq_size_qty_map(tables):
    size_map = {}

    for table in tables or []:
        if not isinstance(table, list):
            continue

        pending_qty = None
        for row in table:
            if not isinstance(row, dict):
                continue

            row_values = [_collapse_spaces(value) for value in row.values()]
            row_text = " ".join(value for value in row_values if value)

            row_size = ""
            for value in row_values:
                parsed_size = _extract_size_token(value)
                if parsed_size:
                    row_size = parsed_size.upper()
                    break

            row_qty = None
            has_qty_key = False
            for raw_key, raw_value in row.items():
                key_norm = _normalize_key_text(raw_key)
                if "ordered" in key_norm or "quantity" in key_norm or "qty" in key_norm:
                    has_qty_key = True
                    parsed_qty = _extract_qty_value(raw_value)
                    if parsed_qty is not None:
                        row_qty = parsed_qty

            if row_qty is None and re.search(r"\b\d+\s+\d+\s+\d+\b", row_text):
                numbers = [int(num) for num in re.findall(r"\b\d+\b", row_text)]
                if len(numbers) >= 3 and numbers[-1] > 0:
                    row_qty = numbers[-1]
                    has_qty_key = True

            if row_size and pending_qty is not None:
                _add_with_suffix(size_map, row_size, pending_qty)
                pending_qty = None
                continue

            if row_size and row_qty is not None:
                _add_with_suffix(size_map, row_size, row_qty)
                pending_qty = None
                continue

            if row_qty is not None and has_qty_key:
                pending_qty = row_qty

    return size_map


def _extract_size_qty_map(tables, allow_duplicate_sizes=False):  # noqa: ARG001 — kept for callers
    size_map = {}
    valid_sizes = {
        "XXS", "XS", "S", "M", "L", "XL", "XXL", "XXXL", "MTT",
        "2XL", "3XL", "4XL", "5XL", "1SIZE",
    }

    print("\n===== SIZE EXTRACTION DEBUG =====")

    size_map.update(_extract_horizontal_size_qty_map(tables))
    size_map.update(_extract_stacked_seq_size_qty_map(tables))
    _special_extractor_keys = set(size_map.keys())

    # ── FIX: deduplicate tables before processing to avoid triple counting ──
    seen_table_sigs = set()
    deduped_tables = []
    for table in (tables or []):
        if not isinstance(table, list):
            deduped_tables.append(table)
            continue
        sig = tuple(
            tuple(sorted(row.items())) if isinstance(row, dict) else str(row)
            for row in table
        )
        if sig not in seen_table_sigs:
            seen_table_sigs.add(sig)
            deduped_tables.append(table)
    tables = deduped_tables
    # ── END FIX ──

    detail_size_by_seq = {}
    for _, row in _iter_table_rows(tables):
        if not isinstance(row, dict):
            continue

        seq_val = _collapse_spaces(row.get("Seq", "") or row.get("seq", ""))
        field_name = _collapse_spaces(row.get("Field Name", "") or row.get("field name", ""))
        if "size pallets" not in field_name.lower() and "size range" not in field_name.lower():
            continue

        for value in row.values():
            parsed_size = _extract_size_token(value)
            if parsed_size:
                if seq_val:
                    detail_size_by_seq[seq_val] = parsed_size.upper()
                break

    for _, row in _iter_table_rows(tables):
        if not isinstance(row, dict):
            continue

        size_val = ""
        qty_val = None
        seq_val = _collapse_spaces(row.get("Seq", "") or row.get("seq", ""))

        for raw_key, raw_value in row.items():
            key_norm = _normalize_key_text(raw_key)
            val_text = _collapse_spaces(raw_value)

            if not val_text:
                continue

            upper_val = val_text.upper()

            if re.search(r"\bSIZE\s*:\s*[A-Z0-9]+", upper_val):
                parsed_size = _extract_size_token(val_text)
                if parsed_size:
                    size_val = parsed_size
            elif "size" in key_norm and "matrix" not in key_norm:
                parsed_size = _extract_size_token(val_text)
                if parsed_size:
                    size_val = parsed_size

            if "ordered" in key_norm or "quantity" in key_norm or "qty" in key_norm:
                parsed_qty = _extract_qty_value(val_text)
                if parsed_qty is not None:
                    qty_val = parsed_qty
            elif "entered" in key_norm:
                parsed_qty = _extract_qty_value(val_text)
                if parsed_qty is not None:
                    qty_val = parsed_qty

        if not size_val or qty_val is None:
            cols = [_collapse_spaces(v) for v in row.values()]

            for i, cell in enumerate(cols):
                parsed_size = _extract_size_token(cell).upper()
                if parsed_size not in valid_sizes:
                    continue

                if not size_val:
                    size_val = parsed_size

                probe_vals = cols[i + 1:i + 3]
                for probe in probe_vals:
                    parsed_qty = _extract_qty_value(probe)
                    if parsed_qty is not None:
                        qty_val = parsed_qty
                        break

                if qty_val is not None:
                    break

        if not size_val and seq_val:
            size_val = detail_size_by_seq.get(seq_val, "")

        if not size_val or qty_val is None:
            continue

        size_val = str(size_val).upper()
        if size_val not in valid_sizes and not ("/" in size_val and all(part in valid_sizes for part in size_val.split("/"))):
            continue

        if size_val in _special_extractor_keys:
            pass  # already captured by horizontal/stacked extractor; skip to avoid double-count
        else:
            _add_with_suffix(size_map, size_val, qty_val)

    print("FINAL SIZE MAP:", size_map)
    return size_map

def _size_map_total(size_map):
    total = 0
    for value in (size_map or {}).values():
        try:
            total += int(value)
        except (TypeError, ValueError):
            continue
    return total

def _extract_total_row_qty(tables):
    """
    Scan Nike woven order tables (those with a *SIZE column) for a row where
    *SIZE = 'Total' and return the adjacent quantity value.
    Returns an int or None.
    """
    for table in (tables or []):
        if not isinstance(table, list) or not table:
            continue
        first = table[0]
        if not isinstance(first, dict):
            continue
        has_size_col = any(
            re.match(r"^\*?SIZE\b", str(k).strip(), re.IGNORECASE)
            for k in first.keys()
        )
        if not has_size_col:
            continue
        for row in table:
            if not isinstance(row, dict):
                continue
            vals = [_collapse_spaces(str(v)) for v in row.values()]
            if not any(v.lower().rstrip(":") == "total" for v in vals):
                continue
            for v in vals:
                v_clean = re.sub(r"[,\s]+", "", v)
                try:
                    qty = int(float(v_clean))
                    if qty > 0:
                        return qty
                except (ValueError, TypeError):
                    pass
    return None

def _page_expected_ordered_qty(page):
    if not isinstance(page, dict):
        return None

    for source in (page.get("kv_display", {}), page.get("kv_normalized", {})):
        raw = _collapse_spaces(source.get("ordered_quantity", "")) if isinstance(source, dict) else ""
        qty = _extract_qty_value(raw)
        if qty is not None:
            return qty

    anchors = page.get("anchor_values", {})
    if isinstance(anchors, dict):
        values = anchors.get("ordered_quantity", set())
        for raw in values or []:
            qty = _extract_qty_value(raw)
            if qty is not None:
                return qty

    return None


def _row_seq_value(row):
    if not isinstance(row, dict):
        return ""
    for key, value in row.items():
        if _normalize_key_text(key) == "seq":
            return _collapse_spaces(value)
    return ""


def _row_has_size_qty_signal(row):
    if not isinstance(row, dict):
        return False

    has_size = False
    has_qty = False
    row_values = [_collapse_spaces(value) for value in row.values()]
    row_text = " ".join(value for value in row_values if value)

    for key, value in row.items():
        key_norm = _normalize_key_text(key)
        if _extract_size_token(value):
            has_size = True
        if ("ordered" in key_norm or "quantity" in key_norm or "qty" in key_norm or "entered" in key_norm):
            if _extract_qty_value(value) is not None:
                has_qty = True

    if not has_qty and re.search(r"\b\d+\s+\d+\s+\d+\b", row_text):
        has_qty = True

    return has_size or has_qty


def _split_size_table_segments(tables):
    segments = []

    for table in tables or []:
        if not isinstance(table, list):
            continue

        current = []
        current_has_size_qty = False

        for row in table:
            if not isinstance(row, dict):
                continue

            seq_val = _row_seq_value(row)
            starts_new_seq_block = seq_val == "1" and current_has_size_qty
            if starts_new_seq_block and current:
                segments.append([current])
                current = []
                current_has_size_qty = False

            current.append(row)
            if _row_has_size_qty_signal(row):
                current_has_size_qty = True

        if current:
            segments.append([current])

    return segments


def _select_size_tables_by_expected_qty(tables, expected_qty, allow_duplicate_sizes=False):
    if expected_qty is None:
        return tables, None

    best_tables = None
    best_map = None
    best_score = -1

    for segment_tables in _split_size_table_segments(tables):
        segment_map = _extract_size_qty_map(segment_tables, allow_duplicate_sizes=allow_duplicate_sizes)
        if not segment_map:
            continue

        segment_total = _size_map_total(segment_map)
        if segment_total == expected_qty:
            return segment_tables, segment_map

        score = len(segment_map)
        if score > best_score:
            best_score = score
            best_tables = segment_tables
            best_map = segment_map

    return best_tables, best_map


def _find_size_tables_by_expected_qty(pages, idx, expected_qty, allow_duplicate_sizes=False):
    if expected_qty is None:
        return None, None, []

    candidates = sorted(
        enumerate(pages or []),
        key=lambda item: (abs(item[0] - idx), item[0]),
    )

    for page_idx, page in candidates:
        tables = []
        if isinstance(page, dict):
            tables.extend(page.get("tables", []) or [])
            tables.extend(page.get("supplemental_tables", []) or [])
        if not tables:
            continue

        selected_tables, selected_map = _select_size_tables_by_expected_qty(
            tables,
            expected_qty,
            allow_duplicate_sizes=allow_duplicate_sizes,
        )
        if selected_tables and selected_map and _size_map_total(selected_map) == expected_qty:
            return selected_tables, selected_map, [page.get("page", "")]

    return None, None, []


def _build_size_rows(size_map_a, size_map_b):
    all_keys = list(dict.fromkeys(list(size_map_a.keys()) + list(size_map_b.keys())))
    rows = []
    for key in all_keys:
        # Strip numeric suffix for display: "S_2" → "S", "XL" stays "XL"
        parts = key.rsplit("_", 1)
        display_size = parts[0] if len(parts) == 2 and parts[1].isdigit() else key

        a_qty = size_map_a.get(key)
        b_qty = size_map_b.get(key)

        if a_qty is not None and b_qty is not None:
            status = "matched" if a_qty == b_qty else "different"
        elif a_qty is not None:
            status = "missing"
        else:
            status = "missing"

        rows.append({
            "size": display_size,
            "a_qty": a_qty if a_qty is not None else "-",
            "b_qty": b_qty if b_qty is not None else "-",
            "status": status,
        })
    return rows


def _collect_mapped_kv(current_page, all_pages, field):
    current_anchors = current_page.get("anchor_values", {})
    if field == "ordered_quantity":
        strong_anchor_fields = ("customer_po_no", "line_number")
    else:
        strong_anchor_fields = ("customer_po_no", "order_number", "ordered_item", "item_number")
    has_strong_anchor = any(current_anchors.get(anchor) for anchor in strong_anchor_fields)

    for page in all_pages:
        value = _collapse_spaces(page["kv_display"].get(field, ""))
        if page["page"] == current_page["page"] and value:
            return value

    for page in all_pages:
        if page["page"] == current_page["page"]:
            continue

        page_anchors = page.get("anchor_values", {})
        if has_strong_anchor:
            shared_strong_anchor = any(
                current_anchors.get(anchor, set()) & page_anchors.get(anchor, set())
                for anchor in strong_anchor_fields
            )
            if not shared_strong_anchor:
                continue
        else:
            shared_any_anchor = any(
                anchor_vals & page_anchors.get(anchor_field, set())
                for anchor_field, anchor_vals in current_anchors.items()
            )
            if not shared_any_anchor:
                continue

        value = _collapse_spaces(page["kv_display"].get(field, ""))
        if value:
            return value

    if field == "ordered_item":
        normalized_to_display = {}
        for page in all_pages:
            raw = _collapse_spaces(page.get("kv_display", {}).get("ordered_item", ""))
            if not raw:
                continue
            norm = _normalize_field_value("ordered_item", raw)
            if not norm:
                continue
            normalized_to_display.setdefault(norm, []).append(raw)

        if len(normalized_to_display) == 1:
            only_values = next(iter(normalized_to_display.values()))
            numeric_first = [value for value in only_values if re.fullmatch(r"\d{6,}", _collapse_spaces(value))]
            if numeric_first:
                return numeric_first[0]
            return only_values[0]

    return ""


def _extract_strict_fit_modifier(text):
    raw = _collapse_spaces(text)
    if not raw:
        return ""

    match = re.search(r"\b(IM#\s*\d+\s*[-]\s*[A-Z0-9][A-Z0-9 /()#&._-]{1,120})\b", raw, re.IGNORECASE)
    if not match:
        return ""
    return _collapse_spaces(match.group(1))


def _extract_fit_modifier_code(text):
    raw = _collapse_spaces(text)
    if not raw:
        return ""

    match = re.search(r"\bIM#?\s*(\d{3,})\b", raw, re.IGNORECASE)
    if match:
        return match.group(1)

    digits = re.sub(r"[^0-9]+", "", raw)
    return digits or ""


def _build_attribute_compare_maps(page, tables, table_meta_display, global_kv_display=None):
    display = {}
    normalized = {}

    kv_display = page.get("kv_display", {}) if isinstance(page, dict) else {}
    source_type = _collapse_spaces(page.get("source_type", "")).lower() if isinstance(page, dict) else ""
    strict_kv_primary_fields = source_type != "excel"

    from .page_builder import _extract_table_row_kv

    for field in ATTRIBUTE_TABLE_FIELDS:
        value = _collapse_spaces(table_meta_display.get(field, ""))
        if value:
            # ── FIX: suppress placeholder factory values ──
            if field == "factory" and re.sub(r"[^a-z0-9]+", "", value.lower()) in {"code60", "code", "na", "none"}:
                continue
            display[field] = value

    row_kv = _extract_table_row_kv(tables)
    for field in ATTRIBUTE_TABLE_FIELDS:
        if field == "ordered_quantity":
            continue
        if strict_kv_primary_fields and field == "ordered_item":
            continue
        if field in display:
            continue
        value = _collapse_spaces(row_kv.get(field, ""))
        if value:
            # ── FIX: suppress placeholder factory values ──
            if field == "factory" and re.sub(r"[^a-z0-9]+", "", value.lower()) in {"code60", "code", "na", "none"}:
                continue
            # ── END FIX ──
            display[field] = value

    for field in ATTRIBUTE_TABLE_FIELDS:
        value = _collapse_spaces(kv_display.get(field, ""))
        if not value:
            continue

        if field in {"ordered_item", "ordered_quantity"}:
            if strict_kv_primary_fields:
                display[field] = value
            elif field not in display:
                display[field] = value
            continue

        if field not in display:
            # ── FIX: suppress placeholder factory values ──
            if field == "factory" and re.sub(r"[^a-z0-9]+", "", value.lower()) in {"code60", "code", "na", "none"}:
                continue
            # ── END FIX ──
            display[field] = value
            
    # ── FIX: extract size_matrix from SIZE PALLETS KV line (Nike AD PDF only) ──
    if "size_matrix" not in display:
        for raw_key, raw_val in kv_display.items():
            if raw_key != "size_matrix":
                continue
            val_text = _collapse_spaces(raw_val)
            if val_text:
                display["size_matrix"] = val_text
                break
        # Also scan kv_display values for "SIZE PALLETS : <number> <size>" pattern
        if "size_matrix" not in display:
            for raw_val in kv_display.values():
                val_text = _collapse_spaces(str(raw_val))
                sm_match = re.match(
                    r"^(\d+)\s*(?:1SIZE|XXS|XS|S|M|L|XL|XXL|XXXL|MTT|[2-5]XL|S/M|M/L|L/XL)\b",
                    val_text,
                    re.IGNORECASE,
                )
                if sm_match:
                    display["size_matrix"] = sm_match.group(1)
                    break
    # ── END FIX ──

    global_kv = global_kv_display or {}
    for strict_field in ("ordered_item", "ordered_quantity"):
        kv_val = _collapse_spaces(kv_display.get(strict_field, ""))
        gkv_val = _collapse_spaces(global_kv.get(strict_field, ""))
        if strict_kv_primary_fields:
            display[strict_field] = kv_val or gkv_val
        else:
            existing = _collapse_spaces(display.get(strict_field, ""))
            if not existing:
                display[strict_field] = kv_val or gkv_val

    # ── FIX: fallback made_in → country_of_origin ──
    if "country_of_origin" not in display:
        made_in_val = _collapse_spaces(kv_display.get("made_in", ""))
        if made_in_val:
            display["country_of_origin"] = made_in_val

    # ── FIX: strip trailing noise from season_code display value ──
    if "season_code" in display:
        raw_sc = display["season_code"]
        clean_sc = _collapse_spaces(raw_sc).split("(")[0].strip()
        if clean_sc:
            display["season_code"] = clean_sc
    # ── END FIX ──

    if "coo_french" not in display:
        coo_french_val = _collapse_spaces(kv_display.get("coo_french", ""))
        if coo_french_val:
            display["coo_french"] = coo_french_val
    # ── END FIX ──
    
    for field, value in display.items():
        if field in {"ordered_item", "ordered_quantity"} and not value:
            continue

        if field == "fit_modifier":
            if not value:
                display[field] = ""
                continue
            norm = _normalize_field_value(field, value)
            if norm:
                normalized[field] = norm
            continue

        # ── FIX: treat CODE60/placeholder factory values as no value ──
        if field == "factory":
            compact = re.sub(r"[^a-z0-9]+", "", value.lower())
            if compact in {"code60", "code", "na", "none", ""}:
                continue   # skip → has_a/has_b stays False → field dropped silently
        # ── END FIX ──

        norm = _normalize_field_value(field, value)
        if norm:
            normalized[field] = norm

    return display, normalized


def _tables_for_size_compare(pages, idx, nike_line_block=False):
    page = pages[idx]
    page_name = page.get("page", "")
    own_tables = page.get("tables", [])
    supplemental_tables = page.get("supplemental_tables", []) or []

    # ── FIX: deduplicate tables for Nike line block to avoid triple counting ──
    if nike_line_block:
        seen_sigs = set()
        deduped = []
        for table in own_tables:
            if not isinstance(table, list):
                deduped.append(table)
                continue
            sig = tuple(
                tuple(sorted(row.items())) if isinstance(row, dict) else str(row)
                for row in table
            )
            if sig not in seen_sigs:
                seen_sigs.add(sig)
                deduped.append(table)
        own_tables = deduped
    # ── END FIX ──

    own_map = _extract_size_qty_map(own_tables, allow_duplicate_sizes=nike_line_block)
    expected_qty = _page_expected_ordered_qty(page)
    if expected_qty is not None and _size_map_total(own_map) != expected_qty:
        selected_tables, selected_map = _select_size_tables_by_expected_qty(
            own_tables,
            expected_qty,
            allow_duplicate_sizes=nike_line_block,
        )
        if selected_tables and selected_map:
            print(
                "SIZE TABLE FILTER:",
                page_name,
                "expected_qty=",
                expected_qty,
                "selected_total=",
                _size_map_total(selected_map),
            )
            own_map = selected_map

    used_pages = [page_name] if own_tables else []
    if expected_qty is not None and not own_map:
        selected_tables, selected_map = _select_size_tables_by_expected_qty(
            supplemental_tables,
            expected_qty,
            allow_duplicate_sizes=nike_line_block,
        )
        if selected_tables and selected_map and _size_map_total(selected_map) == expected_qty:
            print(
                "SIZE SUPPLEMENTAL TABLE:",
                page_name,
                "expected_qty=",
                expected_qty,
                "selected_total=",
                _size_map_total(selected_map),
            )
            own_map = selected_map
            if not own_tables:
                own_tables = selected_tables
            used_pages = [page_name]

    if expected_qty is not None and not own_map:
        selected_tables, selected_map, selected_pages = _find_size_tables_by_expected_qty(
            pages,
            idx,
            expected_qty,
            allow_duplicate_sizes=nike_line_block,
        )
        if selected_tables and selected_map:
            print(
                "SIZE TABLE FALLBACK:",
                page_name,
                "expected_qty=",
                expected_qty,
                "selected_pages=",
                selected_pages,
                "selected_total=",
                _size_map_total(selected_map),
            )
            own_map = selected_map
            if not own_tables:
                own_tables = selected_tables
            used_pages = selected_pages

    return own_tables, own_map, used_pages



def _extract_line_items_from_tables(tables):
    """
    Extract line items grouped by Seq number from tables.
    Handles both 'Field Name / Code Value' (Nike line block) and direct column formats.
    Returns: { seq_str: { field_key: (display_label, qty_str) } }
    """
    from collections import defaultdict

    FIELD_ALIASES = [
        ("entered_qty", ["entered qty", "entered quantity"]),
        ("ordered_qty", ["ordered qty", "ordered quantity"]),
    ]

    seq_entries = defaultdict(list)  # seq -> [(field_key, label, raw_val)]

    for _, row in _iter_table_rows(tables):
        if not isinstance(row, dict):
            continue

        seq_val = ""
        for key, value in row.items():
            if _normalize_key_text(key) == "seq":
                seq_val = _collapse_spaces(value)
                break

        if not seq_val:
            continue

        # Field Name / Code Value pattern (Nike line block)
        fn_raw = ""
        cv_raw = ""
        for key, value in row.items():
            kn = _normalize_key_text(key)
            if "field name" in kn:
                fn_raw = _collapse_spaces(value)
            elif "code value" in kn:
                cv_raw = _collapse_spaces(value)

        if fn_raw:
            fn_lower = fn_raw.lower()
            for field_key, aliases in FIELD_ALIASES:
                if any(alias in fn_lower for alias in aliases):
                    seq_entries[seq_val].append((field_key, fn_raw, cv_raw))
                    break
            continue  # handled via Field Name pattern; skip direct-column scan

        # Direct column pattern
        for key, value in row.items():
            kn = _normalize_key_text(key)
            val_text = _collapse_spaces(value)
            if not val_text:
                continue
            for field_key, aliases in FIELD_ALIASES:
                if any(alias in kn for alias in aliases):
                    seq_entries[seq_val].append((field_key, key, val_text))
                    break

    result = {}
    for seq_val, entries in seq_entries.items():
        item = {}
        for field_key, label, raw_val in entries:
            if field_key not in item:
                qty = _extract_qty_value(raw_val)
                if qty is not None:
                    item[field_key] = (label, str(qty))
        if item:
            result[seq_val] = item

    return result


def _compare_line_items(items_a, items_b):
    """
    Compare line items keyed by Seq between two pages.
    Returns: (line_rows, summary_dict, overall_status_internal)
    """
    KNOWN_LABELS = {
        "entered_qty": "Entered Qty",
        "ordered_qty": "Ordered Qty",
    }

    all_seqs = list(dict.fromkeys(list(items_a.keys()) + list(items_b.keys())))
    line_rows = []
    total = matched = different = only_in_a = only_in_b = 0

    for seq in all_seqs:
        item_a = items_a.get(seq, {})
        item_b = items_b.get(seq, {})
        in_a = bool(item_a)
        in_b = bool(item_b)

        all_fields = list(dict.fromkeys(list(item_a.keys()) + list(item_b.keys())))
        cells = []
        seq_status = "matched" if (in_a and in_b) else ("missing_in_b" if in_a else "missing_in_a")

        for field in all_fields:
            label_a, val_a = item_a.get(field, ("", ""))
            label_b, val_b = item_b.get(field, ("", ""))
            display_label = (
                label_a or label_b
                or KNOWN_LABELS.get(field, field.replace("_", " ").title())
            )

            has_a = bool(val_a)
            has_b = bool(val_b)

            if has_a and has_b:
                norm_a = re.sub(r"[^0-9]+", "", val_a)
                norm_b = re.sub(r"[^0-9]+", "", val_b)
                cell_status = "matched" if norm_a == norm_b else "different"
            elif has_a:
                cell_status = "missing_in_b"
            elif has_b:
                cell_status = "missing_in_a"
            else:
                continue

            total += 1
            if cell_status == "matched":
                matched += 1
            elif cell_status == "different":
                different += 1
                if seq_status not in ("missing_in_a", "missing_in_b"):
                    seq_status = "different"
            elif cell_status == "missing_in_b":
                only_in_a += 1
                if seq_status == "matched":
                    seq_status = "missing_in_b"
            else:
                only_in_b += 1
                if seq_status == "matched":
                    seq_status = "missing_in_a"

            cells.append({
                "field": field,
                "label": display_label,
                "a_value": val_a,
                "b_value": val_b,
                "status": _display_status(cell_status),
            })

        line_rows.append({
            "seq": seq,
            "in_a": in_a,
            "in_b": in_b,
            "status": _display_status(seq_status),
            "cells": cells,
        })

    if different > 0:
        overall = "different"
    elif only_in_a > 0:
        overall = "missing_in_b"
    elif only_in_b > 0:
        overall = "missing_in_a"
    else:
        overall = "matched"

    return line_rows, {
        "total": total,
        "matched": matched,
        "different": different,
        "only_in_a": only_in_a,
        "only_in_b": only_in_b,
    }, overall


def _template_compare_type(page_a, page_b, meta_rows):
    template_names = {
        _collapse_spaces(page_a.get("comparison_template", "")).lower(),
        _collapse_spaces(page_b.get("comparison_template", "")).lower(),
    }
    if "heel_drop" in template_names:
        return "heel_drop"
    if "bis" in template_names:
        return "bis"

    present_fields = {
        row.get("field")
        for row in meta_rows
        if _collapse_spaces(row.get("a_value", "")) or _collapse_spaces(row.get("b_value", ""))
    }
    if "heel_drop_type" in present_fields:
        return "heel_drop"
    if {"is_no", "factory_code"} <= present_fields:
        return "bis"
    return ""


def _build_template_line_order_row(page_a, page_b, meta_rows, used_pages_a, used_pages_b):
    template_type = _template_compare_type(page_a, page_b, meta_rows)
    if not template_type:
        return None

    if template_type == "heel_drop":
        title = "Heel Drop Labels Table"
        columns = [
            {"field": "heel_drop_type", "label": "Heel Drop type", "difference_label": "Heel Drop type"},
            {"field": "ordered_quantity", "label": "QUANTITY ORDERED (PCS)", "difference_label": "Quantity"},
        ]
    else:
        title = "BIS Table"
        columns = [
            {"field": "is_no", "label": "IS#", "difference_label": "IS#"},
            {"field": "type_optional", "label": "Type", "difference_label": "Type"},
            {"field": "factory_code", "label": "Factory code", "difference_label": "Factory code"},
            {"field": "ordered_quantity", "label": "QUANTITY ORDERED (PCS)", "difference_label": "Quantity"},
        ]

    meta_by_field = {row.get("field"): row for row in meta_rows if isinstance(row, dict)}
    cells = []
    differences = []
    has_missing = False
    has_different = False

    for column in columns:
        field = column["field"]
        if field == "ordered_quantity":
            source = meta_by_field.get("ordered_quantity") or meta_by_field.get("total_quantity")
        else:
            source = meta_by_field.get(field)
        source = source or {}
        status = source.get("status", "matched")
        a_value = _collapse_spaces(source.get("a_value", ""))
        b_value = _collapse_spaces(source.get("b_value", ""))

        if status == "different":
            has_different = True
            differences.append(column["difference_label"])
        elif status == "missing":
            has_missing = True
            differences.append(column["difference_label"])

        cells.append({
            "field": field,
            "label": column["label"],
            "a_value": a_value,
            "b_value": b_value,
            "status": status,
        })

    if has_different:
        status_internal = "different"
    elif has_missing:
        status_internal = "missing_in_a"
    else:
        status_internal = "matched"

    line_value = (
        _collapse_spaces(page_a.get("kv_display", {}).get("line_number", ""))
        or _collapse_spaces(page_b.get("kv_display", {}).get("line_number", ""))
        or _collapse_spaces(page_a.get("page", "")).rsplit("_row_", 1)[-1]
    )

    return {
        "table_path": f"{page_a['page']} <-> {page_b['page']}",
        "status": _display_status(status_internal),
        "comparison_type": "template_line_order",
        "template_type": template_type,
        "template_title": title,
        "columns": [{"field": col["field"], "label": col["label"]} for col in columns],
        "line": line_value,
        "cells": cells,
        "differences": differences,
        "table_pages_used_a": page_a.get("merged_pages", used_pages_a),
        "table_pages_used_b": page_b.get("merged_pages", used_pages_b),
    }

def _row_canonical_values(row):
    values = {}
    for raw_key, raw_value in row.items():
        field = _canonical_field_for_key(raw_key, raw_value)
        if field is None:
            continue
        normalized = _normalize_field_value(field, raw_value)
        if normalized and field not in values:
            values[field] = normalized
    return values


def _row_fingerprint(row):
    canonical_values = _row_canonical_values(row)
    parts = []
    for field in ROW_KEY_FIELDS:
        value = canonical_values.get(field)
        if value:
            parts.append(f"{field}:{value}")
    if len(parts) >= 2:
        return "|".join(parts)

    fallback = []
    for key, value in sorted(row.items(), key=lambda item: _normalize_key_text(item[0])):
        key_norm = _normalize_key_text(key)
        val_norm = _collapse_spaces(value).lower()
        if key_norm and val_norm:
            fallback.append(f"{key_norm}:{val_norm}")
    if fallback:
        return "raw|" + "|".join(fallback[:8])
    return None


def _table_headers_signature(tables):
    headers = set()
    for _, row in _iter_table_rows(tables):
        for key in row.keys():
            canonical = _canonical_field_for_key(key)
            if canonical:
                headers.add(FIELD_LABELS.get(canonical, canonical))
            else:
                key_norm = _normalize_key_text(key)
                if key_norm:
                    headers.add(key_norm.title())
    return sorted(headers)


def _compare_tables(page_a, page_b, pages_a, idx_a, pages_b, idx_b):

    # ← Detect Nike line block FIRST before anything else
    nike_line_block_compare = (
        _collapse_spaces(page_a.get("comparison_template", "")).lower() == "nike_line_block_excel"
        or _collapse_spaces(page_b.get("comparison_template", "")).lower() == "nike_line_block_excel"
    )

    # ← Pass flag into size extraction
    tables_a, size_map_a, used_pages_a = _tables_for_size_compare(pages_a, idx_a, nike_line_block=nike_line_block_compare)
    tables_b, size_map_b, used_pages_b = _tables_for_size_compare(pages_b, idx_b, nike_line_block=nike_line_block_compare)


    print("\n================ SIZE DEBUG ================")
    print("PAGE A:", page_a["page"], "| USED:", used_pages_a)
    print("SIZE MAP A:", size_map_a)
    print("PAGE B:", page_b["page"], "| USED:", used_pages_b)
    print("SIZE MAP B:", size_map_b)
    print("===========================================\n")

    meta_display_a, meta_norm_a = _extract_table_meta_map(tables_a)
    meta_display_b, meta_norm_b = _extract_table_meta_map(tables_b)

    print("\n============= ATTRIBUTE DEBUG =============")
    print("PAGE A:", page_a["page"], "| USED:", used_pages_a)
    print("ATTR MAP A:", meta_display_a)
    print("PAGE B:", page_b["page"], "| USED:", used_pages_b)
    print("ATTR MAP B:", meta_display_b)
    print("===========================================\n")

    line_items_a = _extract_line_items_from_tables(tables_a)
    line_items_b = _extract_line_items_from_tables(tables_b)
    if (
        _collapse_spaces(page_a.get("comparison_template", "")).lower() == "native_excel_order_grid"
        or _collapse_spaces(page_b.get("comparison_template", "")).lower() == "native_excel_order_grid"
    ):
        line_items_a = {}
        line_items_b = {}
    has_line_items = bool(line_items_a or line_items_b)

    if size_map_a or size_map_b or meta_norm_a or meta_norm_b:
        missing_in_a = sorted([size for size in size_map_b.keys() if size not in size_map_a])
        missing_in_b = sorted([size for size in size_map_a.keys() if size not in size_map_b])

        qty_mismatches = []
        matched_sizes = 0
        for size in sorted(set(size_map_a.keys()) & set(size_map_b.keys())):
            a_qty = size_map_a.get(size)
            b_qty = size_map_b.get(size)
            if a_qty == b_qty:
                matched_sizes += 1
            else:
                qty_mismatches.append({"size": size, "a_qty": a_qty, "b_qty": b_qty})

        size_rows = _build_size_rows(size_map_a, size_map_b)
        meta_rows = []
        meta_missing_in_a = []
        meta_missing_in_b = []
        meta_mismatches = []
        meta_matched = 0

        def _safe_collect_kv(page, all_pages, field):
            # If this page already has the field directly, use it — don't cross-page search
            own_val = _collapse_spaces(page.get("kv_display", {}).get(field, ""))
            if own_val:
                return own_val
            return _collect_mapped_kv(page, all_pages, field)

        global_kv_a = {field: _safe_collect_kv(page_a, pages_a, field) for field in ("ordered_item", "ordered_quantity")}
        global_kv_b = {field: _safe_collect_kv(page_b, pages_b, field) for field in ("ordered_item", "ordered_quantity")}
        attr_display_a, attr_norm_a = _build_attribute_compare_maps(page_a, tables_a, meta_display_a, global_kv_display=global_kv_a)
        attr_display_b, attr_norm_b = _build_attribute_compare_maps(page_b, tables_b, meta_display_b, global_kv_display=global_kv_b)

        # ── FIX: derive ordered_quantity from Total row or size map ──
        for attr_display, attr_norm, size_map, tables_side in (
            (attr_display_a, attr_norm_a, size_map_a, tables_a),
            (attr_display_b, attr_norm_b, size_map_b, tables_b),
        ):
            total_row_qty = _extract_total_row_qty(tables_side)
            if total_row_qty:
                attr_display["ordered_quantity"] = str(total_row_qty)
                attr_norm["ordered_quantity"] = str(total_row_qty)
                continue
            existing_norm = _collapse_spaces(attr_norm.get("ordered_quantity", ""))
            if existing_norm and existing_norm.isdigit() and int(existing_norm) > 0:
                continue
            derived_qty = str(_size_map_total(size_map)) if size_map else ""
            if derived_qty and derived_qty != "0":
                attr_display["ordered_quantity"] = derived_qty
                attr_norm["ordered_quantity"] = derived_qty
        # ── END FIX ──
        
        print("\n========= ATTRIBUTE TABLE USED =========")
        print("PAGE A:", page_a["page"], {field: attr_display_a.get(field, "") for field in ATTRIBUTE_TABLE_FIELDS if field in attr_display_a})
        print("PAGE B:", page_b["page"], {field: attr_display_b.get(field, "") for field in ATTRIBUTE_TABLE_FIELDS if field in attr_display_b})
        print("========================================\n")

        special_row_template_compare = bool(
            _collapse_spaces(page_a.get("comparison_template", ""))
            or _collapse_spaces(page_b.get("comparison_template", ""))
        )
        nike_line_block_compare = (
            _collapse_spaces(page_a.get("comparison_template", "")).lower() == "nike_line_block_excel"
            or _collapse_spaces(page_b.get("comparison_template", "")).lower() == "nike_line_block_excel"
        )
        native_excel_order_grid_compare = (
            _collapse_spaces(page_a.get("comparison_template", "")).lower() == "native_excel_order_grid"
            or _collapse_spaces(page_b.get("comparison_template", "")).lower() == "native_excel_order_grid"
        )

        for field in ATTRIBUTE_TABLE_FIELDS:
            has_a = field in attr_norm_a and bool(attr_norm_a.get(field, ""))
            has_b = field in attr_norm_b and bool(attr_norm_b.get(field, ""))


            # ── FIX: treat "NONE" as no meaningful value for fit_modifier ──
            if field == "fit_modifier":
                if has_a:
                    a_compact = re.sub(r"[^a-z0-9]+", "", (attr_display_a.get("fit_modifier", "")).lower())
                    if a_compact in {"none", "na", "notapplicable"}:
                        has_a = False
                if has_b:
                    b_compact = re.sub(r"[^a-z0-9]+", "", (attr_display_b.get("fit_modifier", "")).lower())
                    if b_compact in {"none", "na", "notapplicable"}:
                        has_b = False
            # ── END FIX ──

            if special_row_template_compare and field == "ordered_item" and (not has_a or not has_b):
                continue
            if nike_line_block_compare and field == "garment_style" and (not has_a or not has_b):
                continue
            if field in {"order_type", "item_number"} and (not has_a or not has_b):
                continue


            label = TABLE_META_LABELS.get(field, FIELD_LABELS.get(field, field.replace("_", " ").title()))
            a_val = attr_display_a.get(field, "")
            b_val = attr_display_b.get(field, "")

            if field == "fit_modifier":
                if nike_line_block_compare:
                    a_fit = _extract_fit_modifier_code(a_val)
                    b_fit = _extract_fit_modifier_code(b_val)
                    a_val = a_fit if a_fit else a_val
                    b_val = b_fit if b_fit else b_val
                    if a_fit:
                        attr_norm_a[field] = a_fit
                    else:
                        attr_norm_a.pop(field, None)
                    if b_fit:
                        attr_norm_b[field] = b_fit
                    else:
                        attr_norm_b.pop(field, None)
                elif native_excel_order_grid_compare:
                    if a_val:
                        attr_norm_a[field] = _normalize_field_value(field, a_val)
                    else:
                        attr_norm_a.pop(field, None)
                    if b_val:
                        attr_norm_b[field] = _normalize_field_value(field, b_val)
                    else:
                        attr_norm_b.pop(field, None)
                else:
                    a_fit = _extract_strict_fit_modifier(a_val)
                    b_fit = _extract_strict_fit_modifier(b_val)
                    a_val = a_fit if a_fit else ""
                    b_val = b_fit if b_fit else ""
                    if a_fit:
                        attr_norm_a[field] = _normalize_field_value(field, a_fit)
                    else:
                        attr_norm_a.pop(field, None)
                    if b_fit:
                        attr_norm_b[field] = _normalize_field_value(field, b_fit)
                    else:
                        attr_norm_b.pop(field, None)
                has_a = field in attr_norm_a and bool(attr_norm_a.get(field, ""))
                has_b = field in attr_norm_b and bool(attr_norm_b.get(field, ""))
                # ── FIX: treat "NONE" as no meaningful value for fit_modifier ──
                # Do this AFTER has_a/has_b recalculation so it's not overridden.
                # Display value "NONE" is preserved in a_val/b_val for UI display,
                # but we force has_a/has_b to False so status becomes MATCHED.
                if has_a:
                    a_compact = re.sub(r"[^a-z0-9]+", "", (attr_display_a.get("fit_modifier", "")).lower())
                    if a_compact in {"none", "na", "notapplicable"}:
                        has_a = False
                if has_b:
                    b_compact = re.sub(r"[^a-z0-9]+", "", (attr_display_b.get("fit_modifier", "")).lower())
                    if b_compact in {"none", "na", "notapplicable"}:
                        has_b = False
                # ── END FIX ──

            if not has_a and not has_b:
                status_internal = "matched"
                meta_matched += 1
            elif has_a and has_b:
                if attr_norm_a[field] == attr_norm_b[field]:
                    status_internal = "matched"
                    meta_matched += 1
                else:
                    status_internal = "different"
                    meta_mismatches.append({"field": label, "a_value": a_val, "b_value": b_val})
            elif has_a:
                status_internal = "missing_in_b"
                meta_missing_in_b.append(label)
            else:
                status_internal = "missing_in_a"
                meta_missing_in_a.append(label)

            meta_rows.append({
                "field": field,
                "label": label,
                "a_value": a_val,
                "b_value": b_val,
                "status": _display_status(status_internal),
            })

        any_size_diff = bool(missing_in_a or missing_in_b or qty_mismatches)
        has_any_a = bool(size_map_a) or bool(attr_norm_a)
        has_any_b = bool(size_map_b) or bool(attr_norm_b)

        if not has_any_a and has_any_b:
            status_internal = "missing_in_a"
        elif has_any_a and not has_any_b:
            status_internal = "missing_in_b"
        elif any_size_diff or meta_mismatches:
            status_internal = "different"
        elif meta_missing_in_a or missing_in_a:
            status_internal = "missing_in_a"
        elif meta_missing_in_b or missing_in_b:
            status_internal = "missing_in_b"
        else:
            status_internal = "matched"

        if not size_map_a and size_map_b:
            size_status_internal = "missing_in_a"
        elif size_map_a and not size_map_b:
            size_status_internal = "missing_in_b"
        elif missing_in_a or missing_in_b or qty_mismatches:
            size_status_internal = "different"
        else:
            size_status_internal = "matched"

        if not attr_norm_a and attr_norm_b:
            meta_status_internal = "missing_in_a"
        elif attr_norm_a and not attr_norm_b:
            meta_status_internal = "missing_in_b"
        elif meta_mismatches:
            meta_status_internal = "different"
        elif meta_missing_in_a:
            meta_status_internal = "missing_in_a"
        elif meta_missing_in_b:
            meta_status_internal = "missing_in_b"
        else:
            meta_status_internal = "matched"

        template_line_row = _build_template_line_order_row(
            page_a,
            page_b,
            meta_rows,
            used_pages_a,
            used_pages_b,
        )
        if template_line_row:
            summary = _summary_for_status(
                "different" if template_line_row["status"] == "different"
                else "missing_in_a" if template_line_row["status"] == "missing"
                else "matched"
            )
            return [template_line_row], summary

        row_summary = {
            "table_path": f"{page_a['page']} <-> {page_b['page']}",
            "status": _display_status(status_internal),
            "comparison_type": "size_quantity_map",
            "matched_rows": matched_sizes,
            "only_in_a_rows": len(missing_in_b),
            "only_in_b_rows": len(missing_in_a),
            "tables_in_a": len(page_a["tables"]),
            "tables_in_b": len(page_b["tables"]),
            "headers_in_a": _table_headers_signature(tables_a),
            "headers_in_b": _table_headers_signature(tables_b),
            "table_pages_used_a": page_a.get("merged_pages", used_pages_a),
            "table_pages_used_b": page_b.get("merged_pages", used_pages_b),
            "size_map_a": size_map_a,
            "size_map_b": size_map_b,
            "size_rows": size_rows,
            "missing_sizes_in_a": missing_in_a,
            "missing_sizes_in_b": missing_in_b,
            "size_status": _display_status(size_status_internal),
            "metadata_status": _display_status(meta_status_internal),
            "qty_mismatch_count": len(qty_mismatches),
            "qty_mismatches": qty_mismatches,
            "metadata_rows": meta_rows,
            "metadata_map_a": {TABLE_META_LABELS.get(key, key): value for key, value in attr_display_a.items()},
            "metadata_map_b": {TABLE_META_LABELS.get(key, key): value for key, value in attr_display_b.items()},
            "missing_metadata_in_a": meta_missing_in_a,
            "missing_metadata_in_b": meta_missing_in_b,
            "metadata_mismatches": meta_mismatches,
            "metadata_summary": {
                "total": len(meta_rows),
                "matched": meta_matched,
                "different": len(meta_mismatches),
                "missing_in_a": len(meta_missing_in_a),
                "missing_in_b": len(meta_missing_in_b),
            },
        }

        result_rows = [row_summary]
        if has_line_items:
            li_rows, li_summary_dict, li_overall = _compare_line_items(line_items_a, line_items_b)
            result_rows.append({
                "table_path": f"{page_a['page']} <-> {page_b['page']}",
                "status": _display_status(li_overall),
                "comparison_type": "line_item_comparison",
                "line_rows": li_rows,
                "line_summary": li_summary_dict,
                "table_pages_used_a": page_a.get("merged_pages", used_pages_a),
                "table_pages_used_b": page_b.get("merged_pages", used_pages_b),
            })
        summary = _summary_for_status(status_internal)
        return result_rows, summary

    if has_line_items:
        li_rows, li_summary_dict, li_overall = _compare_line_items(line_items_a, line_items_b)
        row_summary = {
            "table_path": f"{page_a['page']} <-> {page_b['page']}",
            "status": _display_status(li_overall),
            "comparison_type": "line_item_comparison",
            "line_rows": li_rows,
            "line_summary": li_summary_dict,
            "table_pages_used_a": page_a.get("merged_pages", used_pages_a),
            "table_pages_used_b": page_b.get("merged_pages", used_pages_b),
        }
        summary = _summary_for_status(li_overall)
        return [row_summary], summary

    counter_a = Counter()
    counter_b = Counter()

    for _, row in _iter_table_rows(page_a["tables"]):
        fp = _row_fingerprint(row)
        if fp:
            counter_a[fp] += 1

    for _, row in _iter_table_rows(page_b["tables"]):
        fp = _row_fingerprint(row)
        if fp:
            counter_b[fp] += 1

    matched_rows = sum((counter_a & counter_b).values())
    only_in_a_rows = sum((counter_a - counter_b).values())
    only_in_b_rows = sum((counter_b - counter_a).values())

    if not counter_a and not counter_b:
        status_internal = "matched"
    elif only_in_a_rows == 0 and only_in_b_rows == 0:
        status_internal = "matched"
    elif counter_a and not counter_b:
        status_internal = "missing_in_b"
    elif counter_b and not counter_a:
        status_internal = "missing_in_a"
    else:
        status_internal = "different"

    row_summary = {
        "table_path": f"{page_a['page']} <-> {page_b['page']}",
        "status": _display_status(status_internal),
        "comparison_type": "row_fingerprint",
        "matched_rows": matched_rows,
        "only_in_a_rows": only_in_a_rows,
        "only_in_b_rows": only_in_b_rows,
        "tables_in_a": len(page_a["tables"]),
        "tables_in_b": len(page_b["tables"]),
        "headers_in_a": _table_headers_signature(page_a["tables"]),
        "headers_in_b": _table_headers_signature(page_b["tables"]),
        "size_rows": [],
        "table_pages_used_a": [page_a["page"]],
        "table_pages_used_b": [page_b["page"]],
    }

    summary = _summary_for_status(status_internal)
    return [row_summary], summary


def _has_meaningful_value(field, display_value):
    display = _collapse_spaces(display_value)
    if not display or display in _PLACEHOLDER_DISPLAY_VALUES:
        return False
    
    # ── FIX: treat CODE60/placeholder factory values as no value ──
    if field == "factory":
        compact = re.sub(r"[^a-z0-9]+", "", display.lower())
        if compact in {"code60", "code", "na", "none", ""}:
            return False
    # ── END FIX ──

    if field in _OPTIONAL_NO_VALUE_FIELDS:
        normalized_display = re.sub(r"[^a-z0-9]+", "", display.lower())
        if normalized_display in {"no", "none", "na", "donotprint"}:
            return False
        if re.search(r"\b(?:pls|please)\s+select\b", display, re.IGNORECASE):
            return False
        if re.search(r"\bdo\s+not\s+print\b", display, re.IGNORECASE):
            return False
        
        # ── FIX: treat "NONE" as no value for fit_modifier ──
        if field == "fit_modifier":
            normalized_display = re.sub(r"[^a-z0-9]+", "", display.lower())
            if normalized_display in {"none", "na", "n/a", "notapplicable"}:
                return False
        # ── END FIX ──

    if field in {"ordered_item", "item_number"} and display.lower() in _ITEM_PLACEHOLDER_VALUES:
        return False

    return True

_OPTIONAL_NO_VALUE_FIELDS = {
    "nike_woven_rubber_chloroprene",
    "nike_woven_polyurethane",
    "nike_woven_leather_content",
    "nike_woven_leather_statement",
    "nike_woven_nfhs_magnetic",
    "nike_woven_ce_logo",
}

def _compare_kv(page_a, page_b):
    rows = []
    summary = {
        "total": 0,
        "matched": 0,
        "different": 0,
        "missing_in_a": 0,
        "missing_in_b": 0,
        "cross_key_matched": 0,
    }

    all_keys = set(page_a["kv_display"].keys()) | set(page_b["kv_display"].keys())

    def _get_qty_for_page(page):
            # Table Total row is most authoritative — check it first
            tbl_qty = _extract_total_row_qty(page.get("tables", []) or [])
            if tbl_qty:
                return str(tbl_qty)

            val = _collapse_spaces(page["kv_display"].get("ordered_quantity", ""))
            if not val:
                qp = _collapse_spaces(page["kv_display"].get("quantity_pcs", ""))
                if qp:
                    nums = re.findall(r'\d+', qp)
                    if len(nums) > 1:
                        val = str(sum(int(n) for n in nums))
                    elif len(nums) == 1:
                        val = nums[0]

            if val:
                return val

            tables = page.get("tables", []) or []
            size_map = _extract_size_qty_map(tables)
            size_map_total = _size_map_total(size_map)
            return val if val else (str(size_map_total) if size_map_total else "")
            # ── END FIX ──

    qty_a = _get_qty_for_page(page_a)
    qty_b = _get_qty_for_page(page_b)

    if qty_a:
        page_a["kv_display"]["ordered_quantity"] = qty_a
        page_a["kv_normalized"]["ordered_quantity"] = re.sub(r"[^0-9]+", "", qty_a)
    if qty_b:
        page_b["kv_display"]["ordered_quantity"] = qty_b
        page_b["kv_normalized"]["ordered_quantity"] = re.sub(r"[^0-9]+", "", qty_b)

    if qty_a or qty_b:
        all_keys.add("ordered_quantity")

    priority_index = {field: idx for idx, field in enumerate(PRIORITY_KV_FIELDS)}
    priority_set = set(PRIORITY_KV_FIELDS)

    def sort_key(field):
        in_priority = field in priority_set
        if in_priority:
            a_norm = page_a["kv_normalized"].get(field, "")
            b_norm = page_b["kv_normalized"].get(field, "")
            is_matched = field in page_a["kv_display"] and field in page_b["kv_display"] and a_norm == b_norm
            return (0, 0 if is_matched else 1, priority_index[field])
        return (1, 0, 0)

    sorted_keys = sorted(all_keys, key=lambda field: (*sort_key(field), field))

    print("\n" + "=" * 70)
    print("  KV COMPARISON")
    print(f"  Page A: {page_a['page']}   |   Page B: {page_b['page']}")
    print("=" * 70)
    print(f"  Total fields to compare: {len(sorted_keys)}")
    print(f"  All keys: {sorted(all_keys)}")
    print("=" * 70)

    for field in sorted_keys:

        # Skip IS NO from KV comparison
        if field == "is_no":
            continue

        # Skip fit modifier from KV comparison (handled in table attribute comparison)
        if field == "fit_modifier":
            continue

        # Skip heel drop type from KV comparison (handled in table comparison)
        if field == "heel_drop_type":
            continue

        if field in CONDITIONAL_FIELDS and field not in ALWAYS_SHOW_FIELDS:
            a_norm = page_a["kv_normalized"].get(field, "")
            b_norm = page_b["kv_normalized"].get(field, "")
            if a_norm != b_norm:
                continue

        a_display = page_a["kv_display"].get(field, "")
        b_display = page_b["kv_display"].get(field, "")
        has_a = field in page_a["kv_display"] and _has_meaningful_value(field, a_display)
        has_b = field in page_b["kv_display"] and _has_meaningful_value(field, b_display)

        
        a_norm = page_a["kv_normalized"].get(field, "") if has_a else ""
        b_norm = page_b["kv_normalized"].get(field, "") if has_b else ""

        nike_line_block_compare = (
            _collapse_spaces(page_a.get("comparison_template", "")).lower() == "nike_line_block_excel"
            or _collapse_spaces(page_b.get("comparison_template", "")).lower() == "nike_line_block_excel"
        )

        if field == "style" and nike_line_block_compare:
            continue

        if field == "fit_modifier" and nike_line_block_compare:
            if has_a:
                a_norm = _extract_fit_modifier_code(a_display)
            if has_b:
                b_norm = _extract_fit_modifier_code(b_display)

                

        if field in SKIP_IF_ONE_SIDE_MISSING_FIELDS and has_a != has_b:
            continue
        if not has_a and not has_b:
            continue

        if field in _OPTIONAL_NO_VALUE_FIELDS and has_a != has_b:
            present_norm = a_norm if has_a else b_norm
            if present_norm == "no":
                continue

        if has_a and has_b:
            status_internal = "matched" if a_norm == b_norm else "different"
        elif has_a:
            status_internal = "missing_in_b"
        else:
            status_internal = "missing_in_a"
        
        # ── FIX: partial date match (e.g. "16/jan" matches "16-jan-26") ──
        if field == "date_ordered" and has_a and has_b and status_internal == "different":
            def _daymon(v):
                parts = re.findall(r"(\d{1,2})[^a-z0-9]*([a-z]{3})", v.lower())
                if parts:
                    day, mon = parts[0]
                    return f"{int(day):02d}{mon}"
                # Handle full normalized date like "20260122"
                if re.fullmatch(r"\d{8}", v):
                    month_map = {"01":"jan","02":"feb","03":"mar","04":"apr","05":"may",
                                "06":"jun","07":"jul","08":"aug","09":"sep","10":"oct",
                                "11":"nov","12":"dec"}
                    return f"{v[6:8]}{month_map.get(v[4:6], v[4:6])}"
                return v
            if _daymon(a_norm) == _daymon(b_norm):
                status_internal = "matched"
        # ── END FIX ──

        summary["total"] += 1
        summary[status_internal] += 1

        is_priority = field in priority_set

        print(f"\n  {'[PRIORITY]' if is_priority else '[REGULAR ]'} Field: {field}")
        print(f"    A display : '{_debug_text(a_display)}'")
        print(f"    B display : '{_debug_text(b_display)}'")
        print(f"    A norm    : '{_debug_text(a_norm)}'")
        print(f"    B norm    : '{_debug_text(b_norm)}'")
        print(f"    has_a={has_a}  has_b={has_b}  status={status_internal.upper()}")

        if not (has_a and has_b) and field not in ALWAYS_SHOW_FIELDS:
            continue

        raw_key_a = page_a.get("kv_raw_keys", {}).get(field, "")
        raw_key_b = page_b.get("kv_raw_keys", {}).get(field, "")

        if raw_key_a and raw_key_b and raw_key_a.lower() != raw_key_b.lower():
            label = f"{raw_key_a} / {raw_key_b}"
        elif raw_key_a:
            label = raw_key_a
        elif raw_key_b:
            label = raw_key_b
        else:
            label = FIELD_LABELS.get(field, field.replace("_", " ").title())

        print(f"    label     : '{_debug_text(label)}'")
        print(f"    >>> ADDED TO ROWS as [{_display_status(status_internal).upper()}]")

        rows.append({
            "field": field,
            "label": label,
            "a_value": a_display,
            "b_value": b_display,
            "status": _display_status(status_internal),
            "is_priority": is_priority,
        })

    print("\n" + "-" * 70)
    print("  CROSS-KEY VALUE MATCHING")
    print("-" * 70)

    a_only = {field for field in page_a["kv_display"] if field not in page_b["kv_display"]}
    b_only = {field for field in page_b["kv_display"] if field not in page_a["kv_display"]}

    # ── SPECIAL: item_number in A matches suffix of ordered_item in B ──
    if "item_number" in a_only and "ordered_item" in page_b["kv_display"]:
        a_item_norm = page_a["kv_normalized"].get("item_number", "")
        b_ordered_display = page_b["kv_display"].get("ordered_item", "")
        b_ordered_norm = page_b["kv_normalized"].get("ordered_item", "")
        if (
            a_item_norm
            and "_" in b_ordered_display
            and re.sub(r"[^a-z0-9]+", "", b_ordered_display.split("_")[-1].lower()) == a_item_norm
        ):
            a_display = page_a["kv_display"].get("item_number", "")
            rows.append({
                "field": "item_number|ordered_item",
                "label": "Item Number / ITEM CODE",
                "a_value": a_display,
                "b_value": b_ordered_display,
                "status": "matched",
                "is_priority": False,
            })
            a_only.discard("item_number")
            summary["total"] += 1
            summary["matched"] += 1
    # ── END SPECIAL ──

    print(f"  Fields only in A: {sorted(a_only)}")
    print(f"  Fields only in B: {sorted(b_only)}")

    min_cross_key_len = 4
    b_norm_to_field = {}
    for field_b in b_only:
        if _normalize_key_text(field_b.replace("_", " ")) == "factory":
            continue
        b_norm = page_b["kv_normalized"].get(field_b, "")
        if b_norm and len(b_norm) >= min_cross_key_len and b_norm not in b_norm_to_field:
            b_norm_to_field[b_norm] = field_b

    used_b_cross = set()
    for field_a in sorted(a_only):
        if _normalize_key_text(field_a.replace("_", " ")) == "factory":
            continue
        a_norm = page_a["kv_normalized"].get(field_a, "")
        if not a_norm or len(a_norm) < min_cross_key_len:
            print(f"\n  [CROSS] Field A '{field_a}' norm='{a_norm}' -> SKIPPED (too short or empty)")
            continue

        matched_field_b = b_norm_to_field.get(a_norm)

        # ── SUFFIX MATCH: a_norm matches the suffix of b_norm after underscore ──
        if not matched_field_b:
            for b_norm, field_b in b_norm_to_field.items():
                if field_b in used_b_cross:
                    continue
                b_display = page_b["kv_display"].get(field_b, "")
                if "_" in b_display:
                    suffix = re.sub(r"[^a-z0-9]+", "", b_display.split("_")[-1].lower())
                    if suffix == a_norm:
                        matched_field_b = field_b
                        break
        # ── END SUFFIX MATCH ──

        if not matched_field_b or matched_field_b in used_b_cross:
            print(f"\n  [CROSS] Field A '{field_a}' norm='{a_norm}' -> NO MATCH in B")
            continue

        raw_key_a = page_a.get("kv_raw_keys", {}).get(field_a, "")
        raw_key_b = page_b.get("kv_raw_keys", {}).get(matched_field_b, "")

        if raw_key_a and raw_key_b:
            label = f"{raw_key_a} / {raw_key_b}"
        elif raw_key_a:
            label = raw_key_a
        elif raw_key_b:
            label = raw_key_b
        else:
            label = f"{field_a} / {matched_field_b}"

        a_display = page_a["kv_display"].get(field_a, "")
        b_display = page_b["kv_display"].get(matched_field_b, "")

        print("\n  [CROSS] MATCHED!")
        print(f"    A field='{field_a}'  B field='{matched_field_b}'")
        print(f"    A value='{a_display}'  B value='{b_display}'")
        print(f"    shared norm='{a_norm}'")
        print(f"    label='{label}'")

        rows.append({
            "field": f"{field_a}|{matched_field_b}",
            "label": label,
            "a_value": a_display,
            "b_value": b_display,
            "status": "matched",
            "is_priority": False,
        })

        summary["missing_in_b"] -= 1
        summary["total"] -= 1
        summary["cross_key_matched"] += 1
        used_b_cross.add(matched_field_b)

    print("\n" + "=" * 70)
    print("  KV COMPARISON FINAL SUMMARY")
    print("=" * 70)
    print(f"  Total fields       : {summary['total']}")
    print(f"  Matched            : {summary['matched']}")
    print(f"  Different          : {summary['different']}")
    print(f"  Missing in A       : {summary['missing_in_a']}")
    print(f"  Missing in B       : {summary['missing_in_b']}")
    print(f"  Cross-key matched  : {summary['cross_key_matched']}")
    print("\n  --- ALL KV ROWS RETURNED ---")
    print(f"  Total rows in output: {len(rows)}")
    for index, row in enumerate(rows):
        status_icon = {"matched": "x", "different": "!", "missing": "?"}.get(row["status"], " ")
        print(f"  [{index + 1:02d}] {status_icon} [{row['status'].upper():10s}] "
              f"{'[P]' if row['is_priority'] else '   '} field={row['field']}")
        print(f"         label  : {_debug_text(row['label'])}")
        print(f"         A value: '{_debug_text(row['a_value'])}'")
        print(f"         B value: '{_debug_text(row['b_value'])}'")
    print("=" * 70 + "\n")

    return rows, summary
