import re

import pdfplumber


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


def _is_line_level_table(table):
    if not isinstance(table, list) or not table or not isinstance(table[0], dict):
        return False
    first_keys = {_norm_key_token(k) for k in table[0].keys()}
    return {"seq", "enteredqty", "orderedqty"}.issubset(first_keys)


def _ad_line_level_table_has_numeric_qty(table):
    if not _is_line_level_table(table):
        return False

    for row in table:
        if not isinstance(row, dict):
            continue
        seq = str(row.get("Seq", "")).strip()
        entered = str(row.get("Entered Qty", "")).strip().replace(",", "")
        ordered = str(row.get("Ordered Qty", "")).strip().replace(",", "")
        if seq and entered.isdigit() and ordered.isdigit():
            return True

    return False


def _normalize_line_level_size_value(value):
    text = str(value or "").upper()
    text = re.sub(r"\s+", "", text)
    return text


def _is_line_detail_table(table):
    if not isinstance(table, list) or not table or not isinstance(table[0], dict):
        return False
    return set(table[0].keys()) == {"Seq", "Field Name", "Default Value"}


def _page_num(page_name):
    m = re.search(r"(\d+)", str(page_name))
    return int(m.group(1)) if m else None



# AD VARIABLE DATA CAPTURE — helper parsers
# ─────────────────────────────────────────────────────────────
def _normalize_ad_capture_text(text: str) -> str:
    return (
        str(text or "")
        .replace("\u2212", "-")
        .replace("\u2013", "-")
        .replace("\u2014", "-")
        .replace("’", "'")
        .replace("‘", "'")
    )


_AD_KNOWN_DESIGN_FIELDS = sorted([
    "FINISHING INSTRUSTIONS 1",
    "FINISHING INSTRUSTIONS 2",
    "FINISHING INSTRUCTIONS 1",
    "FINISHING INSTRUCTIONS 2",
    "PRINT COLOUR - REVERSE 1",
    "PRINT COLOUR - FACE 1",
    "PRINT COLOUR REVERSE 1",
    "PRINT COLOUR FACE 1",
    "PRINT COLOUR 1",
    "MATERIAL QUALITY",
    "MATERIAL COLOUR",
    "LABEL WIDTH",
    "LABEL LENGTH",
    "QUALITY",
    "LABEL TYPE",
    "CONSTRUCTION",
    "MATERIAL",
    "FINISHING",
    "FACE",
    "REVERSE",
], key=len, reverse=True)


def _ad_smart_design_split(line: str):
    line = _normalize_ad_capture_text(line).strip()
    if not line:
        return None, None

    # ── 1. Try 2+ space separator first ──
    m = re.match(r'^(.+?)\s{2,}(.+)$', line)
    if m:
        return m.group(1).strip(), m.group(2).strip()

    # ── 2. Known DESIGN DETAILS field names as anchors (handles single-space collapse) ──
    for field in _AD_KNOWN_DESIGN_FIELDS:
        if line.upper().startswith(field.upper()):
            value = line[len(field):].strip()
            if value:
                return field, value
            else:
                return field, ""

    # ── 3. Number (int OR float) at end ──
    m = re.match(r'^([A-Z][A-Z ]+?)\s+(\d+(?:\.\d+)?)\s*$', line)
    if m:
        return m.group(1).strip(), m.group(2).strip()

    # ── 4. Smart split by known value-start patterns ──
    VALUE_STARTS = [
            r'BT\s*[\-\u2013\u2014\u2212\s]',
            r'LP\d',
            r'LY\d',
            r'\bCENTRE\b',
            r'\bSEP\b',
            r'\bN\d+\b',
        ]
    for pat in VALUE_STARTS:
        m = re.search(pat, line)
        if m and m.start() > 0:
            field = line[:m.start()].strip()
            value = line[m.start():].strip()
            if field:
                return field, value

    # ── 5. Field name only (no value) ──
    if re.match(r'^[A-Z][A-Z0-9_ &\-]+$', line):
        return line, ""

    return None, None

_FIBRE_DESC_CODE_RE = re.compile(r'^(\d+)\s+(Fibre\s+[Ll]ine\s+\d+)$', re.IGNORECASE)

def _ad_parse_layout_details(block_text: str) -> list:
    rows = []
    for line in block_text.splitlines():
        line = line.strip()
        if not line or re.match(r'^Field\s+Name', line, re.I):
            continue
 
        # Normalize punctuation variants before matching.
        line = _normalize_ad_capture_text(line)
 
        # Primary: 2+ space separated
        m = re.match(
            r'^([A-Z][A-Z0-9_/ \-]+?)\s{2,}'
            r'(.*?)\s{2,}'
            r'(\d{1,4})\s{2,}'
            r'([A-Za-z0-9#/\s\-]+?)\s{2,}'
            r'(ORDER|LINE|COMMENT|FIBRE|FIBER)\s*$',
            line
        )
        if m:
            field_name    = m.group(1).strip()
            default_value = m.group(2).strip()
            code          = m.group(3).strip()
            description   = m.group(4).strip()
            level         = m.group(5).strip()
 
            # ── FIX 1: FIBRE code extraction ──────────────────────────
            if level.upper() in ('FIBRE', 'FIBER'):
                fd = _FIBRE_DESC_CODE_RE.match(description)
                if fd:
                    code        = fd.group(1)   # real fibre code e.g. "70"
                    description = fd.group(2)   # clean label  e.g. "Fibre Line 1"
            # ── END FIX 1 ─────────────────────────────────────────────
 
            field_name, default_value = _normalize_ad_layout_field_default(field_name, default_value)
            rows.append({
                "Field Name":    field_name,
                "Default Value": default_value,
                "Code":          code,
                "Description":   description,
                "Level":         level
            })
            continue
 
        # Fallback: single space, ends with ORDER|LINE|COMMENT
        m2 = re.match(
            r'^([A-Z][A-Z0-9_/ \-]+?)\s+'
            r'(\d{1,4})\s+'
            r'(.+?)\s+'
            r'(ORDER|LINE|COMMENT|FIBRE|FIBER)\s*$',
            line
        )
        if m2:
            field_name  = m2.group(1).strip()
            code        = m2.group(2).strip()
            description = m2.group(3).strip()
            level       = m2.group(4).strip()
 
            # ── FIX 1: FIBRE code extraction ──────────────────────────
            if level.upper() in ('FIBRE', 'FIBER'):
                fd = _FIBRE_DESC_CODE_RE.match(description)
                if fd:
                    code        = fd.group(1)
                    description = fd.group(2)
            # ── END FIX 1 ─────────────────────────────────────────────
 
            field_name, default_value = _normalize_ad_layout_field_default(field_name, "")
            rows.append({
                "Field Name":    field_name,
                "Default Value": default_value,
                "Code":          code,
                "Description":   description,
                "Level":         level
            })
            continue
 
        # Relaxed fallback: supports mixed-case defaults like
        # "call out by care set" and field names with parentheses.
        m3 = re.match(
            r'^(.+?)\s+'
            r'(\d{1,4})\s+'
            r'(.+?)\s+'
            r'(ORDER|LINE|COMMENT|FIBRE|FIBER)\s*$',
            line
        )
        if m3:
            left  = m3.group(1).strip()
            code  = m3.group(2).strip()
            desc  = m3.group(3).strip()
            level = m3.group(4).strip()
 
            default_value = ""
 
            callout_m = re.search(r'call out by care set', left, re.I)
            if callout_m:
                default_value = left[callout_m.start():].strip()
                left = left[:callout_m.start()].strip()
            else:
                tokens = left.split()
                split_idx = next(
                    (i for i, tok in enumerate(tokens) if re.search(r'[a-z]', tok)),
                    None,
                )
                if split_idx not in (None, 0):
                    default_value = " ".join(tokens[split_idx:]).strip()
                    left = " ".join(tokens[:split_idx]).strip()
 
            # ── FIX 1: FIBRE code extraction ──────────────────────────
            if level.upper() in ('FIBRE', 'FIBER'):
                fd = _FIBRE_DESC_CODE_RE.match(desc)
                if fd:
                    code = fd.group(1)
                    desc = fd.group(2)
            # ── END FIX 1 ─────────────────────────────────────────────
 
            left, default_value = _normalize_ad_layout_field_default(left, default_value)
            rows.append({
                "Field Name":    left,
                "Default Value": default_value,
                "Code":          code,
                "Description":   desc,
                "Level":         level
            })
 
    return rows


def _is_ad_layout_table(table) -> bool:
    if not isinstance(table, list) or not table or not isinstance(table[0], dict):
        return False
    first_keys = {_norm_key_token(k) for k in table[0].keys()}
    return first_keys == {
        "fieldname",
        "defaultvalue",
        "code",
        "description",
        "level",
    }


def _ad_parse_fibre_summary(block_text: str) -> list:
    rows = []
    for raw_line in block_text.splitlines():
        line = _normalize_ad_capture_text(raw_line).strip()
        if not line or re.match(r'^Seq\s+Per\s+Value', line, re.I):
            continue

        m = re.match(
            r'^(\d+)\s+(\d+)\s+(?:(.+?)\s+)?(\d+)\s+(Fibre\s+Line\s+\d+)\s*$',
            line,
            re.I,
        )
        if not m:
            continue

        rows.append({
            "Seq": m.group(1).strip(),
            "Percent": m.group(2).strip(),
            "Material": (m.group(3) or "").strip(),
            "Code": m.group(4).strip(),
            "Description": m.group(5).strip(),
        })

    return rows


