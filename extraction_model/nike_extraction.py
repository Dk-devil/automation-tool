import re

import pdfplumber


def _normalize_positioned_word_text(text: str) -> str:
    text = str(text or "")
    if text in _POSITIONED_COLON_GLYPHS:
        return ":"
    if text in _POSITIONED_RPAREN_GLYPHS:
        return ")"
    return text


def _join_positioned_words(
    words,
    gap_threshold: float = 1.0,
    line_tolerance: float = 1.5,
    punctuation_y_tolerance: float = 4.0,
) -> str:
    """Rebuild text from positioned words/chars while preserving visible word gaps and rows."""
    if not words:
        return ""

    ordered = sorted(words, key=lambda w: (float(w["top"]), float(w["x0"])))
    line_groups = []

    for word in ordered:
        text = _normalize_positioned_word_text(word.get("text"))
        if not text:
            continue

        top = float(word.get("top", 0))
        x0 = float(word.get("x0", 0))
        is_punctuation = text in {":", ")"}
        is_left_list_marker = bool(re.fullmatch(r"\d+,?", text)) and x0 < 140
        is_flexible_marker = is_punctuation or is_left_list_marker
        best_idx = None
        best_delta = None

        for idx, group in enumerate(line_groups):
            delta = abs(top - group["top"])
            tolerance = punctuation_y_tolerance if is_flexible_marker else line_tolerance
            if delta <= tolerance and (best_delta is None or delta < best_delta):
                best_idx = idx
                best_delta = delta

        if best_idx is None:
            line_groups.append({"top": top, "words": [dict(word, text=text)]})
        else:
            line_groups[best_idx]["words"].append(dict(word, text=text))
            if not is_flexible_marker:
                group_words = line_groups[best_idx]["words"]
                non_punct_tops = [
                    float(w.get("top", 0))
                    for w in group_words
                    if str(w.get("text") or "") not in {":", ")"}
                    and not (
                        re.fullmatch(r"\d+,?", str(w.get("text") or ""))
                        and float(w.get("x0", 0)) < 140
                    )
                ]
                if non_punct_tops:
                    line_groups[best_idx]["top"] = sum(non_punct_tops) / len(non_punct_tops)

    lines = []
    for group in sorted(line_groups, key=lambda g: g["top"]):
        parts = []
        prev_x1 = None

        for word in sorted(group["words"], key=lambda w: float(w["x0"])):
            text = _normalize_positioned_word_text(word.get("text"))
            if not text:
                continue
            x0 = float(word.get("x0", 0))
            x1 = float(word.get("x1", x0))
            if prev_x1 is not None and x0 - prev_x1 > gap_threshold:
                parts.append(" ")
            parts.append(text)
            prev_x1 = max(prev_x1, x1) if prev_x1 is not None else x1

        line_text = "".join(parts)
        line_text = re.sub(r"\s+([:;,.#/@)-])", r"\1", line_text)
        line_text = re.sub(r"([(/@#])\s+", r"\1", line_text)
        line_text = re.sub(r"\s+", " ", line_text).strip()
        if line_text:
            lines.append(line_text)

    return "\n".join(lines)


def _extract_positioned_text_lines(page, gap_threshold: float = 0.1) -> list:
    words = page.extract_words(
        use_text_flow=False,
        x_tolerance=2,
        y_tolerance=2,
        keep_blank_chars=False,
    )
    text = _join_positioned_words(words, gap_threshold=gap_threshold)
    return [line.strip() for line in text.splitlines() if line.strip()]


def _is_order_creation_form_text(text: str) -> bool:
    compact = re.sub(r"\s+", " ", str(text or "")).casefold()
    return "order creation form" in compact and "sales order line" in compact


def _words_in_band(words, x0, x1):
    return [w for w in words if x0 <= w["x0"] < x1]


def _norm_key_token(key: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(key).lower())


def _sorted_page_text_lines(full_text, page):
    page_lines = full_text.get(page, {}) if isinstance(full_text, dict) else {}
    if not isinstance(page_lines, dict):
        return []

    def _line_key(item):
        k = str(item[0])
        m = re.search(r"(\d+)", k)
        return int(m.group(1)) if m else 10**9

    ordered = sorted(page_lines.items(), key=_line_key)
    return [str(v).strip() for _, v in ordered if str(v).strip()]


def _clean_cell_text(value):
    return re.sub(r"\s+", " ", str(value or "").replace("\n", " ")).strip()


def _normalize_size_value(value):
    text = str(value or "").strip().upper()
    text = re.sub(r"\s+", " ", text)
    return text


def _is_col_layout_table(table):
    if not isinstance(table, list) or not table or not isinstance(table[0], dict):
        return False
    keys = list(table[0].keys())
    return all(re.match(r"^COL_\d+$", str(k)) for k in keys)