def _is_ad_fibre_summary_table(table) -> bool:
    if not isinstance(table, list) or not table or not isinstance(table[0], dict):
        return False
    first_keys = {_norm_key_token(k) for k in table[0].keys()}
    return first_keys == {"seq", "percent", "material", "code", "description"}

def _clean_ad_size_value(size: str) -> str:
    if not size:
        return ""

    # Normalise all dash variants and ¿ to a common separator
    normalised = (
        size
        .replace("¿", " − ")
        .replace("\u2212", " − ")
        .replace("\u2013", " − ")
        .replace("\u2014", " − ")
        .replace(" - ", " − ")
    )

    # Split on the uniform separator
    parts = re.split(r'\s*−\s*', normalised)

    cleaned = []
    for part in parts:
        part = part.strip()
        if not part:
            continue
        # ← REMOVED the line that dropped standalone integers
        cleaned.append(part)

    return " − ".join(cleaned)

_FIELD_NAME_SUFFIXES = ("OPTIONAL", "OPTI", "OPTIO", "OPTION", "OPTIONA", "ONAL", "NAL", "OPT")

# Maps PDF-truncated ORDER LEVEL SUMMARY field name prefixes to their full canonical names.
# Add entries here whenever a field name gets truncated in the ORDER LEVEL SUMMARY.
_AD_FIELD_NAME_ALIASES = {
    "WASH SYMBOLS": "WASH SYMBOLS SAME AS CARE INSTRUCTION",
}

def _normalize_ad_layout_field_default(field_name: str, default_value: str = ""):
    field_name = str(field_name or "").strip()
    default_value = str(default_value or "").strip()

    # DOWN_INFO rows use OPTIONAL as a default marker in the AD layout table,
    # not as part of the export field name.
    m = re.match(
        r'^(DOWN_INFO(?:_\d+|_PERCENTAGE)?)\s+'
        r'(OPTIONAL|OPTI|OPTIO|OPTION|OPTIONA|ONAL|NAL|OPT)\s*$',
        field_name,
        re.IGNORECASE,
    )
    if m and not default_value:
        return m.group(1).strip(), "OPTIONAL"

    return field_name, default_value

def _strip_field_name_suffix_from_code_value(code_value: str) -> str:
    """
    Remove leading fragments of 'OPTIONAL' that bleed into the code value
    due to PDF text-layer truncation/wrapping.
    Only strips when the remainder after the OPTIONAL fragment is NOT just
    a standalone number (e.g. 'Option 2' is a real value, not a bleed).
    """
    m = re.match(
        r'^(OPT(?:I(?:O(?:N(?:A(?:L)?)?)?)?)?|ONAL|NAL)\s+(.+)$',
        code_value,
        re.IGNORECASE,
    )
    if m:
        remainder = m.group(2).strip()
        # If remainder is just a number, this is a real value like "Option 2"
        # not a bleed fragment — don't strip
        if re.match(r'^\d+$', remainder):
            return code_value
        return remainder
    return code_value

def _ad_split_summary_rest(rest: str, known_field_names: list):
    rest = rest.strip()

    # Match against known field names (longest first)
    for fn in sorted((known_field_names or []), key=len, reverse=True):
        if not rest.upper().startswith(fn.upper()):
            continue
        remainder = rest[len(fn):]
        if remainder and not remainder[:1].isspace():
            continue
        code_value = remainder.strip()
        return fn, code_value

    # Underscore-based field name token
    m = re.match(r'^([A-Z][A-Z0-9_]+)\s*(.*)', rest)
    if m and '_' in m.group(1):
        return m.group(1), m.group(2).strip()
    
    # ── 4. Numeric code value — prefer single-token field name ──
    # Try single-token first (safer — avoids "SEASON NB FALL" eating "27")
    m2_single = re.match(r'^([A-Z][A-Z0-9_/\-]+)\s+(\d+.*)$', rest)
    if m2_single:
        # Only accept if single token is a known field name OR has underscores/slashes
        candidate = m2_single.group(1).strip()
        is_known = any(candidate.upper() == fn.upper() for fn in (known_field_names or []))
        has_structure = '_' in candidate or '/' in candidate
        if is_known or has_structure:
            return candidate, m2_single.group(2).strip()
        

    # Fall back to original multi-word match (preserves existing behaviour for other templates)
    m2 = re.match(r'^([A-Z][A-Z ]+?)\s+(\d+.*)$', rest)
    if m2:
        return m2.group(1).strip(), m2.group(2).strip()
    
    # ── NEW FIX: Alphanumeric code values like N14, N7, A2 ──
    # Handles "WASH SYMBOLS N14" → field="WASH SYMBOLS", value="N14"
    # Pattern: ALL-CAPS multi-word field name followed by a token like N14, A2, etc.
    m_alpha_code = re.match(r'^([A-Z][A-Z ]+?)\s+([A-Z]\d+)\s*$', rest)
    if m_alpha_code:
        return m_alpha_code.group(1).strip(), m_alpha_code.group(2).strip()
    # ── END NEW FIX ──

    # ── FIX 1: Truncated OPTIONAL suffix (OPTIONA, OPTION, OPTIO, OPTI, OPT) ──
    # Handles PDF text-layer truncation where "OPTIONAL" is cut short, e.g.:
    # "POLYURETHANE (PU) OPTIONA POLYURETHANE(PU) for PU FOAM"
    # → field_name="POLYURETHANE (PU) OPTIONAL", code_value="POLYURETHANE(PU) for PU FOAM"
    _trunc_m = re.search(
        r'\s+(OPTIONA|OPTION|OPTIO|OPTI|OPT)\s+(.+)$',
        rest,
        re.IGNORECASE,
    )
    if _trunc_m:
        field_name = rest[:_trunc_m.start()].strip() + " OPTIONAL"
        code_value = _trunc_m.group(2).strip()
        return field_name, code_value
    # ── END FIX 1 ──

    # OCR split: find first token containing lowercase letters
    tokens = rest.split()
    first_value_idx = next(
        (idx for idx, token in enumerate(tokens) if re.search(r'[a-z]', token)),
        None,
    )
    if first_value_idx not in (None, 0):
        field_name = " ".join(tokens[:first_value_idx]).strip()
        code_value = " ".join(tokens[first_value_idx:]).strip()
        if field_name:
            return field_name, code_value

    return rest, ""

# ── Column content classifiers for stray non-seq lines ──
_STRAY_COLUMN_MAP = {
    # lowercase word/phrase → Code Value column
    # e.g. "only", "call out by care set", "for PU FOAM only"
    "Code Value":  re.compile(r'^[a-z][a-z0-9\s\(\)\/\-\.]{0,60}$'),
    # ALL CAPS word → Field Name column (rare continuation)
    "Field Name":  re.compile(r'^[A-Z][A-Z\s]{2,}$'),
    # Title-case → Description column
    "Description": re.compile(r'^[A-Z][a-z].{2,}$'),
}

def _classify_stray_column(line: str) -> str:
    """
    Given a stray non-seq line between ORDER LEVEL SUMMARY rows,
    return which row dict key it belongs to based on content pattern.

    Mirrors the physical column layout of the AD report:
      Col 1: Seq       → always a digit, never stray
      Col 2: Code      → always a digit, never stray
      Col 3: Field Name→ UPPERCASE text
      Col 4: Code Value→ lowercase/mixed values like 'only',
                         'call out by care set', 'for PU FOAM only'
      Col 5: Description→ Title-case text
    """
    line = line.strip()
    if not line:
        return None
    if re.match(r'^Seq\s+Code', line, re.I):
        return None
    if re.match(r'^\d+\s+\d+', line):
        return None
    if _STRAY_COLUMN_MAP["Code Value"].match(line):
        return "Code Value"
    if _STRAY_COLUMN_MAP["Description"].match(line):
        return "Description"
    if _STRAY_COLUMN_MAP["Field Name"].match(line):
        return "Field Name"
    return None  # unrecognised → skip safely


_FIBRE_ROW_RE = re.compile(
    r'(?:Fibre\s+[Ll]ine|PALM:|BACK:|OTHER:)',
    re.IGNORECASE,
)

def _ad_parse_order_summary(block_text: str, known_field_names: list) -> list:
    rows = []
    pending_row = None  # live reference to last appended row for stray line patching

    for line in block_text.splitlines():
        line = line.strip()

        if not line or re.match(r'^Seq\s+Code\s+Field', line, re.I):
            continue

        # ── STRAY COLUMN VALUE ──────────────────────────────────────────────
        # A non-seq line between ORDER LEVEL SUMMARY rows is a page-break
        # fragment. Classify it by content pattern to find its correct column,
        # then append it to that column of the previous row.
        # e.g. "only" after seq 18 → appended to seq 18's "Code Value".
        if not re.match(r'^\d+\s+\d+\s+', line):
            target_col = _classify_stray_column(line)
            if target_col and pending_row is not None:
                existing = pending_row.get(target_col, "")
                pending_row[target_col] = (existing + " " + line).strip() if existing else line
            continue
        # ── END STRAY COLUMN VALUE ──────────────────────────────────────────

        m = re.match(r'^(\d+)\s+(\d+)\s+(.+)$', line)
        if not m:
            continue

        seq  = m.group(1)
        code = m.group(2)
        rest = m.group(3).strip()

        # ── FIX 2: Skip fibre-summary rows that bleed into ORDER LEVEL SUMMARY ──
        if _FIBRE_ROW_RE.search(rest):
            continue
        # ── END FIX 2 ──

        field_name, code_value = _ad_split_summary_rest(rest, known_field_names)

        # ── FIX: strip OPTIONAL/OPTI prefix that bleeds into code value ──
        code_value = _strip_field_name_suffix_from_code_value(code_value)

        # ── GUARD: reject rows where field_name is purely numeric ──
        if re.match(r'^\d+$', field_name.strip()):
            continue
        # ── GUARD: reject if field_name has no letters at all ──
        if not any(c.isalpha() for c in field_name):
            continue
        # ── GUARD: minimum meaningful length ──
        if len(field_name.strip()) < 3:
            continue
        # ── FIX 3: reject stray lowercase-first field names ──
        if field_name[0].islower():
            continue
        # ── END GUARDS ──

        row = {
            "Seq":         seq,
            "Code":        code,
            "Field Name":  field_name,
            "Code Value":  code_value,
            "Description": ""
        }
        rows.append(row)
        pending_row = row  # keep live reference for subsequent stray line patching

    return rows

def _repair_ad_order_summary_tables(tables_by_page: dict) -> dict:
    if not isinstance(tables_by_page, dict):
        return tables_by_page

    out = {}
    for page, tables in tables_by_page.items():
        if not isinstance(tables, list):
            out[page] = tables
            continue

        repaired_tables = []
        for table in tables:
            if not isinstance(table, list) or not table or not isinstance(table[0], dict):
                repaired_tables.append(table)
                continue

            first_keys = {_norm_key_token(k) for k in table[0].keys()}
            if first_keys != {"seq", "code", "fieldname", "codevalue", "description"}:
                repaired_tables.append(table)
                continue

            repaired_rows = []
            for row in table:
                if not isinstance(row, dict):
                    repaired_rows.append(row)
                    continue

                row_copy = dict(row)
                field_name = str(row_copy.get("Field Name", "")).strip()
                code_value = str(row_copy.get("Code Value", "")).strip()

                if field_name and not code_value and re.search(r"[a-z]", field_name):
                    split_field_name, split_code_value = _ad_split_summary_rest(field_name, [])
                    if split_field_name and split_code_value:
                        # ── FIX: strip OPTIONAL/OPTI prefix that bleeds into code value ──
                        split_code_value = _strip_field_name_suffix_from_code_value(split_code_value)
                        row_copy["Field Name"] = split_field_name
                        row_copy["Code Value"] = split_code_value

                elif code_value:
                    # ── FIX: clean already-populated code_value rows ──
                    row_copy["Code Value"] = _strip_field_name_suffix_from_code_value(code_value)

                repaired_rows.append(row_copy)

            repaired_tables.append(repaired_rows)

        out[page] = repaired_tables

    return out
def _get_page_line_no(page_text: str):
    m = re.search(r'Line\s+Number\s+(\d+(?:\.\d+)?)', page_text)
    return m.group(1) if m else None

def _ad_parse_line_level_words(pdf_path: str, page_num: int) -> list:
    import pdfplumber

    rows_out = []
    with pdfplumber.open(pdf_path) as pdf:
        page = pdf.pages[page_num - 1]
        words = page.extract_words(x_tolerance=5, y_tolerance=4)

    if not words:
        return rows_out

    bands = {}
    for w in words:
        y = round(w["top"] / 4) * 4
        bands.setdefault(y, []).append(w)
    sorted_bands = [(y, sorted(ws, key=lambda w: w["x0"]))
                    for y, ws in sorted(bands.items())]

    # Find LINE LEVEL SUMMARY header
    header_y_idx = None
    for idx, (y, ws) in enumerate(sorted_bands):
        text = " ".join(w["text"] for w in ws)
        if re.search(r'LINE\s+LEVEL\s+SUMMARY', text, re.I):
            header_y_idx = idx
            break

    if header_y_idx is None:
        return rows_out

    # Walk bands after header, pair qty row + SIZE label
    pending = None
    for y, ws in sorted_bands[header_y_idx + 1:]:
        row_text = " ".join(w["text"] for w in ws)

        # Skip "Seq Entered Qty Ordered Qty" header row
        if re.match(r'^Seq\s+Entered', row_text, re.I):
            continue

        # SIZE label row
        size_m = re.match(r'^SIZE(?:\s+\w+)*\s*:\s*([A-Z0-9/]+(?:\.\d+)?|\d+(?:\.\d+)?)', row_text, re.I)
        if size_m and not re.match(r'^\d', row_text.strip()):
            if pending is not None:
                pending["Size"] = size_m.group(1).upper()
                rows_out.append(pending)
                pending = None
            continue

        # Qty row — extract all numeric tokens
        nums = [w["text"].replace(",", "") for w in ws
                if re.match(r'^\d[\d,]*$', w["text"])]
        if len(nums) >= 2:
            if pending is not None:
                rows_out.append(pending)
            pending = {
                "Seq":         nums[0],
                "Entered Qty": nums[1],
                "Ordered Qty": nums[2] if len(nums) > 2 else nums[1],
                "Size":        ""
            }

    if pending is not None:
        rows_out.append(pending)

    return rows_out

_AD_WEB_CONF_RE = re.compile(r'Web\s+Confirmation\s+No\s+([A-Z0-9._-]+)', re.IGNORECASE)
_AD_ORD_QTY_RE  = re.compile(r'Ordered\s+Quantity\s+(\d+)', re.IGNORECASE)
_AD_ORDER_NO_RE = re.compile(r'Order\s+Number\s+([A-Z0-9._-]+)', re.IGNORECASE)
_AD_LINE_NO_RE  = re.compile(r'Line\s+Number\s+([0-9]+(?:\.[0-9]+)?)', re.IGNORECASE)
_AD_CUST_PO_RE  = re.compile(r'Customer\s+PO\s+No\s+([A-Z0-9._ -]+)', re.IGNORECASE)
_AD_BAD_WEB_NO_TOKENS = {
    "PLANNER", "CODE", "GOES", "ORDER", "LINE", "ENTRY",
    "TYPE", "STATUS", "CUSTOMER", "SERVICE", "REP",
}

def _normalize_order_key_token(value: str) -> str:
    return "".join(ch for ch in str(value or "").upper() if ch.isalnum() or ch in "._-")

def _get_page_order_key(lines: list) -> str:
    """
    Return 'qty_WebConfNo' by pairing:
        'Ordered Quantity 328'  +  'Web Confirmation No DBDR155849'
    → '328_DBDR155849'
    """
    qty = ""
    web_no = ""
    order_no = ""
    line_no = ""
    customer_po = ""

    for line in lines:
        if not qty:
            m = _AD_ORD_QTY_RE.search(str(line))
            if m:
                qty = m.group(1).strip()

        if not web_no:
            m = _AD_WEB_CONF_RE.search(str(line))
            if m:
                candidate = _normalize_order_key_token(m.group(1))
                if candidate and candidate not in _AD_BAD_WEB_NO_TOKENS:
                    web_no = candidate

        if not order_no:
            m = _AD_ORDER_NO_RE.search(str(line))
            if m:
                order_no = _normalize_order_key_token(m.group(1))

        if not line_no:
            m = _AD_LINE_NO_RE.search(str(line))
            if m:
                line_no = m.group(1).strip()

        if not customer_po:
            m = _AD_CUST_PO_RE.search(str(line))
            if m:
                customer_po = _normalize_order_key_token(m.group(1))

        if qty and web_no:
            return f"{qty}_{web_no}"

    if order_no and line_no:
        return f"{order_no}_{line_no}"
    if order_no and customer_po:
        return f"{order_no}_{customer_po}"
    if order_no and qty:
        return f"{order_no}_{qty}"
    if order_no:
        return order_no
    if customer_po and qty:
        return f"{qty}_{customer_po}"
    if customer_po:
        return customer_po
    return qty

# ─────────────────────────────────────────────────────────────
# NEW: AD LINE ITEMS — multi-page KV assembler
# ─────────────────────────────────────────────────────────────
_AD_LINE_ITEM_KEY_MAP = {
    "ial number":       "Style/material#",
    "material number":  "Style/material#",
    "style or material number": "Style/material#",   # ← ADD full form
    "season":           "Season and Date",
    "color code":       "Color code",
    "size":             "Size",
    "o optional":       "CE & UKCA_Mark",
    "ce logo optional": "CE & UKCA_Mark",            # ← ADD full form
    "optional":         "CE & UKCA_Mark",
    "upc-a/ean-13":     "UPC-A/EAN-13",             # ← ADD full form
    "c-a/ean-13":       "UPC-A/EAN-13",
    "c\u2212a/ean-13":  "UPC-A/EAN-13",
    "a/ean-13":         "UPC-A/EAN-13",
}

_AD_LINE_ITEM_HEADERS = [
    "Line #", "Part Number", "CE & UKCA_Mark",
    "Style/material#", "Season and Date", "Utah Sterilization Permit No.",
    "Color code", "UPC-A/EAN-13", "Size category", "Size", "Quantity",
]

def _resolve_ad_order_context(all_page_results: dict, flat_kv_pairs: dict) -> dict:
    part_number = ""
    size_category = ""

    for page, rows in (flat_kv_pairs or {}).items():
        if not isinstance(rows, list):
            continue
        for row in rows:
            k = str(row.get("key", "")).strip().lower()
            v = str(row.get("value", "")).strip()
            if k in ("ordered item", "item number", "item#") and v:
                part_number = v
                break
        if part_number:
            break

    for page, tables in (all_page_results or {}).items():
        if not isinstance(tables, list):
            continue
        for tbl in tables:
            if not isinstance(tbl, list) or not tbl:   # ← guard empty
                continue
            if not isinstance(tbl[0], dict):            # ← guard non-dict
                continue
            if "Field Name" not in tbl[0]:
                continue
            for row in tbl:
                if not isinstance(row, dict):
                    continue
                fn = str(row.get("Field Name", "")).strip().upper()
                cv = str(row.get("Code Value", "")).strip()
                if fn in ("GARMENT_STYLE", "GARMENT STYLE", "STYLE/MATERIAL#") and cv:
                    size_category = cv
                    break
            if size_category:
                break

    return {"part_number": part_number, "size_category": size_category}