def _sorted_col_keys(row_dict):
    def _idx(k):
        m = re.search(r"(\d+)", str(k))
        return int(m.group(1)) if m else 10**9
    return sorted(list(row_dict.keys()), key=_idx)


def _debug_raw_pdf_source(title: str, payload) -> None:
    print(f"[RAW PDF SOURCE] {title}: {payload}")



def _is_nike_woven_order_text(text: str) -> bool:
    text_lower = str(text or "").lower()
    return (
        "nike woven" in text_lower
        and "compulsory fields" in text_lower
        and ("form(equipment)" in text_lower or "form(apparel)" in text_lower)
    )

def _extract_nike_equipment_header_kv_from_page(page) -> list:
    """
    Recover the Nike Woven Equipment top form from word coordinates.

    In converted PDFs this area is visually correct but pdfplumber's plain text
    can interleave hidden lookup text and split labels into character streams.
    Coordinate bands are more reliable for the header above *Compulsory Fields*.
    """
    raw_text = page.extract_text() or ""
    if not _is_nike_woven_order_text(raw_text):
        return []

    words = page.extract_words(
        use_text_flow=False,
        x_tolerance=2,
        y_tolerance=3,
        keep_blank_chars=False,
    )
    if not words:
        return []

    page_width = float(page.width or 1190)
    useful_words = [
        w for w in words
        if 125 <= w["top"] <= 260 and w["x0"] < page_width * 0.95
    ]
    if not useful_words:
        return []

    row_groups = {}
    for word in useful_words:
        row_key = round(word["top"] / 6) * 6
        row_groups.setdefault(row_key, []).append(word)

    bands = {
        "bill_label": (page_width * 0.05, page_width * 0.18),
        "bill_value": (page_width * 0.18, page_width * 0.36),
        "ship_label": (page_width * 0.36, page_width * 0.48),
        "ship_value": (page_width * 0.48, page_width * 0.72),
        "right_label": (page_width * 0.72, page_width * 0.84),
        "right_value": (page_width * 0.84, page_width * 0.95),
    }

    rows = []
    for row_key in sorted(row_groups):
        row_words = row_groups[row_key]
        row = {
            name: _join_positioned_words(_words_in_band(row_words, *band))
            for name, band in bands.items()
        }
        row["all"] = _join_positioned_words(row_words)
        rows.append(row)

    right_key_map = {
        "date": "Date",
        "page": "Page",
        "request ship date": "Request Ship Date",
        "ship mode & a/c#": "Ship mode & A/C#",
        "special instruction": "Special Instruction",
        "csr": "CSR",
    }
    party_key_map = {
        "company name": "Company name",
        "address": "Address",
        "country": "Country",
        "contact person": "Contact person",
        "email": "Email",
        "phone#": "Phone#",
        "fax#": "Fax#",
    }

    recovered = []
    side_last = {"bill": None, "ship": None}
    bill_open = ship_open = False

    def _append_kv(key, value):
        value = str(value or "").strip()
        if not key or not value:
            return None
        recovered.append({key: value})
        return len(recovered) - 1

    def _append_to_existing(index, value):
        value = str(value or "").strip()
        if index is None or not value:
            return
        item = recovered[index]
        key = next(iter(item))
        item[key] = f"{item[key]} {value}".strip()

    for row in rows:
        all_text_lower = row["all"].lower()
        if "bill to" in all_text_lower:
            bill_open = True
        if "ship to" in all_text_lower:
            ship_open = True

        for side, prefix in (("bill", "Bill To"), ("ship", "Ship To")):
            label = row[f"{side}_label"].strip(" :")
            value = row[f"{side}_value"].strip(" :")
            if not label and value and side_last.get(side) is not None:
                last_key, last_index = side_last[side]
                if last_key.endswith(" Address"):
                    _append_to_existing(last_index, value)
                continue
            if not label or not value:
                continue

            label_norm = re.sub(r"\s+", " ", label).lower()
            key_suffix = party_key_map.get(label_norm)
            if key_suffix:
                key = f"{prefix} {key_suffix}"
                side_last[side] = (key, _append_kv(key, value))

        right_label = row["right_label"].strip(" :")
        right_value = row["right_value"].strip(" :")
        right_norm = re.sub(r"\s+", " ", right_label).lower()
        right_key = right_key_map.get(right_norm)
        if right_key and right_value:
            _append_kv(right_key, right_value)

    if (bill_open or ship_open) and recovered:
        _debug_raw_pdf_source("Nike equipment header KV recovered from word coordinates", recovered)

    return recovered

# ─────────────────────────────────────────────────────────────
# CHINESE KEY TRANSLATION + LINE SPLITTING
# ─────────────────────────────────────────────────────────────
def _trim_nike_woven_kv_lines(line_items: list) -> list:
    """Keep Nike header KV parsing out of the order table body."""
    if not line_items or not _is_nike_woven_order_text("\n".join(map(str, line_items))):
        return line_items

    trimmed = []
    for line in line_items:
        line_text = str(line)
        if (
            re.search(r"\*\s*Compulsory\s+Fields\s*\*", line_text, re.IGNORECASE)
            or re.search(r"\bBILL\s+TO\s*:\s*SHIP\s+TO\s*:", line_text, re.IGNORECASE)
        ):
            break
        trimmed.append(line)
    return trimmed


def _is_nike_woven_col_table(tbl: list) -> bool:
    """True if this is a Nike woven order COL_* table (each page = separate order)."""
    if not isinstance(tbl, list) or not tbl or not isinstance(tbl[0], dict):
        return False
    if not all(re.match(r"^COL_\d+$", str(k), re.IGNORECASE) for k in tbl[0].keys()):
        return False
    all_vals = " ".join(
        str(v).lower()
        for row in tbl if isinstance(row, dict)
        for v in row.values()
    )
    return any(marker in all_vals for marker in (
        "compulsory field", "woven size label", "garment style", "item code", "season code"
    ))

# ── main function ─────────────────────────────────────────────────────────────


_NIKE_SIZE_TOKENS = {
    "XXS", "XS", "S", "M", "L", "XL", "XXL", "XXXL",
    "2XL", "3XL", "4XL", "5XL", "6XL", "7XL",
}

_NIKE_WOVEN_HEADERS = [
    "Item code",
    "Season code",
    "Garment Style",
    "Country of Origin",
    "Size matrix/Performance matrix#",
    "Inseam Style",
    "Size",
    "Quantity (pcs)",
    "Fit Modifier",
]

_NIKE_WOVEN_ITEM_RE = re.compile(
    r"^(?P<item>[A-Z0-9]{3,})\s+"
    r"(?P<season>[A-Z]{2}\d{2})\s+"
    r"(?P<style>.+?)\s+"
    r"(?P<country>THAILAND|CHINA|VIETNAM|INDONESIA|CAMBODIA|TURKEY|INDIA|BANGLADESH|SRI LANKA|MALAYSIA|PHILIPPINES)\s+"
    r"(?P<matrix>\d{3,})"
    r"(?:\s+(?P<inseam>REGULAR|SHORT|LONG|TALL))?\b",
    re.IGNORECASE,
)
_NIKE_WOVEN_SIZE_RE = re.compile(
    r"^(?P<size>XXS|XS|S|M|L|XL|XXL|XXXL|2XL|3XL|4XL|5XL|6XL|7XL)\s+(?P<qty>\d+)\b",
    re.IGNORECASE,
)



def _is_nike_size_token(value: str) -> bool:
    size = _normalize_size_value(value).upper()
    if size in _NIKE_SIZE_TOKENS:
        return True

    # Nike woven size matrices can expose tall-size codes like XLTT/MTT.
    # Treat a regular alpha size with a TT suffix as a real size row so the
    # whole order block is not mistaken for an empty template.
    if re.fullmatch(r"(?:XXS|XS|S|M|L|XL|XXL|XXXL|[2-7]XL)TT", size):
        return True

    return False

def _is_nike_woven_order_pdf(full_text: dict) -> bool:
    if not isinstance(full_text, dict):
        return False
    joined = "\n".join(
        str(line)
        for page_lines in full_text.values()
        if isinstance(page_lines, dict)
        for line in page_lines.values()
    ).upper()
    return (
        "NIKE WOVEN ORDER FORM" in joined
        and "COMPULSORY FIELD FOR WOVEN SIZE LABEL" in joined
    )


_NIKE_WOVEN_BELOW_POINT_KEYS = {
    "rubber": "IM#3111-TA/IM#3222-TA - Rubber/Chloroprene Rubber",
    "polyurethane": "IM#3111-TA/IM#3222-TA - Polyurethane (PU)",
    "leather": "IM#3111-TA/IM#3222-TA - Cow/Pig/Goatskin/Leather",
    "leather_statement": "IM#3111-TA/IM#3222-TA - Leather Statement",
    "nfhs_magnetic": "IM#3111-TA - NFHS/NCAA/Magnetic",
    "ce_logo": "IM#3111-TA - CE Logo",
}


def _clean_nike_woven_below_point_value(text: str) -> str:
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    text = text.replace("\u201c", '"').replace("\u201d", '"').replace("\u2018", "'").replace("\u2019", "'")
    text = re.sub(r"\s*/\s*", "/", text)
    text = re.sub(r"^\s*\|\s*", "", text)
    text = re.sub(r"\s*\|\s*$", "", text)
    text = re.sub(r"\s+Order\s+type\b.*$", "", text, flags=re.IGNORECASE).strip()
    text = re.sub(r"\s+Bulk\s+order\b.*$", "", text, flags=re.IGNORECASE).strip()
    text = re.sub(r"\s*\|\s*(?:Order\s+type|Bulk\s+order)\b.*$", "", text, flags=re.IGNORECASE).strip()
    return text