_AD_LINE_QTY_ROW_RE = re.compile(r'^\s*(\d+)\s+(\d+)\s+\d+\s*$')

def _extract_ad_line_items_from_pages(full_text: dict, order_context: dict, pdf_path: str = None, ll_lookup: dict = None) -> dict:
    part_number   = order_context.get("part_number", "")
    size_category = order_context.get("size_category", "")

    groups      = {}
    current_key = ""
    current_rec = {}
    pending_qty = ""   # ← FIX: initialize here

    def _emit(rec, key):
        if not rec.get("Style/material#") or not key:
            return
        if key not in groups:
            groups[key] = {"records": [], "line_num": 1, "ll_lookup": (ll_lookup or {}).get(key, {})}
        g = groups[key]
        line_no = str(g["line_num"])
        qty = rec.get("Quantity", "")
        if not qty and line_no in g.get("ll_lookup", {}):
            qty = g["ll_lookup"][line_no]
        row = {h: "" for h in _AD_LINE_ITEM_HEADERS}
        row["Line #"]                        = line_no
        row["Part Number"]                   = part_number
        row["CE & UKCA_Mark"]                = rec.get("CE & UKCA_Mark", "")
        row["Style/material#"]               = rec.get("Style/material#", "")
        row["Season and Date"]               = rec.get("Season and Date", "")
        row["Utah Sterilization Permit No."] = rec.get("Utah Sterilization Permit No.", "")
        row["Color code"]                    = rec.get("Color code", "")
        row["UPC-A/EAN-13"]                  = rec.get("UPC-A/EAN-13", "")
        row["Size category"]                 = size_category
        row["Size"]                          = _clean_ad_size_value(rec.get("Size", ""))
        row["Quantity"]                      = qty
        g["records"].append(row)
        g["line_num"] += 1

    sorted_pages = sorted(
        full_text.keys(),
        key=lambda k: int(k.replace("page_", "")) if k.replace("page_", "").isdigit() else 0
    )

    for page_key in sorted_pages:
        # ── Read RAW lines from pdfplumber to bypass noise filtering ──
        raw_lines = []
        if pdf_path:
            try:
                page_num = int(page_key.replace("page_", ""))
                with pdfplumber.open(pdf_path) as _pdf:
                    _page = _pdf.pages[page_num - 1]
                    _text = _page.extract_text()
                    if _text:
                        raw_lines = [ln.strip() for ln in _text.splitlines() if ln.strip()]
            except Exception:
                pass
        # Fallback to filtered full_text lines
        if not raw_lines:
            raw_lines = _sorted_page_text_lines(full_text, page_key)

        # Detect order key from raw lines
        page_order_key = _get_page_order_key(raw_lines)
        if page_order_key and page_order_key != current_key:
            if current_rec and current_key:
                _emit(current_rec, current_key)
                current_rec = {}
            current_key = page_order_key

        for line in raw_lines:
            # ── Detect "line# qty qty" row ──
            qty_m = _AD_LINE_QTY_ROW_RE.match(line)
            if qty_m:
                pending_qty = qty_m.group(2)
                continue

            if ":" not in line:
                continue

            norm = line.replace("\u2212", "-").replace("\u2013", "-").replace("\u2014", "-")
            norm_lower = norm.lower()

            # Find all known key positions in this line
            key_positions = []
            for pattern in sorted(_AD_LINE_ITEM_KEY_MAP.keys(), key=len, reverse=True):
                for m in re.finditer(re.escape(pattern), norm_lower):
                    pos = m.start()
                    if pos == 0 or not norm_lower[pos-1].isalpha():
                        key_positions.append((pos, m.end(), pattern))

            # De-overlap: keep longest match at each position
            key_positions.sort(key=lambda x: x[0])
            deduped = []
            for pos, end, pat in key_positions:
                if not deduped or pos >= deduped[-1][1]:
                    deduped.append((pos, end, pat))

            # Build sub-lines
            sub_lines = []
            for i, (pos, end, pat) in enumerate(deduped):
                colon_search = norm[end:]
                colon_m = re.match(r'\s*:\s*', colon_search)
                if not colon_m:
                    continue
                val_start = end + colon_m.end()
                val_end   = deduped[i+1][0] if i+1 < len(deduped) else len(norm)
                raw_key   = pat
                raw_value = norm[val_start:val_end].strip().rstrip(" :-,")
                sub_lines.append((raw_key, raw_value))

            # Fallback: single colon split
            if not sub_lines:
                colon_pos = norm.index(":")
                raw_key   = norm[:colon_pos].strip().lower()
                raw_value = norm[colon_pos+1:].strip()
                sub_lines.append((raw_key, raw_value))

            for raw_key, raw_value in sub_lines:
                matched_field = None
                for pattern, field in _AD_LINE_ITEM_KEY_MAP.items():
                    if raw_key == pattern or raw_key.endswith(pattern):
                        matched_field = field
                        break

                if matched_field is None:
                    continue

                if matched_field == "Style/material#" and current_rec.get("Style/material#"):
                    _emit(current_rec, current_key or "default")
                    current_rec = {}

                if matched_field == "Style/material#" and pending_qty:
                    current_rec["Quantity"] = pending_qty
                    pending_qty = ""

                existing = current_rec.get(matched_field, "")
                if len(raw_value) > len(existing):
                    current_rec[matched_field] = raw_value

    if current_rec:
        _emit(current_rec, current_key or "default")

    return {k: v["records"] for k, v in groups.items() if v["records"]}

def _ad_parse_line_level_detail_rows(
    page_text: str,
    known_field_names: list | None = None,
    section_text: str = None,
    allow_backfill: bool = False,
) -> list:
    if section_text is None:
        m = re.search(
            r'LINE\s+LEVEL\s+SUMMARY\s*\n(.*?)(?=FIBRE\s+SUMMARY|FIBER\s+SUMMARY|\Z)',
            page_text, re.DOTALL | re.IGNORECASE
        )
        if not m:
            return []
        section_text = m.group(1)

    known_fields = sorted(
        {
            _normalize_ad_capture_text(name).strip()
            for name in (known_field_names or [])
            if str(name or "").strip()
        },
        key=len,
        reverse=True,
    )

    rows_out = []
    current_seq = ""
    seen_qty_row = False

    for raw_line in section_text.splitlines():
        line = _normalize_ad_capture_text(raw_line).strip()
        if not line or re.match(r'^Seq\s+Entered', line, re.I):
            continue

        qty_m = re.match(r'^(\d+)\s+(\d[\d,]*)\s+(\d[\d,]*)\s*$', line)
        if qty_m:
            current_seq = qty_m.group(1)
            seen_qty_row = True
            continue

        if ":" not in line or re.match(r'^\d', line):
            continue

        # # Skip SIZE PALLETS / SIZE sub-rows — these belong to the qty table, not detail
        # if re.match(r'^SIZE(?:\s+\w+)*\s*:', line, re.I):
        #     continue

        field_name, value = [part.strip() for part in line.split(":", 1)]
        if not field_name or not value:
            continue

        # ADD these lines immediately after:
        # Repair PDF text-layer fragments where a leading char was consumed by prior line
        # e.g. "YLE NUMBER" → "STYLE NUMBER", "TY NUMBER" → "STYLE NUMBER"
        _FIELD_NAME_REPAIRS = {
            "YLE NUMBER": "STYLE NUMBER",
            "TLE NUMBER": "STYLE NUMBER",
            "IZE": "SIZE",
        }
        field_name_upper = field_name.strip().upper()
        if field_name_upper in _FIELD_NAME_REPAIRS:
            field_name = _FIELD_NAME_REPAIRS[field_name_upper]

        for candidate in known_fields:
            if field_name.upper().startswith(candidate.upper()):
                field_name = candidate
                break

        if allow_backfill and not seen_qty_row:
            rows_out.append({
                "__detail_backfill__": True,
                "Field Name": field_name,
                "Default Value": value,
            })
            continue

        rows_out.append({
            "Seq": current_seq,
            "Field Name": field_name,
            "Default Value": value,
        })

    return rows_out