def _extract_nike_woven_below_points_from_lines(lines: list) -> dict:
    cleaned_lines = [
        _clean_nike_woven_below_point_value(line)
        for line in (lines or [])
        if _clean_nike_woven_below_point_value(line)
    ]
    values = {}

    def is_prompt(text):
        low = str(text or "").lower()
        return (
            "pls select below" in low
            or "please select" in low
            or "for content" in low
            or low.startswith("below ")
            or low.startswith("for im#3046")
            or low.startswith("*product name")
            or low.startswith("*manufacturing date")
            or low.startswith("*alpha size")
            or low in {"symbol", "(optional)", "optional"}
        )

    def next_answer_after(start_idx):
        for candidate in cleaned_lines[start_idx + 1:start_idx + 5]:
            if is_prompt(candidate):
                continue
            return candidate
        return ""

    for idx, line in enumerate(cleaned_lines):
        upper = line.upper()
        lower = line.lower()

        if "CHLOROPRENE RUBBER" in upper and "FOR CONTENT" in upper and "rubber" not in values:
            values["rubber"] = next_answer_after(idx)
            continue

        if "POLYURETHANE" in upper and "FOR CONTENT" in upper and "polyurethane" not in values:
            answer = next_answer_after(idx)
            height_match = re.match(r"^\*?\s*Height\s*:?\s*(.+)$", answer, re.IGNORECASE)
            values["polyurethane"] = height_match.group(1).strip() if height_match else answer
            continue

        if lower.startswith("*height") and "polyurethane" not in values:
            match = re.match(r"^\*?\s*Height\s*:?\s*(.+)$", line, re.IGNORECASE)
            if match:
                values["polyurethane"] = match.group(1).strip()
            continue

        if lower.startswith("*waist") and "leather" not in values:
            match = re.match(r"^\*?\s*Waist\s*:?\s*(.+)$", line, re.IGNORECASE)
            if match:
                values["leather"] = match.group(1).strip()
            continue

        if "LEATHER STATEMENT" in upper and "leather_statement" not in values:
            values["leather_statement"] = next_answer_after(idx)
            continue

        if "MAGNETIC" in upper and "SYMBOL" in upper and "nfhs_magnetic" not in values:
            values["nfhs_magnetic"] = next_answer_after(idx)
            continue

        if (
            ("PRINT NFHS" in upper or "DO NOT PRINT NFHS" in upper)
            and "nfhs_magnetic" not in values
            and "SPECIFICATION" not in upper
            and not is_prompt(line)
        ):
            values["nfhs_magnetic"] = line
            continue

        if "CE LOGO" in upper and "ce_logo" not in values:
            values["ce_logo"] = next_answer_after(idx)
            continue

    return {
        key: _clean_nike_woven_below_point_value(value)
        for key, value in values.items()
        if _clean_nike_woven_below_point_value(value)
        and not is_prompt(_clean_nike_woven_below_point_value(value))
    }


def _extract_nike_woven_below_points_from_pdf(pdf_path: str, full_text: dict) -> dict:
    """
    Recover the small filled selection boxes above the Nike woven line table.

    The text layer interleaves these boxes with the IM#3046 table and the order
    table header, so this uses the fixed template coordinates after confirming
    that the page is the Nike woven order form.
    """
    joined_text = "\n".join(
        str(line)
        for page_lines in (full_text or {}).values()
        if isinstance(page_lines, dict)
        for line in page_lines.values()
    ).upper()
    is_supported_form = (
        _is_nike_woven_order_pdf(full_text)
        or (
            "ENIJR286" in joined_text.replace(" ", "")
            and "LABEL ORDER FORM" in joined_text
            and "BELOW 4 POINTS FORIM#3111-TA" in joined_text
        )
    )
    if not pdf_path or not is_supported_form:
        return {}

    def words_text_in_box(page, x0, top, x1, bottom):
        words = page.extract_words(
            use_text_flow=False,
            x_tolerance=2,
            y_tolerance=3,
            keep_blank_chars=False,
        )
        selected = [
            w for w in words
            if x0 <= float(w.get("x0", 0)) <= x1
            and top <= float(w.get("top", 0)) <= bottom
        ]
        if not selected:
            return ""

        row_groups = {}
        for word in selected:
            row_key = round(float(word["top"]) / 4) * 4
            row_groups.setdefault(row_key, []).append(word)

        lines = []
        for row_key in sorted(row_groups):
            lines.append(_join_positioned_words(row_groups[row_key], gap_threshold=0.1))
        return _clean_nike_woven_below_point_value(" ".join(line for line in lines if line))

    out = {}
    try:
        with pdfplumber.open(pdf_path) as pdf:
            for page_number, page in enumerate(pdf.pages, start=1):
                page_key = f"page_{page_number}"
                page_lines = _sorted_page_text_lines(full_text, page_key)
                raw_page_text = page.extract_text() or ""
                raw_page_lines = [line.strip() for line in raw_page_text.split("\n") if line.strip()]
                source_lines = raw_page_lines or page_lines
                page_text = "\n".join(source_lines or page_lines).upper()
                if "BELOW 4 POINTS FORIM#3111-TA" not in page_text:
                    continue

                rows = []
                values = _extract_nike_woven_below_points_from_lines(source_lines)
                fallback_values = {
                    "rubber": words_text_in_box(page, 400, 298, 535, 313),
                    "polyurethane": words_text_in_box(page, 410, 330, 505, 341),
                    "leather": words_text_in_box(page, 410, 372, 505, 383),
                    "leather_statement": words_text_in_box(page, 485, 397, 525, 409),
                    "nfhs_magnetic": words_text_in_box(page, 45, 443, 220, 455),
                    "ce_logo": words_text_in_box(page, 120, 472, 145, 484),
                }
                for key, value in fallback_values.items():
                    values.setdefault(key, value)
                for key, label in _NIKE_WOVEN_BELOW_POINT_KEYS.items():
                    value = values.get(key, "")
                    if value:
                        rows.append({"key": label, "value": value})

                if rows:
                    out[page_key] = rows
    except Exception as exc:
        print(f"[NIKE WOVEN BELOW POINTS] extraction skipped: {exc}")

    return out