def _ad_parse_line_level_summary_continuation(page_text: str) -> list:
    """
    Parse LINE LEVEL SUMMARY continuation rows from a page that has
    'Seq Entered Qty Ordered Qty' header but no 'LINE LEVEL SUMMARY' title.

    Handles:
      - 'SIZE PALLETS : 9687 L'  → Size = "L"
      - 'SIZE : XL'              → Size = "XL"
      - Normal qty rows: '4   495   495'

    Returns a list of row dicts, where the FIRST item may be a special
    {"__size_backfill__": "L"} sentinel meaning
    "this SIZE belongs to the last row of the PREVIOUS page's table".
    """
    SIZE_RE = re.compile(r'^SIZE(?:\s+\w+)*\s*:\s*(.+?)\s*$', re.IGNORECASE)
    QTY_RE = re.compile(r'^(\d+)\s+(\d[\d,]*)\s+(\d[\d,]*)\s*$')

    rows_out = []
    pending = None
    in_section = False

    for line in page_text.splitlines():
        line = line.strip()
        if not line:
            continue

        # Start capturing after the Seq/Entered Qty/Ordered Qty header line
        if re.match(r'^Seq\s+Entered\s+Qty\s+Ordered\s+Qty', line, re.I):
            in_section = True
            continue

        if not in_section:
            continue

        # ── SIZE label row ───────────────────────────────────────
        size_m = SIZE_RE.search(line)
        if size_m and not re.match(r'^\d', line):
            size_val = size_m.group(1).strip().upper()
            pallet_m = re.match(r'^\d+\s+(.+)$', size_val)
            if pallet_m:
                size_val = pallet_m.group(1).strip()

            if pending is not None:
                # Normal case: SIZE follows its own qty row
                pending["Size"] = size_val
                rows_out.append(pending)
                pending = None
            else:
                # SIZE appears BEFORE any qty row on this page →
                # it belongs to the last row of the PREVIOUS page's table
                rows_out.append({"__size_backfill__": size_val})
            continue

        # ── Qty row ──────────────────────────────────────────────
        qty_m = QTY_RE.match(line)
        if qty_m:
            if pending is not None:
                # flush pending that never got a SIZE (safety net)
                rows_out.append(pending)
            pending = {
                "Seq":         qty_m.group(1),
                "Entered Qty": qty_m.group(2).replace(",", ""),
                "Ordered Qty": qty_m.group(3).replace(",", ""),
                "Size":        "",
            }
            continue

    if pending is not None:
        rows_out.append(pending)

    return rows_out

# ─────────────────────────────────────────────────────────────
# MAIN: extract_ad_report_tables  (per-page, all pages)
# ─────────────────────────────────────────────────────────────
# def _is_ad_order_summary_table(table) -> bool:
#     if not isinstance(table, list) or not table or not isinstance(table[0], dict):
#         return False

#     first_keys = {_norm_key_token(k) for k in table[0].keys()}
#     if not {"seq", "code", "fieldname"}.issubset(first_keys):
#         return False
#     if "enteredqty" in first_keys or "orderedqty" in first_keys:
#         return False
#     if "defaultvalue" in first_keys:
#         return False

#     return "codevalue" in first_keys or "description" in first_keys

def _is_ad_order_summary_table(table) -> bool:
    if not isinstance(table, list):
        return False
    # ── FIX: empty placeholder is a valid order summary table ──
    if len(table) == 0:
        return True
    # ── END FIX ──
    if not isinstance(table[0], dict):
        return False
    first_keys = {_norm_key_token(k) for k in table[0].keys()}
    if not {"seq", "code", "fieldname"}.issubset(first_keys):
        return False
    if "enteredqty" in first_keys or "orderedqty" in first_keys:
        return False
    if "defaultvalue" in first_keys:
        return False
    return "codevalue" in first_keys or "description" in first_keys


def _merge_ad_page_tables(existing_tables: list, ad_page_tables: list) -> list:
    if not isinstance(ad_page_tables, list):
        return existing_tables
    if not isinstance(existing_tables, list):
        return ad_page_tables

    existing_tables = [
        tbl for tbl in existing_tables
        if not (_is_line_level_table(tbl) and not _ad_line_level_table_has_numeric_qty(tbl))
    ]

    camelot_has_line_level = any(_is_line_level_table(tbl) for tbl in existing_tables)
    ad_has_line_level = any(_is_line_level_table(tbl) for tbl in ad_page_tables)

    # AD text parsing carries line rows paired with SIZE / STYLE detail rows.
    # If Camelot found a partial line table, prefer the AD table instead of
    # keeping the incomplete Camelot version and discarding the richer parse.
    if camelot_has_line_level and ad_has_line_level:
        return ad_page_tables

    if camelot_has_line_level:
        ad_non_line = [tbl for tbl in ad_page_tables if not _is_line_level_table(tbl)]
        return existing_tables + ad_non_line

    return ad_page_tables

_STRAY_COL_PATTERNS = [
    ("Code Value",  re.compile(r'^[a-z][a-z0-9\s\(\)\/\.]{0,30}$')),
    ("Field Name",  re.compile(r'^[A-Z][A-Z\s]{2,20}$')),
    ("Description", re.compile(r'^[A-Z][a-z][a-z0-9\s\(\)\/\.]{0,30}$')),
]

def _extract_leading_stray_patches(block_text: str) -> dict:
    if re.search(r'ORDER\s+LEVEL\s+SUMMARY', block_text, re.IGNORECASE):
        return {}
    if re.search(r'\b(?:FIBRE|FIBER)\s+SUMMARY\b', block_text, re.IGNORECASE):
        return {}

    patches = {}
    for line in block_text.splitlines():
        line = line.strip()
        if not line:
            continue
        if re.match(r'^(?:FIBRE|FIBER)\s+SUMMARY$', line, re.I):
            return {}
        if re.match(r'^LINE\s+LEVEL\s+SUMMARY$', line, re.I):
            return {}
        if re.match(r'^Seq\s+Code\s+Field', line, re.I):
            continue
        if re.match(r'^\d+\s+\d+\s+', line):
            break
        for col, pattern in _STRAY_COL_PATTERNS:
            if pattern.match(line):
                existing = patches.get(col, "")
                patches[col] = (existing + " " + line).strip() if existing else line
                break
    return patches