def _extract_nike_woven_tables_from_full_text(full_text: dict, pdf_path: str = None) -> dict:
    """
    Build clean Nike woven size-label order tables from the text layer.

    Camelot extracts this template's bordered grid correctly enough for Excel,
    but the generic cleaner leaves the main table under COL_* keys. The text
    layer carries the logical order row and size/quantity rows consistently.
    """
    if not _is_nike_woven_order_pdf(full_text):
        return {}

    raw_pages = {}
    if pdf_path:
        try:
            with pdfplumber.open(pdf_path) as pdf:
                for page_number, page_obj in enumerate(pdf.pages, start=1):
                    raw_text = page_obj.extract_text() or ""
                    raw_pages[f"page_{page_number}"] = [
                        line.strip() for line in raw_text.split("\n") if line.strip()
                    ]
        except Exception:
            raw_pages = {}

    out = {}
    page_keys = set(full_text.keys()) | set(raw_pages.keys())
    for page in sorted(page_keys, key=lambda k: int(re.sub(r"\D", "", str(k)) or 0)):
        lines = raw_pages.get(page) or _sorted_page_text_lines(full_text, page)
        if not lines:
            continue

        size_rows = []
        item_ctx = None
        total_qty = ""
        page_has_woven_table = False

        for line in lines:
            text = re.sub(r"\s+", " ", str(line or "")).strip()
            if not text:
                continue

            if "COMPULSORY FIELD FOR WOVEN SIZE LABEL" in text.upper():
                page_has_woven_table = True

            size_match = _NIKE_WOVEN_SIZE_RE.match(text)
            if size_match:
                size_rows.append({
                    "Size": size_match.group("size").upper(),
                    "Quantity (pcs)": size_match.group("qty"),
                })
                continue

            item_match = _NIKE_WOVEN_ITEM_RE.match(text)
            if item_match:
                # Flush previous block before starting a new one
                if item_ctx and size_rows:
                    flush_rows = []
                    for size_row in size_rows:
                        row = {header: "" for header in _NIKE_WOVEN_HEADERS}
                        row.update(item_ctx)
                        row["Size"] = size_row["Size"]
                        row["Quantity (pcs)"] = size_row["Quantity (pcs)"]
                        flush_rows.append(row)
                    if total_qty:
                        total_row = {header: "" for header in _NIKE_WOVEN_HEADERS}
                        total_row["Size"] = "Total"
                        total_row["Quantity (pcs)"] = total_qty
                        flush_rows.append(total_row)
                    out.setdefault(page, []).append(flush_rows)
                # Reset for new block
                size_rows = []
                total_qty = ""
                item_ctx = {
                    "Item code": item_match.group("item"),
                    "Season code": item_match.group("season").upper(),
                    "Garment Style": re.sub(r"\s+", " ", item_match.group("style")).strip().upper(),
                    "Country of Origin": item_match.group("country").upper(),
                    "Size matrix/Performance matrix#": item_match.group("matrix"),
                    "Inseam Style": (item_match.group("inseam") or "").upper(),
                    "Fit Modifier": "",
                }
                continue

            total_match = re.search(r"\bTotal\s*:\s*(\d+)\b", text, re.IGNORECASE)
            if total_match and total_match.group(1) != "0" and not total_qty:
                total_qty = total_match.group(1)

            matrix_match = re.search(r"Size matrix/Performance matrix#\s*(\d+)", text, re.IGNORECASE)
            if matrix_match and item_ctx and not item_ctx.get("Size matrix/Performance matrix#"):
                item_ctx["Size matrix/Performance matrix#"] = matrix_match.group(1)

            inseam_match = re.search(r"\bInseam Style\s*:\s*(REGULAR|SHORT|LONG|TALL)\b", text, re.IGNORECASE)
            if inseam_match and item_ctx:
                item_ctx["Inseam Style"] = inseam_match.group(1).upper()

        if not page_has_woven_table or not item_ctx or not size_rows:
            continue

        rows = []
        for size_row in size_rows:
            row = {header: "" for header in _NIKE_WOVEN_HEADERS}
            row.update(item_ctx)
            row["Size"] = size_row["Size"]
            row["Quantity (pcs)"] = size_row["Quantity (pcs)"]
            rows.append(row)

        if total_qty:
            total_row = {header: "" for header in _NIKE_WOVEN_HEADERS}
            total_row["Size"] = "Total"
            total_row["Quantity (pcs)"] = total_qty
            rows.append(total_row)

        out.setdefault(page, []).append(rows)

    return out


def _promote_embedded_nike_header_table(table):
    if not _is_col_layout_table(table):
        return table

    for idx, row in enumerate(table):
        if not isinstance(row, dict):
            continue

        col_keys = _sorted_col_keys(row)
        values = [_clean_cell_text(row.get(key, "")) for key in col_keys]
        joined = " ".join(values).upper()
        if "ITEM CODE" not in joined or "SEASON" not in joined or "QUANTITY" not in joined:
            continue

        headers = []
        seen = {}
        for key, value in zip(col_keys, values):
            header = value or str(key)
            if header in seen:
                seen[header] += 1
                header = f"{header}_{seen[header]}"
            else:
                seen[header] = 1
            headers.append(header)

        promoted = []
        for data_row in table[idx + 1:]:
            if not isinstance(data_row, dict):
                continue
            out_row = {}
            for key, header in zip(col_keys, headers):
                out_row[header] = data_row.get(key, "")
            if any(_clean_cell_text(v) for v in out_row.values()):
                promoted.append(out_row)

        return promoted or table

    return table

def _find_nike_main_size_keys(table):
    if not isinstance(table, list) or not table or not isinstance(table[0], dict):
        return None

    keys = list(table[0].keys())
    joined_keys = " ".join(str(k).upper() for k in keys)
    if "ITEM CODE" not in joined_keys or "SEASON" not in joined_keys:
        return None

    size_key = None
    qty_key = None
    for key in keys:
        nk = _norm_key_token(key)
        if not size_key and "size" in nk and "matrix" not in nk and "performance" not in nk:
            size_key = key
        if not qty_key and ("quantity" in nk or nk == "qty"):
            qty_key = key

    if size_key and qty_key:
        return size_key, qty_key
    return None

def _extract_nike_size_continuation_rows(table):
    if not _is_col_layout_table(table):
        return []

    rows = []
    for row in table:
        if not isinstance(row, dict):
            continue
        keys = _sorted_col_keys(row)
        for idx, key in enumerate(keys[:-1]):
            size = _normalize_size_value(row.get(key, "")).upper()
            qty = _clean_cell_text(row.get(keys[idx + 1], ""))
            if _is_nike_size_token(size) and re.fullmatch(r"\d+", qty):
                rows.append((size, qty))
                break
            if size.lower().startswith("total"):
                if re.fullmatch(r"\d+", qty):
                    rows.append(("Total", qty))
                else:
                    for j in range(idx + 2, len(keys)):
                        q = _clean_cell_text(row.get(keys[j], ""))
                        if re.fullmatch(r"\d+", q):
                            rows.append(("Total", q))
                            break
                break
    return rows

def _nike_table_has_size_data(table, size_key, qty_key):
    if not isinstance(table, list):
        return False
    for row in table:
        if not isinstance(row, dict):
            continue
        size = _normalize_size_value(row.get(size_key, "")).upper()
        qty = _clean_cell_text(row.get(qty_key, ""))
        if _is_nike_size_token(size) and re.fullmatch(r"\d+", qty):
            return True
    return False