def extract_ad_report_tables(full_text: dict, pdf_path: str = None) -> dict:
    """
    For AD Variable Data Capture Report PDFs only.
    Processes EVERY page independently.
    Returns { "page_N": [ table1, table2, ... ] }
    """
    all_page_results = {}

    # ── Pre-pass: collect LAYOUT DETAILS field names from first available page ──
    layout_field_names = []
    for page_key in sorted(full_text.keys(), key=lambda k: int(k.replace("page_", ""))):
        page_num = int(page_key.replace("page_", ""))

        # raw_page_text = ""
        # if pdf_path:
        #     try:
        #         with pdfplumber.open(pdf_path) as _pdf:
        #             _raw = _pdf.pages[page_num - 1].extract_text()
        #             if _raw:
        #                 raw_page_text = _raw
        #     except Exception:
        #         pass
        # page_text = raw_page_text if raw_page_text else "\n".join(
        #     str(l).strip() for l in full_text[page_key].values()
        # )


        raw_page_text = ""
        if pdf_path:
            try:
                with pdfplumber.open(pdf_path) as _pdf:
                    _raw = _pdf.pages[page_num - 1].extract_text()
                    if _raw:
                        raw_page_text = _raw
            except Exception:
                pass
        page_text = raw_page_text if raw_page_text else "\n".join(
            str(l).strip() for l in full_text[page_key].values()
        )

        if "LAYOUT DETAILS" not in page_text.upper():
            # ── Only harvest from continuation pages of THIS AD report ──
            # Gate: page must look like a layout continuation:
            #   - has the ORDER|LINE|FIBRE level token column
            #   - has no other report title (avoids polluting from other templates)
            is_layout_continuation = (
                re.search(r'\b(ORDER|LINE|FIBRE|FIBER)\s*$', page_text, re.MULTILINE | re.IGNORECASE)
                and "AD Variable Data Capture" in page_text
                and "DESIGN DETAILS" not in page_text.upper()
            )
            if is_layout_continuation:
                cont_rows = _ad_parse_layout_details(page_text)
                cont_names = [r["Field Name"] for r in cont_rows if r.get("Field Name")]
                if cont_names:
                    layout_field_names = sorted(
                        set(layout_field_names) | set(cont_names),
                        key=len, reverse=True
                    )
            continue
        lm = re.search(
            r'LAYOUT\s+DETAILS.*?\n(.*?)(?=ORDER\s+LEVEL\s+SUMMARY|\Z)',
            page_text, re.DOTALL | re.IGNORECASE
        )

        if lm:
            rows = _ad_parse_layout_details(lm.group(1))
            names = [r["Field Name"] for r in rows if r.get("Field Name")]
            if names:
                layout_field_names = sorted(
                    set(layout_field_names) | set(names),
                    key=len, reverse=True
                )
            # ── Do NOT break — layout may span multiple pages.
            # Only stop once we've seen ORDER LEVEL SUMMARY which
            # signals the layout section is fully finished. ──
            if "ORDER LEVEL SUMMARY" in page_text.upper():
                break

    # ── Per-page extraction ──
    for page_key in sorted(full_text.keys(), key=lambda k: int(k.replace("page_", ""))):
        page_num = int(page_key.replace("page_", ""))
        raw_page_text = ""
        if pdf_path:
            try:
                with pdfplumber.open(pdf_path) as _pdf:
                    _raw = _pdf.pages[page_num - 1].extract_text()
                    if _raw:
                        raw_page_text = _raw
            except Exception:
                pass
        page_text = raw_page_text if raw_page_text else "\n".join(
            str(l).strip() for l in full_text[page_key].values()
        )
        page_text_upper = page_text.upper()

        page_tables = []

        # ── TABLE 1: DESIGN DETAILS ──────────────────────────
        if "DESIGN DETAILS" in page_text.upper():
            dm = re.search(
                r'DESIGN\s+DETAILS\s*\n(.*?)(?=LAYOUT\s+DETAILS|ORDER\s+LEVEL\s+SUMMARY|\Z)',
                page_text, re.DOTALL | re.IGNORECASE
            )
            if dm:
                design_rows = []
                pending_field = None
                for line in dm.group(1).splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    if re.match(r'^Field\s+Name\s+Default\s+Value', line, re.I):
                        continue
                    field, value = _ad_smart_design_split(line)
                    if field and value == "":
                        pending_field = field
                    elif field is None and value is None and pending_field:
                        design_rows.append({"Field Name": pending_field, "Default Value": line.strip()})
                        pending_field = None
                    else:
                        pending_field = None
                        if field:
                            design_rows.append({"Field Name": field, "Default Value": value or ""})
                if design_rows:
                    page_tables.append(design_rows)

        # ── TABLE 2: LAYOUT DETAILS ──────────────────────────
        if "LAYOUT DETAILS" in page_text.upper():
            lm = re.search(
                r'LAYOUT\s+DETAILS.*?\n(.*?)(?=ORDER\s+LEVEL\s+SUMMARY|\Z)',
                page_text, re.DOTALL | re.IGNORECASE
            )
            if lm:
                layout_rows = _ad_parse_layout_details(lm.group(1))
                if layout_rows:
                    page_tables.append(layout_rows)

        # ── TABLE 3: ORDER LEVEL SUMMARY ─────────────────────
        elif "LINE LEVEL SUMMARY" not in page_text_upper:
            curr_line_no = _get_page_line_no(page_text)
            layout_block = re.split(
                r'ORDER\s+LEVEL\s+SUMMARY|FIBRE\s+SUMMARY|Seq\s+Per\s+Value\s+Description\s+Code\s+Description',
                page_text,
                maxsplit=1,
                flags=re.IGNORECASE,
            )[0]
            header_m = re.search(
                r'Field\s+Name\s+Default\s+Value\s+Code\s+Description\s+Level\s*\n(.*)',
                layout_block,
                re.DOTALL | re.IGNORECASE,
            )
            if header_m:
                layout_block = header_m.group(1)
            layout_rows = _ad_parse_layout_details(layout_block)
            if curr_line_no and layout_rows:
                for prev_key in sorted(
                    all_page_results.keys(),
                    key=lambda k: int(k.replace("page_", "")),
                    reverse=True,
                ):
                    prev_text = "\n".join(str(l).strip() for l in full_text[prev_key].values())
                    if _get_page_line_no(prev_text) != curr_line_no:
                        continue

                    target_layout = None
                    for tbl in reversed(all_page_results[prev_key]):
                        if _is_ad_layout_table(tbl):
                            target_layout = tbl
                            break

                    if target_layout is None:
                        continue

                    existing_keys = {
                        (
                            str(r.get("Field Name", "")).strip(),
                            str(r.get("Code", "")).strip(),
                            str(r.get("Description", "")).strip(),
                            str(r.get("Level", "")).strip(),
                        )
                        for r in target_layout
                        if isinstance(r, dict)
                    }
                    for row in layout_rows:
                        row_key = (
                            str(row.get("Field Name", "")).strip(),
                            str(row.get("Code", "")).strip(),
                            str(row.get("Description", "")).strip(),
                            str(row.get("Level", "")).strip(),
                        )
                        if row_key in existing_keys:
                            continue
                        target_layout.append(dict(row))
                        existing_keys.add(row_key)
                    break

        fibre_rows = []
        fibre_m = re.search(
            r'(?:FIBRE\s+SUMMARY\s*\n)?Seq\s+Per\s+Value\s+Description\s+Code\s+Description\s*\n(.*?)(?=DESIGN\s+DETAILS|\Z)',
            page_text,
            re.DOTALL | re.IGNORECASE,
        )
        if fibre_m:
            fibre_rows = _ad_parse_fibre_summary(fibre_m.group(1))
            if fibre_rows:
                curr_line_no = _get_page_line_no(page_text)
                merged_fibre = False
                if curr_line_no:
                    for prev_key in sorted(
                        all_page_results.keys(),
                        key=lambda k: int(k.replace("page_", "")),
                        reverse=True,
                    ):
                        prev_text = "\n".join(str(l).strip() for l in full_text[prev_key].values())
                        if _get_page_line_no(prev_text) != curr_line_no:
                            continue

                        target_fibre = None
                        for tbl in reversed(all_page_results[prev_key]):
                            if _is_ad_fibre_summary_table(tbl):
                                target_fibre = tbl
                                break

                        if target_fibre is None:
                            continue

                        existing_pairs = {
                            (
                                str(r.get("Code", "")).strip(),
                                str(r.get("Description", "")).strip(),
                            )
                            for r in target_fibre
                            if isinstance(r, dict)
                        }
                        for row in fibre_rows:
                            row_key = (
                                str(row.get("Code", "")).strip(),
                                str(row.get("Description", "")).strip(),
                            )
                            if row_key in existing_pairs:
                                continue
                            target_fibre.append(dict(row))
                            existing_pairs.add(row_key)
                        merged_fibre = True
                        break

                if not merged_fibre:
                    page_tables.append(fibre_rows)

        # if "ORDER LEVEL SUMMARY" in page_text.upper():
        #     sm = re.search(
        #         r'ORDER\s+LEVEL\s+SUMMARY\s*\n(.*?)(?=LINE\s+LEVEL\s+SUMMARY|DESIGN\s+DETAILS|AD\s+Variable|\Z)',
        #         page_text, re.DOTALL | re.IGNORECASE
        #     )
        #     if sm:
        #         summary_rows = _ad_parse_order_summary(sm.group(1), layout_field_names)
        #         if summary_rows:
        #             page_tables.append(summary_rows)

        if "ORDER LEVEL SUMMARY" in page_text.upper():
            sm = re.search(
                r'ORDER\s+LEVEL\s+SUMMARY\s*(.*?)(?=LINE\s+LEVEL\s+SUMMARY|DESIGN\s+DETAILS|AD\s+Variable|\Z)',
                page_text, re.DOTALL | re.IGNORECASE
            )
            if not sm:
                sm = re.search(
                    r'(?:Seq\s+Code\s+Field.*?\n)(.*?)(?=LINE\s+LEVEL\s+SUMMARY|DESIGN\s+DETAILS|AD\s+Variable|\Z)',
                    page_text, re.DOTALL | re.IGNORECASE
                )
            if sm:
                summary_rows = _ad_parse_order_summary(sm.group(1), layout_field_names)
                # ── FIX: ORDER LEVEL SUMMARY header is last line of this page,
                #    data rows are on the next page. Look ahead and parse them now. ──
                if not summary_rows:
                    next_page_key = f"page_{page_num + 1}"
                    next_page_text = ""
                    if pdf_path:
                        try:
                            with pdfplumber.open(pdf_path) as _pdf:
                                if page_num < len(_pdf.pages):
                                    next_page_text = _pdf.pages[page_num].extract_text() or ""
                        except Exception:
                            pass
                    if next_page_text and re.search(r'Seq\s+Code\s+Field\s+Name', next_page_text, re.I):
                        pre_lls = re.split(
                            r'LINE\s+LEVEL\s+SUMMARY', next_page_text, maxsplit=1, flags=re.IGNORECASE
                        )[0]
                        summary_rows = _ad_parse_order_summary(pre_lls, layout_field_names)
                # ── END FIX ──
                if summary_rows:
                    page_tables.append(summary_rows)
                else:
                    page_tables.append([])

        # ── TABLE 3 CONTINUATION ─────────────────────────────
        elif "ORDER LEVEL SUMMARY" not in page_text.upper():
            curr_line_no = _get_page_line_no(page_text)
            if curr_line_no:
                clean_text = re.split(
                    r'LINE\s+LEVEL\s+SUMMARY', page_text, maxsplit=1, flags=re.IGNORECASE
                )[0]
                if re.search(r'\b(?:FIBRE|FIBER)\s+SUMMARY\b', clean_text, re.IGNORECASE):
                    continuation_rows = []
                else:
                    continuation_rows = _ad_parse_order_summary(clean_text, layout_field_names)

                for prev_key in sorted(all_page_results.keys(),
                                    key=lambda k: int(k.replace("page_", "")), reverse=True):
                    prev_text = "\n".join(str(l).strip() for l in full_text[prev_key].values())
                    if _get_page_line_no(prev_text) != curr_line_no:
                        continue

                    target_tbl = None
                    for tbl in reversed(all_page_results[prev_key]):
                        if _is_ad_order_summary_table(tbl):
                            target_tbl = tbl
                            break

                    if target_tbl is None:
                        continue

                    # ── FIX: patch last row with stray leading fragments ──────
                    # e.g. "only" on page 4 belongs to seq 18 (POLYURETHANE)
                    # on page 3 — detected by pre-scanning before first seq row.
                    leading_patches = _extract_leading_stray_patches(clean_text)
                    if leading_patches and target_tbl:
                        last_row = target_tbl[-1]
                        for col, value in leading_patches.items():
                            existing = last_row.get(col, "")
                            last_row[col] = (existing + " " + value).strip() if existing else value
                    # ── END FIX ──────────────────────────────────────────────

                    already_codes = {
                        str(r.get("Code", "")).strip()
                        for r in target_tbl
                        if isinstance(r, dict) and str(r.get("Code", "")).strip()
                    }
                    for row in continuation_rows:
                        code = str(row.get("Code", "")).strip()
                        if code and code in already_codes:
                            continue

                        row_copy = dict(row)
                        row_copy["Seq"] = str(len(target_tbl) + 1)
                        target_tbl.append(row_copy)
                        if code:
                            already_codes.add(code)
                    break

        # ── TABLE 4: LINE LEVEL SUMMARY (explicit header on this page) ──
        if "LINE LEVEL SUMMARY" in page_text.upper():
            line_rows = _ad_parse_line_level_summary_text(page_text)
            line_detail_rows = _ad_parse_line_level_detail_rows(page_text, layout_field_names)

            # updated SIZE regex handles "SIZE PALLETS : 9687 L"
            size_count = len(re.findall(r'SIZE(?:\s+\w+)*\s*:\s*(?:\d+\s+)?\S+', page_text, re.I))

            if len(line_rows) < size_count and pdf_path:
                word_rows = _ad_parse_line_level_words(pdf_path, page_num)
                if len(word_rows) > len(line_rows):
                    line_rows = word_rows

            if line_rows:
                page_tables.append(line_rows)
            if line_detail_rows:
                page_tables.append(line_detail_rows)

        # ── TABLE 4 CONTINUATION: page has qty rows but no LINE LEVEL SUMMARY title ──
        # Detected by: no LINE LEVEL SUMMARY title, but has "Seq Entered Qty Ordered Qty" header.
        elif (
            "LINE LEVEL SUMMARY" not in page_text.upper()
            and re.search(r'Seq\s+Entered\s+Qty\s+Ordered\s+Qty', page_text, re.I)
        ):
            cont_rows = _ad_parse_line_level_summary_continuation(page_text)
            has_cont_detail_rows = bool(re.search(
                r'Seq\s+Entered\s+Qty\s+Ordered\s+Qty.*?\n(?:(?!FIBRE\s+SUMMARY).)*:',
                page_text,
                re.DOTALL | re.IGNORECASE,
            ))

            if cont_rows or has_cont_detail_rows:
                # Find the most recent previous page that has a line-level table
                # and optionally a detail table
                prev_pages_sorted = sorted(
                    [p for p in all_page_results if _page_num(p) is not None and _page_num(p) < page_num],
                    key=lambda p: _page_num(p),
                    reverse=True,
                )

                curr_line_no = _get_page_line_no(page_text)
                curr_order_key = _get_page_order_key(_sorted_page_text_lines(full_text, page_key))

                target_page = None
                target_tbl = None
                target_detail_tbl = None
                for prev_page in prev_pages_sorted:
                    prev_text = "\n".join(
                        str(l).strip() for l in full_text.get(prev_page, {}).values()
                    )
                    prev_line_no = _get_page_line_no(prev_text)
                    prev_order_key = _get_page_order_key(_sorted_page_text_lines(full_text, prev_page))
                    same_context = (
                        (curr_order_key and prev_order_key and curr_order_key == prev_order_key)
                        or (curr_line_no and prev_line_no and curr_line_no == prev_line_no)
                    )
                    if not same_context:
                        continue

                    for tbl in all_page_results.get(prev_page, []):
                        # Line-level qty table
                        if (
                            isinstance(tbl, list) and tbl
                            and isinstance(tbl[0], dict)
                            and "Entered Qty" in tbl[0]
                        ):
                            target_tbl = tbl
                            target_page = prev_page
                        # Detail table: has Seq + Field Name + Default Value
                        # but NOT Code (which would be ORDER LEVEL SUMMARY)
                        if (
                            isinstance(tbl, list) and tbl
                            and isinstance(tbl[0], dict)
                            and "Field Name" in tbl[0]
                            and "Default Value" in tbl[0]
                            and "Seq" in tbl[0]
                            and "Code" not in tbl[0]
                        ):
                            target_detail_tbl = tbl
                    if target_tbl is not None:
                        break

                # ── Backfill SIZE and append new qty rows ──
                if target_tbl is None:
                    own_rows = [
                        row for row in cont_rows
                        if isinstance(row, dict) and "__size_backfill__" not in row
                    ]
                    if own_rows:
                        page_tables.append(own_rows)

                continuation_backfill_seq = ""
                if target_tbl is not None:
                    for data_row in reversed(target_tbl):
                        if isinstance(data_row, dict):
                            continuation_backfill_seq = str(data_row.get("Seq", "")).strip()
                            if continuation_backfill_seq:
                                break

                    for row in cont_rows:
                        if "__size_backfill__" in row:
                            # Patch the last row of the previous table missing its Size
                            for data_row in reversed(target_tbl):
                                if isinstance(data_row, dict) and not data_row.get("Size"):
                                    data_row["Size"] = row["__size_backfill__"]
                                    break
                        else:
                            target_tbl.append(row)

                # ── Append detail rows (SIZE PALLETS : 9687 L etc.) ──
                seq_m = re.search(
                    r'Seq\s+Entered\s+Qty\s+Ordered\s+Qty.*?\n(.*?)(?=\Z)',
                    page_text, re.DOTALL | re.IGNORECASE
                )
                if seq_m:
                    cont_detail_rows = _ad_parse_line_level_detail_rows(
                        page_text="",
                        known_field_names=layout_field_names,
                        section_text=seq_m.group(1),
                        allow_backfill=True,
                    )
                    if cont_detail_rows:
                        if target_tbl is None or target_page is None:
                            own_detail_rows = [
                                row for row in cont_detail_rows
                                if isinstance(row, dict) and not row.get("__detail_backfill__")
                            ]
                            if own_detail_rows:
                                page_tables.append(own_detail_rows)
                        else:
                            if target_detail_tbl is None:
                                target_detail_tbl = []
                                all_page_results.setdefault(target_page, []).append(target_detail_tbl)

                            existing_pairs = {
                                (
                                    str(r.get("Seq", "")).strip(),
                                    str(r.get("Field Name", "")).strip().upper(),
                                )
                                for r in target_detail_tbl
                                if isinstance(r, dict)
                            }
                            for dr in cont_detail_rows:
                                if not isinstance(dr, dict):
                                    continue

                                if dr.get("__detail_backfill__"):
                                    backfill_seq = continuation_backfill_seq
                                    if not backfill_seq:
                                        for existing_row in reversed(target_detail_tbl):
                                            if not isinstance(existing_row, dict):
                                                continue
                                            backfill_seq = str(existing_row.get("Seq", "")).strip()
                                            if backfill_seq:
                                                break
                                    field_name = str(dr.get("Field Name", "")).strip()
                                    pair = (backfill_seq, field_name.upper())
                                    if backfill_seq and field_name and pair not in existing_pairs:
                                        target_detail_tbl.append({
                                            "Seq": backfill_seq,
                                            "Field Name": field_name,
                                            "Default Value": str(dr.get("Default Value", "")).strip(),
                                        })
                                        existing_pairs.add(pair)
                                    continue

                                seq = str(dr.get("Seq", "")).strip()
                                field_name = str(dr.get("Field Name", "")).strip()
                                pair = (seq, field_name.upper())
                                if seq and field_name and pair in existing_pairs:
                                    continue

                                target_detail_tbl.append(dr)
                                if seq and field_name:
                                    existing_pairs.add(pair)

        if page_tables:
            all_page_results[page_key] = page_tables

    return all_page_results if all_page_results else {}