def _merge_nike_size_continuation_tables(tables_by_page: dict) -> dict:
    if not isinstance(tables_by_page, dict):
        return tables_by_page

    out = {}
    for page, tables in tables_by_page.items():
        if not isinstance(tables, list):
            out[page] = tables
            continue

        merged = []
        active_main = None
        active_keys = None

        for table in tables:
            table = _promote_embedded_nike_header_table(table)
            main_keys = _find_nike_main_size_keys(table)
            if main_keys:
                if not _nike_table_has_size_data(table, main_keys[0], main_keys[1]):
                    continue
                merged.append(table)
                active_main = table
                active_keys = main_keys
                continue

            continuation = _extract_nike_size_continuation_rows(table)
            if active_main is not None and active_keys and len(continuation) >= 1:
                size_key, qty_key = active_keys
                existing = {
                    _normalize_size_value(row.get(size_key, "")).upper()
                    for row in active_main
                    if isinstance(row, dict)
                }
                template_keys = list(active_main[0].keys()) if active_main and isinstance(active_main[0], dict) else []
                for size, qty in continuation:
                    if size.upper() in existing:
                        continue
                    new_row = {key: "" for key in template_keys}
                    new_row[size_key] = size
                    new_row[qty_key] = qty
                    active_main.append(new_row)
                    existing.add(size.upper())
                continue

            merged.append(table)

        out[page] = merged

    return out

_NIKE_APPAREL_UPC_HEADERS = [
    "PART #",
    "Description",
    "Qty",
    "Price / Kit (Ex-factory HK)",
    "TOTAL (US$)",
]
_NIKE_APPAREL_UPC_PART_RE = re.compile(r"^(?:25HNRFID\S*|20HNRFID\S*|10F\d+)$", re.IGNORECASE)
_NIKE_APPAREL_UPC_QTY_RE = re.compile(
    r"^(?P<desc>.*?)(?P<qty>\d+)\s+kit\(s\)\s+(?P<price>[\d,]+)\s+(?P<total>US\$[\d,.]+)\s*$",
    re.IGNORECASE,
)


def _is_nike_apparel_upc_text(text: str) -> bool:
    up = str(text or "").upper()
    return "NIKE APPAREL" in up and "ADTP1 PRINTER" in up and "UPC" in up


def _is_nike_apparel_upc_pdf(full_text: dict) -> bool:
    if not isinstance(full_text, dict):
        return False
    joined = "\n".join(
        str(line)
        for page_lines in full_text.values()
        if isinstance(page_lines, dict)
        for line in page_lines.values()
    )
    return _is_nike_apparel_upc_text(joined)


def _nike_upc_row(part="", desc="", qty="", price="", total=""):
    return {
        "PART #": str(part or "").strip(),
        "Description": re.sub(r"\s+", " ", str(desc or "")).strip(),
        "Qty": str(qty or "").strip(),
        "Price / Kit (Ex-factory HK)": str(price or "").strip(),
        "TOTAL (US$)": str(total or "").strip(),
    }


def _normalize_nike_upc_price_desc(text: str) -> str:
    raw = re.sub(r"\s+", " ", str(text or "")).strip()
    raw = raw.replace("US$10.5/ Mpcs", "US$10.5/ Mpcs")
    if "reference only" not in raw.lower():
        raw = f"{raw} reference only)"
    raw = raw.replace("(for reference only)", "(for reference only)")
    raw = re.sub(r"\(for\s+reference only\)", "(for reference only)", raw, flags=re.IGNORECASE)
    return raw