def _ad_parse_line_level_summary_text(page_text: str) -> list:
    m = re.search(
        r'LINE\s+LEVEL\s+SUMMARY\s*\n(.*?)(?=FIBRE\s+SUMMARY|FIBER\s+SUMMARY|\Z)',
        page_text, re.DOTALL | re.IGNORECASE
    )
    if not m:
        return []

    rows_out = []
    pending = None

    for line in m.group(1).splitlines():
        line = line.strip()
        if not line or re.match(r'^Seq\s+Entered', line, re.I):
            continue

        # size_m = re.search(r'SIZE(?:\s+\w+)*\s*:\s*(?:\d+\s+)?([A-Z0-9/]+(?:\.\d+)?|\d+(?:\.\d+)?)\s*$', line, re.I)

        # if size_m and not re.match(r'^\d', line):
        #     if pending is not None:
        #         pending["Size"] = size_m.group(1).upper()
        #         rows_out.append(pending)
        #         pending = None
        #     continue

        size_m = re.search(r'SIZE(?:\s+\w+)*\s*:\s*(?:\d+\s+)?([A-Z0-9/]+(?:\.\d+)?|\d+(?:\.\d+)?)\s*$', line, re.I)

        if size_m and not re.match(r'^\d', line) and re.match(r'^SIZE\b', line, re.I):
            if pending is not None:
                pending["Size"] = size_m.group(1).upper()
                rows_out.append(pending)
                pending = None
            continue

        qty_m = re.match(r'^(\d+)\s+(\d[\d,]*)\s+(\d[\d,]*)\s*$', line)
        if qty_m:
            if pending is not None:
                rows_out.append(pending)
            pending = {
                "Seq":         qty_m.group(1),
                "Entered Qty": qty_m.group(2).replace(",", ""),
                "Ordered Qty": qty_m.group(3).replace(",", ""),
                "Size":        ""
            }
            continue

    if pending is not None:
        rows_out.append(pending)

    return rows_out


# ── AD REPORT: multi-column space-separated KV line parser ──
AD_HEADER_KEYS_SORTED = sorted([
    "Engineering Number", "Order Number", "Line Number", "Item Number",
    "Product Group", "Format Number", "Revision",
    "Customer PO No", "Special Logic", "MFG Notes",
    "Ordered Quantity", "Web Confirmation No", "GOES Order Line",
    "Order Type", "Date Ordered", "Ordered Item",
    "Texas Xref No", "Customer Service Rep",
    "Production Method", "Planner Code", "Entry Type",
    "Entry Status", "Artwork Hold", "DoubleKey Required",
    "Ordered By", "Run Date", "Page",
], key=len, reverse=True)

def parse_ad_header_line(line: str) -> list:
    line = line.strip()
    if not line:
        return []
    line_lower = line.lower()
    hits = []
    for key in AD_HEADER_KEYS_SORTED:
        pos = line_lower.find(key.lower())
        if pos == -1:
            continue
        # Avoid substring collision with already-found hits
        overlap = any(h[0] <= pos < h[1] or pos <= h[0] < pos + len(key) for h in hits)
        if not overlap:
            hits.append((pos, pos + len(key), key))
    if len(hits) < 2:  # Only use if 2+ keys found on same line
        return []
    hits.sort(key=lambda h: h[0])
    results = []
    for i, (start, end, key) in enumerate(hits):
        next_start = hits[i + 1][0] if i + 1 < len(hits) else len(line)
        value = line[end:next_start].strip().strip(':').strip()
        if value:
            results.append({key: value})
    return results