def _extract_nike_apparel_upc_tables(pdf_path: str) -> dict:
    """Build the ADTP1 UPC order table as logical rows, preserving page-break continuations."""
    rows = []
    started = False

    def _is_footer(line: str) -> bool:
        return "A Subsidiary of Avery Dennison Corporation" in line

    def _is_non_table_note(line: str) -> bool:
        up = line.upper()
        return (
            up.startswith("REMARKS")
            or up.startswith("LEADTIME:")
            or up.startswith("PRICES ABOVE")
            or up.startswith("ALL PRICES")
            or up.startswith("PLEASE DOWNLOAD")
            or up.startswith("DISCLAIMER")
            or up.startswith("RECOMMEND")
            or up.startswith("END CUSTOMERS")
        )

    try:
        with pdfplumber.open(pdf_path) as pdf:
            for page in pdf.pages:
                text = page.extract_text() or ""
                if not _is_nike_apparel_upc_text(text) and not started:
                    continue

                lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
                i = 0
                while i < len(lines):
                    line = lines[i].strip()
                    if not line or _is_footer(line):
                        i += 1
                        continue

                    if not started:
                        if re.match(r"^\d+MM\s*\(W\)", line):
                            started = True
                        else:
                            i += 1
                            continue

                    if _is_non_table_note(line):
                        break

                    if line in {"PART # Description Qty", "(Ex-factory HK) (US$)", "Price / Kit TOTAL"}:
                        i += 1
                        continue

                    if re.match(r"^\d+MM\s*\(W\)", line):
                        rows.append(_nike_upc_row(desc=line))
                        i += 1
                        continue

                    if line == "Kit Contains:":
                        rows.append(_nike_upc_row(desc=line))
                        i += 1
                        continue

                    if line.startswith("Label:"):
                        rows.append(_nike_upc_row(desc=line))
                        i += 1
                        continue

                    if line.startswith("Ink:"):
                        rows.append(_nike_upc_row(desc=line))
                        i += 1
                        continue

                    if line.startswith("Item use for"):
                        desc = line
                        j = i + 1
                        qty_match = _NIKE_APPAREL_UPC_QTY_RE.match(desc)
                        while not qty_match and j < len(lines):
                            nxt = lines[j].strip()
                            if not nxt or _is_footer(nxt):
                                j += 1
                                continue
                            if (
                                _NIKE_APPAREL_UPC_PART_RE.match(nxt)
                                or nxt.startswith("Price per")
                                or nxt.startswith("Label:")
                                or nxt.startswith("Ink:")
                                or nxt == "Kit Contains:"
                                or re.match(r"^\d+MM\s*\(W\)", nxt)
                            ):
                                break
                            combined = f"{desc} {nxt}".strip()
                            maybe_qty = _NIKE_APPAREL_UPC_QTY_RE.match(combined)
                            if maybe_qty:
                                desc = combined
                                qty_match = maybe_qty
                                j += 1
                                break
                            desc = combined
                            j += 1

                        if qty_match:
                            clean_desc = qty_match.group("desc").strip()
                            rows.append(_nike_upc_row(
                                desc=clean_desc,
                                qty=f"{qty_match.group('qty')} kit(s)",
                                price=qty_match.group("price"),
                                total=qty_match.group("total"),
                            ))
                            i = j
                        else:
                            rows.append(_nike_upc_row(desc=desc))
                            i += 1
                        continue

                    qty_match = _NIKE_APPAREL_UPC_QTY_RE.match(line)
                    if qty_match:
                        rows.append(_nike_upc_row(
                            desc=qty_match.group("desc"),
                            qty=f"{qty_match.group('qty')} kit(s)",
                            price=qty_match.group("price"),
                            total=qty_match.group("total"),
                        ))
                        i += 1
                        continue

                    if line.startswith("Price per"):
                        part = ""
                        desc_parts = [line]
                        j = i + 1
                        while j < len(lines) and j <= i + 4:
                            nxt = lines[j].strip()
                            if _NIKE_APPAREL_UPC_PART_RE.match(nxt) and nxt.upper().startswith("20HNRFID"):
                                part = nxt
                                j += 1
                                continue
                            if "reference only" in nxt.lower():
                                desc_parts.append(nxt)
                                j += 1
                                break
                            if part and _NIKE_APPAREL_UPC_PART_RE.match(nxt):
                                break
                            j += 1
                        rows.append(_nike_upc_row(part=part, desc=_normalize_nike_upc_price_desc(" ".join(desc_parts))))
                        i = j
                        continue

                    if _NIKE_APPAREL_UPC_PART_RE.match(line):
                        rows.append(_nike_upc_row(part=line))
                        i += 1
                        continue

                    i += 1
    except Exception as err:
        print(f"[NIKE UPC] Non-fatal error extracting semantic UPC table: {err}")
        return {}

    if not rows:
        return {}
    return {"page_1": [rows]}


def _trim_nike_apparel_upc_kv_lines(line_items: list) -> list:
    if not line_items:
        return line_items

    joined = "\n".join(map(str, line_items))
    has_upc_header = _is_nike_apparel_upc_text(joined)
    has_upc_table = any(
        str(line).strip().startswith(("Price per", "Kit Contains:", "Label:", "Ink:"))
        or _NIKE_APPAREL_UPC_PART_RE.match(str(line).strip())
        or re.match(r"^\d+MM\s*\(W\)", str(line).strip())
        for line in line_items
    )
    if not has_upc_header and not has_upc_table:
        return line_items

    trimmed = []
    for line in line_items:
        text = str(line).strip()
        if (
            text in {"Price / Kit TOTAL", "PART # Description Qty"}
            or text.startswith(("Price per", "Kit Contains:", "Label:", "Ink:"))
            or _NIKE_APPAREL_UPC_PART_RE.match(text)
            or re.match(r"^\d+MM\s*\(W\)", text)
        ):
            break
        trimmed.append(line)
    return trimmed


def _filter_nike_apparel_upc_flat_kv(flat_kv_pairs: dict, full_text: dict) -> dict:
    if not _is_nike_apparel_upc_pdf(full_text):
        return flat_kv_pairs

    table_keys = {"label", "ink", "item#", "price per 1,000pcs", "kit contains"}
    out = {}
    for page, rows in (flat_kv_pairs or {}).items():
        kept = []
        for row in rows if isinstance(rows, list) else []:
            key = str(row.get("key", "")).strip().lower()
            if key in table_keys:
                continue
            kept.append(row)
        if kept:
            out[page] = kept
    return out