# ── helper ───────────────────────────────────────────────────────────────────


def _fill_missing_seq_in_line_detail_tables(tables_by_page: dict) -> dict:
    if not isinstance(tables_by_page, dict):
        return tables_by_page

    out = {}
    for page, tables in tables_by_page.items():
        if not isinstance(tables, list):
            out[page] = tables
            continue

        normalized = []
        for table in tables:
            if not isinstance(table, list) or not table or not isinstance(table[0], dict):
                normalized.append(table)
                continue

            first_keys = set(table[0].keys())
            if first_keys != {"Seq", "Field Name", "Default Value"}:
                normalized.append(table)
                continue

            last_seq = ""
            fixed_rows = []
            for row in table:
                if not isinstance(row, dict):
                    fixed_rows.append(row)
                    continue

                row_copy = dict(row)
                seq = str(row_copy.get("Seq", "")).strip()
                if seq:
                    last_seq = seq
                elif last_seq:
                    row_copy["Seq"] = last_seq
                fixed_rows.append(row_copy)

            normalized.append(fixed_rows)

        out[page] = normalized

    return out


def _ad_line_level_row_keys(table) -> set:
    if not _is_line_level_table(table):
        return set()

    keys = set()
    for row in table:
        if not isinstance(row, dict):
            continue
        seq = str(row.get("Seq", "")).strip()
        entered = str(row.get("Entered Qty", "")).strip()
        ordered = str(row.get("Ordered Qty", "")).strip()
        size = _normalize_line_level_size_value(row.get("Size", ""))
        if seq and (entered or ordered or size):
            keys.add((seq, size, entered, ordered))
    return keys


def _ad_line_detail_row_keys(table) -> set:
    if not _is_line_detail_table(table):
        return set()

    keys = set()
    for row in table:
        if not isinstance(row, dict):
            continue
        seq = str(row.get("Seq", "")).strip()
        field_name = str(row.get("Field Name", "")).strip().upper()
        default_value = str(row.get("Default Value", "")).strip()
        if seq and field_name:
            keys.add((seq, field_name, default_value))
    return keys


def _ad_page_text_from_full_text(full_text: dict, page: str) -> str:
    page_lines = (full_text or {}).get(page, {})
    if isinstance(page_lines, dict):
        return "\n".join(str(v).strip() for v in page_lines.values())
    return str(page_lines or "")

def _dedupe_ad_same_page_line_level_tables(tables: list) -> list:
    if not isinstance(tables, list):
        return tables

    line_key_sets = []
    for idx, table in enumerate(tables):
        keys = _ad_line_level_row_keys(table)
        if keys:
            line_key_sets.append((idx, keys))

    if len(line_key_sets) < 2:
        return tables

    drop_indexes = set()
    for idx, keys in line_key_sets:
        for other_idx, other_keys in line_key_sets:
            if idx == other_idx:
                continue
            if keys and keys.issubset(other_keys) and len(keys) < len(other_keys):
                drop_indexes.add(idx)
                break

    if not drop_indexes:
        return tables
    return [table for idx, table in enumerate(tables) if idx not in drop_indexes]

def _drop_ad_consumed_line_level_continuation_pages(tables_by_page: dict, full_text: dict) -> dict:
    if not isinstance(tables_by_page, dict) or not isinstance(full_text, dict):
        return tables_by_page
    
    is_ad_report = any(
        "AD Variable Data Capture Report" in str(line)
        for page_lines in full_text.values()
        for line in (
            page_lines.values()
            if isinstance(page_lines, dict)
            else str(page_lines).splitlines()
        )
    )
    if not is_ad_report:
        return tables_by_page


    out = {}
    sorted_pages = sorted(tables_by_page.keys(), key=lambda p: _page_num(p) or 10**9)
    active_context = ""
    seen_line_rows_by_context = {}
    seen_detail_rows_by_context = {}

    for idx, page in enumerate(sorted_pages):
        tables = tables_by_page.get(page)
        page_text = _ad_page_text_from_full_text(full_text, page)
        page_upper = page_text.upper()
        page_context = _get_page_order_key(_sorted_page_text_lines(full_text, page)) or _get_page_line_no(page_text)
        starts_new_ad_section = any(
            marker in page_upper
            for marker in (
                "AD VARIABLE DATA CAPTURE REPORT",
                "DESIGN DETAILS",
                "LAYOUT DETAILS",
                "ORDER LEVEL SUMMARY",
                "LINE LEVEL SUMMARY",
            )
        )

        if page_context:
            active_context = page_context
        elif starts_new_ad_section:
            active_context = page

        context_key = active_context or page

        is_line_continuation_page = (
            "LINE LEVEL SUMMARY" not in page_upper
            and "DESIGN DETAILS" not in page_upper
            and "LAYOUT DETAILS" not in page_upper
            and "ORDER LEVEL SUMMARY" not in page_upper
            and "FIBRE SUMMARY" not in page_upper
            and re.search(r'Seq\s+Entered\s+Qty\s+Ordered\s+Qty', page_text, re.I)
        )

        if not isinstance(tables, list):
            out[page] = tables
            continue

        tables = _dedupe_ad_same_page_line_level_tables(tables)
        seen_line_rows = seen_line_rows_by_context.setdefault(context_key, set())
        seen_detail_rows = seen_detail_rows_by_context.setdefault(context_key, set())
        kept_tables = []
        dropped_any_consumed_table = False

        for table in tables:
            line_keys = _ad_line_level_row_keys(table)
            if line_keys:
                if line_keys.issubset(seen_line_rows):
                    dropped_any_consumed_table = True
                    continue
                kept_tables.append(table)
                seen_line_rows.update(line_keys)
                continue

            detail_keys = _ad_line_detail_row_keys(table)
            if detail_keys:
                if detail_keys.issubset(seen_detail_rows):
                    dropped_any_consumed_table = True
                    continue
                kept_tables.append(table)
                seen_detail_rows.update(detail_keys)
                continue

            kept_tables.append(table)

        if dropped_any_consumed_table:
            if kept_tables:
                out[page] = kept_tables
            continue

        if not is_line_continuation_page:
            out[page] = kept_tables
            continue

        prev_page = sorted_pages[idx - 1] if idx > 0 else None
        prev_text = "\n".join(
            str(v).strip() for v in (full_text.get(prev_page, {}) or {}).values()

        ) if prev_page else ""
        same_line = prev_page and _get_page_line_no(prev_text) == _get_page_line_no(page_text)
        only_line_level_tables = all(
            isinstance(tbl, list)
            and tbl
            and isinstance(tbl[0], dict)
            and (
                "Entered Qty" in tbl[0]
                or set(tbl[0].keys()) == {"Seq", "Field Name", "Default Value"}
            )
            for tbl in tables
        )

        if same_line and only_line_level_tables:
            continue

        out[page] = kept_tables

    return out


def _backfill_missing_line_level_sizes(tables_by_page: dict, full_text: dict) -> dict:
    """
    For AD report pages where the LINE LEVEL table has an empty Size,
    recover the size from the raw page text (e.g. 'SIZE : 12.5').
    """
    if not isinstance(tables_by_page, dict) or not isinstance(full_text, dict):
        return tables_by_page

    SIZE_RE = re.compile(
        r'SIZE\s*:\s*([\d.]+(?:\s*[-鈭抅\s*[\d.]+)?|'
        r'(?:XXS|XS|S|M|L|XL|XXL|XXXL|[2-7]XL))',
        re.IGNORECASE,
    )

    out = {}
    for page, tables in tables_by_page.items():
        if not isinstance(tables, list):
            out[page] = tables
            continue

        # Check if any line-level table has empty sizes
        has_empty_size = False
        for tbl in tables:
            if not isinstance(tbl, list) or not tbl or not isinstance(tbl[0], dict):
                continue
            if "Entered Qty" not in tbl[0]:
                continue
            for row in tbl:
                if isinstance(row, dict) and not str(row.get("Size", "")).strip():
                    has_empty_size = True
                    break

        if not has_empty_size:
            out[page] = tables
            continue

        # Try to find SIZE in raw page text
        page_lines = full_text.get(page, {})
        page_text = "\n".join(str(v) for v in page_lines.values())

        # Also check previous page (size label sometimes on prev page for first line)
        page_num = _page_num(page)
        prev_page_key = f"page_{page_num - 1}" if page_num else None
        if prev_page_key and prev_page_key in full_text:
            prev_lines = full_text[prev_page_key]
            page_text = "\n".join(str(v) for v in prev_lines.values()) + "\n" + page_text

        m = SIZE_RE.search(page_text)
        recovered_size = m.group(1).strip() if m else ""

        if not recovered_size:
            out[page] = tables
            continue

        # Inject recovered size into empty-size rows
        new_tables = []
        for tbl in tables:
            if not isinstance(tbl, list) or not tbl or not isinstance(tbl[0], dict):
                new_tables.append(tbl)
                continue
            if "Entered Qty" not in tbl[0]:
                new_tables.append(tbl)
                continue

            new_tbl = []
            for row in tbl:
                if isinstance(row, dict) and not str(row.get("Size", "")).strip():
                    row = dict(row)
                    row["Size"] = recovered_size
                new_tbl.append(row)
            new_tables.append(new_tbl)
        out[page] = new_tables

    return out
