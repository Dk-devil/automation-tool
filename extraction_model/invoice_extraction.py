#T
import os
import re
import math
import sys

import pdfplumber
import pandas as pd
import camelot

from contextlib import contextmanager, redirect_stderr, redirect_stdout
from collections import Counter
from datetime import datetime
from pathlib import Path

try:
    from django.conf import settings
except Exception:
    settings = None

from extraction_model.nike_extraction import (
    _is_nike_woven_order_text,
    _extract_nike_equipment_header_kv_from_page,
    _trim_nike_woven_kv_lines,
    _is_nike_woven_col_table,
    _filter_nike_apparel_upc_flat_kv,
    _extract_nike_woven_below_points_from_pdf,
    _merge_nike_size_continuation_tables,
    _extract_nike_woven_tables_from_full_text,
    _is_nike_apparel_upc_pdf,
    _extract_nike_apparel_upc_tables,
)
from extraction_model.dbdr_extraction import (
    _is_dbdr_cut_style_pdf,
    _extract_dbdr_order_tables,
    _prefer_dbdr_order_tables,
    _is_dbdr_garment_parts_header,
    _semantic_dbdr_garment_parts_row,
)
from extraction_model.ad_extraction import (
    parse_ad_header_line,
    extract_ad_report_tables,
    _resolve_ad_order_context,
    _extract_ad_line_items_from_pages,
    _is_ad_order_summary_table,
    _merge_ad_page_tables,
    _repair_ad_order_summary_tables,
    _fill_missing_seq_in_line_detail_tables,
    _drop_ad_consumed_line_level_continuation_pages,
    _get_page_order_key,
    _backfill_missing_line_level_sizes,
)

RAW_PDF_SOURCE_DEBUG = os.environ.get("RAW_PDF_SOURCE_DEBUG", "1").strip().lower() not in {
    "0",
    "false",
    "no",
    "off",
}

INVOICE_LOG_DIRNAME = "invoice_extraction_logs"


class _TeeStream:
    """Mirror stdout/stderr to both the terminal and a log file."""

    def __init__(self, *streams):
        self.streams = streams
        self.encoding = getattr(streams[0], "encoding", "utf-8")

    def write(self, data):
        text = data if isinstance(data, str) else str(data)
        for stream in self.streams:
            stream.write(text)
        self.flush()
        return len(text)

    def flush(self):
        for stream in self.streams:
            try:
                stream.flush()
            except Exception:
                pass

    def isatty(self):
        for stream in self.streams:
            try:
                if stream.isatty():
                    return True
            except Exception:
                continue
        return False


def _safe_log_name(value: str, fallback: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", value or "").strip("._-")
    return cleaned[:80] or fallback


def _media_root() -> Path:
    if settings is not None and getattr(settings, "configured", False):
        media_root = getattr(settings, "MEDIA_ROOT", None)
        if media_root:
            return Path(media_root)
    return Path.cwd() / "media"


def build_invoice_log_path(pdf_path: str) -> str:
    log_dir = _media_root() / INVOICE_LOG_DIRNAME
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    pdf_name = _safe_log_name(Path(str(pdf_path)).name, "invoice")
    return str(log_dir / f"invoice__{pdf_name}__{timestamp}.log")


@contextmanager
def capture_invoice_logs(pdf_path: str):
    log_path = Path(build_invoice_log_path(pdf_path))
    log_path.parent.mkdir(parents=True, exist_ok=True)

    original_stdout = sys.stdout
    original_stderr = sys.stderr

    with log_path.open("a", encoding="utf-8", errors="replace") as log_file:
        tee_stdout = _TeeStream(original_stdout, log_file)
        tee_stderr = _TeeStream(original_stderr, log_file)

        with redirect_stdout(tee_stdout), redirect_stderr(tee_stderr):
            print("\n" + "=" * 80)
            print("[INVOICE EXTRACTION LOG START]")
            print(f"PDF: {pdf_path}")
            print(f"Saved to: {log_path}")
            print(f"Timestamp: {datetime.now().isoformat()}")
            print("=" * 80 + "\n")
            try:
                yield str(log_path)
            finally:
                print("\n" + "=" * 80)
                print("[INVOICE EXTRACTION LOG END]")
                print(f"Timestamp: {datetime.now().isoformat()}")
                print("=" * 80 + "\n")


# def _debug_raw_pdf_source(title: str, payload) -> None:
#     """Print raw pdfplumber/Camelot input before extraction cleanup changes it."""
#     if not RAW_PDF_SOURCE_DEBUG:
#         return

#     print("\n" + "=" * 80)
#     print(f"[RAW PDF DEBUG] {title}")
#     print("=" * 80)

#     try:
#         if isinstance(payload, pd.DataFrame):
#             if payload.empty:
#                 print("<empty dataframe>")
#             else:
#                 with pd.option_context(
#                     "display.max_rows", None,
#                     "display.max_columns", None,
#                     "display.max_colwidth", None,
#                     "display.width", 240,
#                 ):
#                     print(payload.to_string(index=False, header=False))
#         elif isinstance(payload, list):
#             if not payload:
#                 print("<empty list>")
#             else:
#                 for idx, row in enumerate(payload, start=1):
#                     print(f"{idx:04d}: {row!r}")
#         elif payload:
#             print(str(payload))
#         else:
#             print("<empty>")
#     except Exception as debug_err:
#         print(f"[RAW PDF DEBUG ERROR] {debug_err}")

#     print("=" * 80 + "\n")


def _debug_raw_pdf_source(title: str, payload) -> None:
    """Print raw pdfplumber/Camelot input before extraction cleanup changes it."""
    if not RAW_PDF_SOURCE_DEBUG:
        return

    try:
        if isinstance(payload, pd.DataFrame):
            if not payload.empty:
                with pd.option_context(
                    "display.max_rows", None,
                    "display.max_columns", None,
                    "display.max_colwidth", None,
                    "display.width", 240,
                ):
                    payload.to_string(index=False, header=False)
        elif isinstance(payload, list):
            if payload:
                for idx, row in enumerate(payload, start=1):
                    repr(row)
    except Exception:
        pass

_POSITIONED_COLON_GLYPHS = {"锛?", "：", "꞉", "Ŗē"}
_POSITIONED_RPAREN_GLYPHS = {"）", "ŖŠ"}
_POSITIONED_PUNCTUATION_GLYPHS = _POSITIONED_COLON_GLYPHS | _POSITIONED_RPAREN_GLYPHS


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

CHINESE_KEY_TRANSLATIONS = {
    "訂購單號": "Purchase Order No.",
    "供應商":   "Supplier",
    "聯絡人":   "Contact Person",
    "送貨地址": "Delivery Address",
    "客戶":     "Customer",
    "交貨日期": "Delivery Date",
    "CIF到港日期": "CIF Arrival Date",
    "付款方式": "Payment Terms",
    "款號":     "Style Number",
    "貨品及規格": "Product & Specification",
    "單價":     "Unit Price",
    "備注":     "Remarks",
    "批號":     "Batch No.",
    "顔色":     "Color",
    "顏色":     "Color",
    "總數":     "Total Qty",
    "總值":     "Total Value",
    "合計":     "Total",
    "日期":     "Date",
    "電話":     "Phone",
    "最後修改人":  "Last Modified By",
    "訂購確認人":  "Order Confirmed By",
    "最終核准":   "Final Approved By",
    "尺碼":     "Size",
    "行":       "Row",
    "產地":     "Country of Origin",
    # "PO":       "PO",
    # "COLOR":    "Color",
}

# Sorted longest-first so longer keys match before substrings
_SORTED_ZH_KEYS = sorted(CHINESE_KEY_TRANSLATIONS, key=len, reverse=True)

# Regex that matches any Chinese label (with optional ： or :) as a split boundary
_ZH_LABEL_SPLIT_RE = re.compile(
    r'(?<!\w)(' +
    '|'.join(re.escape(k) for k in _SORTED_ZH_KEYS) +
    r')\s*[：:]\s*',
    re.UNICODE,
)

def translate_chinese_key(key: str) -> str:
    """Return English translation for a Chinese key, or the key itself."""
    key = key.strip()
    # Direct match
    if key in CHINESE_KEY_TRANSLATIONS:
        return CHINESE_KEY_TRANSLATIONS[key]
    # Partial match — translate the Chinese portion, keep any suffix
    for zh, en in CHINESE_KEY_TRANSLATIONS.items():
        if zh in key:
            suffix = key.replace(zh, '').strip(' ：:')
            return f"{en} {suffix}".strip() if suffix else en
    return key

def split_chinese_mixed_line(line: str) -> list:
    """
    Split a pdfplumber line that contains multiple Chinese KV pairs.

    '供應商: PAXAR LIMITED 日期: 08/01/2026'
      → ['供應商: PAXAR LIMITED', '日期: 08/01/2026']
    """
    # Find all label-match positions
    positions = [(m.start(), m.end(), m.group(1))
                 for m in _ZH_LABEL_SPLIT_RE.finditer(line)]

    if not positions:
        return [line]

    segments = []
    for i, (start, end, label) in enumerate(positions):
        # Value runs from end of this label to start of next label
        next_start = positions[i + 1][0] if i + 1 < len(positions) else len(line)
        value_part = line[end:next_start].strip()
        segments.append(f"{label}: {value_part}")

    # If there is text BEFORE the first Chinese label, keep it as-is
    if positions[0][0] > 0:
        prefix = line[:positions[0][0]].strip()
        if prefix:
            segments.insert(0, prefix)

    return [s for s in segments if s.strip()]

def trim_value_at_zh_boundary(value: str) -> str:
    """
    Cut a value string at the point where a new Chinese label begins.
    '19/01/2026 付款方式: 月結30日'  →  '19/01/2026'
    """
    m = _ZH_LABEL_SPLIT_RE.search(value)
    if m and m.start() > 0:
        return value[:m.start()].strip()
    return value


_HIDDEN_COUNTRY_NAMES = [
    "DOMINICAN REPUBLIC",
    "EL SALVADOR",
    "SOUTH AFRICA",
    "LAOS P.D.R.",
    "HONG KONG",
    "COSTA RICA",
    "SRI LANKA",
    "AUSTRALIA",
    "BANGLADESH",
    "SWITZERLAND",
    "INDONESIA",
    "LITHUANIA",
    "NICARAGUA",
    "COLOMBIA",
    "CAMBODIA",
    "BULGARIA",
    "HONDURAS",
    "THAILAND",
    "MAURITIUS",
    "SINGAPORE",
    "ALGERIA",
    "BAHRAIN",
    "BELGIUM",
    "ROMANIA",
    "PAKISTAN",
    "MOLDOVA",
    "MOROCCO",
    "MALAYSIA",
    "DENMARK",
    "ECUADOR",
    "TUNISIA",
    "TURKEY/TÜRKİYE",
    "TURKEY/TURKIYE",
    "HUNGARY",
    "IRELAND",
    "ISRAEL",
    "JAMAICA",
    "JORDAN",
    "HOLLAND",
    "MEXICO",
    "POLAND",
    "TAIWAN",
    "BRAZIL",
    "CANADA",
    "FRANCE",
    "GREECE",
    "CHILE",
    "CHINA",
    "EGYPT",
    "HAITI",
    "INDIA",
    "ITALY",
    "MACAO",
    "MALTA",
    "SPAIN",
    "PERU",
]
_HIDDEN_COUNTRY_ALT = "|".join(
    re.escape(c).replace(r"\ ", r"\s+")
    for c in sorted(_HIDDEN_COUNTRY_NAMES, key=len, reverse=True)
)
_HIDDEN_COUNTRY_FABRIQUE_TAIL_RE = re.compile(
    rf"({_HIDDEN_COUNTRY_ALT})\s*(?:FABRIQ\w*|F\s+A\s+B\s+R\s+I\s+Q).*",
    re.IGNORECASE,
)
_HIDDEN_COUNTRY_LOOKUP_TAIL_RE = re.compile(
    rf"({_HIDDEN_COUNTRY_ALT})(?=\s+.*(?:_\d{{3,}}|\d{{5,}}\s+_)).*$",
    re.IGNORECASE,
)
_HIDDEN_COUNTRY_TRAIL_RE = re.compile(
    rf"[\s,;|/\\_-]*(?:{_HIDDEN_COUNTRY_ALT})\s*$",
    re.IGNORECASE,
)

def _strip_hidden_country_tail(key: str, value: str) -> str:
    """
    LibreOffice/PDF text extraction can expose hidden country lookup columns
    beside Nike/Avery order fields.  Remove those lookup tails without dropping
    legitimate values such as "Made in: THAILAND".
    """
    raw = str(value or "").strip()
    if not raw:
        return ""

    cleaned = _HIDDEN_COUNTRY_FABRIQUE_TAIL_RE.sub("", raw).strip(" :;|,/\\-_")
    cleaned = _HIDDEN_COUNTRY_LOOKUP_TAIL_RE.sub("", cleaned).strip(" :;|,/\\-_")

    # Some lookup tails do not include FABRIQUE in the PDF text layer, e.g.
    # "Total: 0 TURKEY/TÜRKİYE". Do not strip a country when the field itself
    # is expected to contain only an origin country.
    key_norm = str(key or "").strip().lower()
    if (
        "country" not in key_norm
        and key_norm not in {"made in", "coo", "coo in english", "coo in french"}
    ):
        cleaned = _HIDDEN_COUNTRY_TRAIL_RE.sub("", cleaned).strip(" :;|,/\\-_")
    elif re.match(r"^#?\s*N\s*/?\s*A", cleaned, re.IGNORECASE):
        cleaned = _HIDDEN_COUNTRY_TRAIL_RE.sub("", cleaned).strip(" :;|,/\\-_")

    return cleaned


def make_unique_columns(df):
    cols = pd.Series(df.columns)
    for dup in cols[cols.duplicated()].unique():
        dup_idx = cols[cols == dup].index.tolist()
        for i, idx in enumerate(dup_idx[1:], start=2):
            cols[idx] = f"{dup}_{i}"
    df.columns = cols
    return df

def table_to_json(df):
    df = make_unique_columns(df)
    json_data = []
    for _, row in df.iterrows():
        row_dict = {}
        for col, val in row.items():
            if pd.notna(col) and pd.notna(val):
                row_dict[str(col).strip()] = str(val).strip()
        if row_dict:
            json_data.append(row_dict)

    # ── Post-process: split any NF26-style gender+season merged values ──
    SEASON_MERGE_RE = re.compile(r'^(N|Y)\s*((?:F|S|SU|FA|SP)\d{2})$', re.IGNORECASE)
    SEASON_CODE_RE  = re.compile(r'^(?:F|S|SU|FA|SP)\d{2}$', re.IGNORECASE)

    for row in json_data:
        keys = list(row.keys())
        for i, key in enumerate(keys):
            m = SEASON_MERGE_RE.match(row[key])
            if m and i + 1 < len(keys):
                next_key = keys[i + 1]
                if not SEASON_CODE_RE.match(row.get(next_key, "")):
                    row[key]      = m.group(1).upper()
                    row[next_key] = m.group(2).upper()
    # ── End post-process ──

    return json_data

def split_merged_border_cells(df):
    """
    Generic fix for Camelot lattice merged cells.

    If a cell contains two strong tokens stuck together,
    split them and push second token into next column.
    """

    for row_idx in range(len(df)):

        for col_idx in range(len(df.columns)):

            val = df.iat[row_idx, col_idx]

            if not isinstance(val, str):
                continue

            val = val.strip()

            # Skip short cells
            if len(val) < 4:
                continue

            # Case: a trailing single-letter fragment really belongs to the next
            # column header/value, e.g. "COO\nS" + "IZE MATRIX" -> "COO" + "SIZE MATRIX".
            if col_idx + 1 < len(df.columns):
                next_val_raw = df.iat[row_idx, col_idx + 1]
                next_val = str(next_val_raw).strip()
                parts = [p.strip() for p in val.split("\n") if p.strip()]

                if (
                    len(parts) >= 2
                    and len(parts[-1]) == 1
                    and parts[-1].isalpha()
                    and next_val
                    and next_val[0].isalpha()
                ):
                    left_part = "\n".join(parts[:-1]).strip()
                    moved_prefix = parts[-1]
                    combined_next = f"{moved_prefix}{next_val}"

                    if left_part and re.match(r"^[A-Z][A-Z0-9 /#&().-]*$", left_part, re.IGNORECASE):
                        df.iat[row_idx, col_idx] = left_part
                        df.iat[row_idx, col_idx + 1] = combined_next
                        val = left_part

            # Case: a leading single-letter fragment belongs to the previous cell,
            # e.g. "AP626022L" + "P\n1021180" -> "AP626022LP" + "1021180".
            if col_idx > 0:
                prev_val_raw = df.iat[row_idx, col_idx - 1]
                prev_val = str(prev_val_raw).strip()
                m_prev = re.match(r"^([A-Za-z])\s*\n\s*([A-Za-z0-9][A-Za-z0-9\-#/ ]*)$", val)
                if prev_val and m_prev:
                    lead = m_prev.group(1)
                    remainder = m_prev.group(2).strip()

                    if re.search(r"[A-Za-z0-9]$", prev_val) and re.match(r"^\d", remainder):
                        df.iat[row_idx, col_idx - 1] = f"{prev_val}{lead}"
                        df.iat[row_idx, col_idx] = remainder
                        val = remainder


            # Detect pattern: text immediately followed by another token
            # Example: 27/05/20256003971-001
            # match = re.match(r"^(.+?)(\d{5,}[-\w]*)$", val)
            SIZE_MERGED = re.match(
                r"^([\d,]+\.?\d*)\s+(XS|S|M|L|XL|2XL|3XL|XXL)$", val, re.IGNORECASE
            )
            PIECE_MERGED = re.match(
                r"^(XS|S|M|L|XL|2XL|3XL|XXL)\s+([\d,]+\.?\d*)$", val, re.IGNORECASE
            )
            match = re.match(r"^(.+?)([A-Za-z]+\d{2,}[-\w]*)$", val)

            # Case: "1,843.00 XS" — quantity+size merged, next col has PIECE
            # Case: "1,843.00 XS" — quantity+size merged, next col has PIECE
            if SIZE_MERGED and col_idx + 1 < len(df.columns):
                next_val = str(df.iat[row_idx, col_idx + 1]).strip().upper()
                if next_val in ("PIECE", "PCS", "PC", ""):
                    qty = SIZE_MERGED.group(1)   # e.g. "1,843.00"
                    size = SIZE_MERGED.group(2).upper()  # e.g. "XS"
                    # Put quantity+PIECE together in next col, size in current col
                    df.iat[row_idx, col_idx] = size
                    df.iat[row_idx, col_idx + 1] = f"{qty} {next_val}".strip()
                continue

            # Case: "XS 1,843.00" — size+quantity merged, next col empty
            if PIECE_MERGED and col_idx + 1 < len(df.columns):
                next_val = str(df.iat[row_idx, col_idx + 1]).strip()
                if not next_val:
                    df.iat[row_idx, col_idx] = PIECE_MERGED.group(1).upper()  # Size
                    df.iat[row_idx, col_idx + 1] = PIECE_MERGED.group(2)      # Quantity
                continue

            if match:
                left_part = match.group(1).strip()
                right_part = match.group(2).strip()

                if col_idx + 1 < len(df.columns):
                    next_val = df.iat[row_idx, col_idx + 1]

                    if not str(next_val).strip():
                        df.iat[row_idx, col_idx] = left_part
                        df.iat[row_idx, col_idx + 1] = right_part

    return df

_CAMELOT_SPACED_NUMS_RE = re.compile(r'^([\d,]+)\s{2,}([\d,]+)$')

def _fix_camelot_spaced_merged_numbers(df):
    """
    Fix Camelot lattice artifact where two numbers from adjacent PDF cells
    get merged into one DataFrame cell separated by large whitespace.

    Example:  '2,400              300'  ->  col N='2,400', col N+1='300'
              '39,500              900' ->  col N='39,500', col N+1='900'

    Only splits when the immediately following column is empty, so no
    existing data is ever overwritten.
    """
    df = df.copy()
    for row_idx in range(len(df)):
        for col_idx in range(len(df.columns) - 1):
            val = str(df.iloc[row_idx, col_idx]).strip()
            m = _CAMELOT_SPACED_NUMS_RE.match(val)
            if not m:
                continue
            next_val = str(df.iloc[row_idx, col_idx + 1]).strip()
            if next_val:  # never overwrite an existing value
                continue
            df.iloc[row_idx, col_idx]     = m.group(1)
            df.iloc[row_idx, col_idx + 1] = m.group(2)
    return df

# def process_table(df, prev_headers=None):

#     if df is None or df.empty:
#         return None, prev_headers

#     # --------------------------------------------------
#     # Basic cleaning
#     # --------------------------------------------------
#     df = df.dropna(how="all").reset_index(drop=True)

#     if df.empty:
#         return None, prev_headers

#     df = df.astype(str).apply(lambda col: col.str.strip())

#     # --------------------------------------------------
#     # PRESERVE EMPTY COLUMNS + FIX SHIFTED CELLS
#     # --------------------------------------------------
#     print("\n" + "=" * 80)
#     print("[DEBUG TABLE FIX] START — preserve empty cols")
#     print("=" * 80)

#     expected_cols = len(df.columns)

#     print(f"[DEBUG TABLE FIX] expected_cols={expected_cols}")
#     print(f"[DEBUG TABLE FIX] original_shape={df.shape}")

#     normalized_rows = []

#     for row_idx, row in enumerate(df.values.tolist()):

#         print("\n" + "-" * 80)
#         print(f"[DEBUG TABLE FIX] RAW ROW {row_idx}")
#         print("-" * 80)
#         print(row)

#         fixed_row = []

#         for col_idx, cell in enumerate(row):

#             # Preserve empty columns
#             if cell is None:

#                 print(
#                     f"[DEBUG TABLE FIX] row={row_idx} col={col_idx} "
#                     f"-> None converted to empty string"
#                 )

#                 fixed_row.append("")
#                 continue

#             text = str(cell)

#             # Normalize whitespace only
#             text = re.sub(r"[ \t]+", " ", text)
#             text = re.sub(r"\n+", "\n", text)

#             cleaned = text.strip()

#             print(
#                 f"[DEBUG TABLE FIX] row={row_idx} col={col_idx} "
#                 f"raw={repr(cell)} cleaned={repr(cleaned)}"
#             )

#             fixed_row.append(cleaned)

#         # NEVER REMOVE EMPTY CELLS

#         # pad safely
#         if len(fixed_row) < expected_cols:

#             print(
#                 f"[DEBUG TABLE FIX] row={row_idx} "
#                 f"padding missing cols: "
#                 f"{expected_cols - len(fixed_row)}"
#             )

#             fixed_row.extend(
#                 [""] * (expected_cols - len(fixed_row))
#             )

#         # truncate overflow safely
#         if len(fixed_row) > expected_cols:

#             print(
#                 f"[DEBUG TABLE FIX] row={row_idx} "
#                 f"truncating extra cols: "
#                 f"{len(fixed_row) - expected_cols}"
#             )

#         fixed_row = fixed_row[:expected_cols]

#         print(f"[DEBUG TABLE FIX] NORMALIZED ROW {row_idx}")
#         print(fixed_row)

#         normalized_rows.append(fixed_row)

#     # rebuild dataframe
#     df = pd.DataFrame(
#         normalized_rows,
#         columns=df.columns
#     )

#     print("\n" + "=" * 80)
#     print("[DEBUG TABLE FIX] AFTER NORMALIZATION")
#     print("=" * 80)

#     try:
#         with pd.option_context(
#             "display.max_rows", None,
#             "display.max_columns", None,
#             "display.max_colwidth", None,
#             "display.width", 240,
#         ):
#             print(df.to_string(index=False))
#     except Exception as debug_err:
#         print(f"[DEBUG TABLE FIX ERROR] {debug_err}")

#     # --------------------------------------------------
#     # NO ROW MERGING
#     # --------------------------------------------------
#     #
#     # This PDF already has correct Camelot rows.
#     # IM# rows are template artifacts.
#     #
#     # So DO NOT merge rows.
#     # --------------------------------------------------

#     print("\n" + "=" * 80)
#     print("[DEBUG TABLE FIX] SKIPPING MULTILINE MERGE")
#     print("[DEBUG TABLE FIX] Using Camelot rows as-is")
#     print("=" * 80)

#     # --------------------------------------------------
#     # FIX SPLIT SEASON CODE (F + A26 -> FA26)
#     # --------------------------------------------------
#     print("\n" + "=" * 80)
#     print("[DEBUG TABLE FIX] START — repair split season codes")
#     print("=" * 80)

#     for idx in range(len(df)):

#         try:
#             season_val = str(df.iloc[idx, 5]).strip()
#             fabric_val = str(df.iloc[idx, 6]).strip()

#             print(
#                 f"[DEBUG SEASON FIX] row={idx} "
#                 f"season={repr(season_val)} "
#                 f"fabric={repr(fabric_val)}"
#             )

#             # Example:
#             # season = "F"
#             # fabric = "A26"
#             #
#             # becomes:
#             # season = "FA26"
#             # fabric = ""

#             if (
#                 re.fullmatch(r"[A-Z]", season_val)
#                 and re.fullmatch(r"[A-Z0-9]{2,5}", fabric_val)
#             ):

#                 repaired = season_val + fabric_val

#                 print(
#                     f"[DEBUG SEASON FIX] repairing row={idx} "
#                     f"{repr(season_val)} + {repr(fabric_val)} "
#                     f"-> {repr(repaired)}"
#                 )

#                 df.iloc[idx, 5] = repaired
#                 df.iloc[idx, 6] = ""

#         except Exception as e:

#             print(
#                 f"[DEBUG SEASON FIX ERROR] row={idx} error={e}"
#             )
#         # --------------------------------------------------
#         # FIX GCW + TEAM CODE SPLIT
#         # --------------------------------------------------
#         print("\n" + "=" * 80)
#         print("[DEBUG GCW FIX] START — repair GCW split")
#         print("=" * 80)

#         for idx in range(len(df)):

#             try:

#                 gcw_val = str(df.iloc[idx, 2]).strip()
#                 team_val = str(df.iloc[idx, 3]).strip()

#                 print(
#                     f"[DEBUG GCW FIX] row={idx} "
#                     f"gcw={repr(gcw_val)} "
#                     f"team={repr(team_val)}"
#                 )

#                 if (
#                     re.match(r"^GCW#\d+$", gcw_val, re.IGNORECASE)
#                     and re.match(r"^[A-Z0-9]+$", team_val, re.IGNORECASE)
#                 ):

#                     repaired = f"{gcw_val} {team_val}"

#                     print(
#                         f"[DEBUG GCW FIX] repairing row={idx} "
#                         f"-> {repr(repaired)}"
#                     )

#                     df.iloc[idx, 2] = repaired
#                     df.iloc[idx, 3] = ""

#             except Exception as e:

#                 print(
#                     f"[DEBUG GCW FIX ERROR] row={idx} error={e}"
#                 )


#     # --------------------------------------------------
#     # REMOVE TEMPLATE ARTIFACT ROWS
#     # --------------------------------------------------
#     #
#     # Example:
#     # ['', '', '', '', '', '', '', 'IM#']
#     #
#     # These are Avery template placeholders.
#     # --------------------------------------------------

#     artifact_rows = []

#     for idx in range(len(df)):

#         row_values = [
#             str(v).strip()
#             for v in df.iloc[idx].tolist()
#         ]

#         non_empty = [v for v in row_values if v]

#         is_artifact = (
#             len(non_empty) == 1
#             and non_empty[0] == "IM#"
#         )

#         if is_artifact:

#             print(
#                 f"[DEBUG TABLE FIX] "
#                 f"REMOVING TEMPLATE ROW idx={idx}"
#             )

#             artifact_rows.append(idx)

#     if artifact_rows:
#         df = df.drop(index=artifact_rows).reset_index(drop=True)

#     print("\n" + "=" * 80)
#     print("[DEBUG TABLE FIX] FINAL DATAFRAME")
#     print("=" * 80)

#     try:
#         with pd.option_context(
#             "display.max_rows", None,
#             "display.max_columns", None,
#             "display.max_colwidth", None,
#             "display.width", 240,
#         ):
#             print(df.to_string(index=False))
#     except Exception as debug_err:
#         print(f"[DEBUG TABLE FIX ERROR] {debug_err}")

#     print("=" * 80 + "\n")

#     # Normalize possible LibreOffice booleans
#     df.replace({"True": "TRUE", "False": "FALSE"}, inplace=True)

#     # --------------------------------------------------
#     # BOOLEAN NORMALIZATION (1/0 -> TRUE/FALSE)
#     # --------------------------------------------------
#     for col in df.columns:

#         values = df[col].astype(str).str.strip().str.upper()

#         if len(values) == 0:
#             continue

#         boolean_like = values.isin(["1", "0", "TRUE", "FALSE", "", "NIL"])

#         ratio = boolean_like.sum() / max(1, len(values))

#         # If column behaves like boolean
#         if ratio > 0.7:

#             df[col] = values.replace({
#                 "1": "TRUE",
#                 "0": "FALSE"
#             })

#     # --------------------------------------------------
#     # HEADER DETECTION (Continuation Safe)
#     # --------------------------------------------------
#     header_row_raw = df.iloc[0].astype(str).tolist()
#     header_row = [h.lower().strip() for h in header_row_raw]

#     def is_real_header(row):

#         joined = " ".join(row)

#         has_item = "item" in joined
#         has_fit = "fit" in joined
#         has_lead = "lead" in joined

#         has_season = "season" in joined
#         has_coo = "coo" in joined
#         has_quantity = "quantity" in joined
#         has_po = "po" in joined

#         has_qty = "qty" in joined
#         has_upc = "upc" in joined
#         has_crd = "crd" in joined
#         has_fabric = "fabric" in joined
#         has_style = "style" in joined

#         starts_with_product = any(
#             cell.strip().startswith("HS-")
#             for cell in row
#         )

#         starts_with_atv = any(
#             cell.strip().startswith("ATV")
#             for cell in row
#         )

#         if starts_with_product or starts_with_atv:
#             return False

#         if has_item and (has_fit or has_lead):
#             return True

#         if has_item and has_season and has_coo and has_quantity:
#             return True

#         if has_po and has_season and has_quantity and has_coo:
#             return True

#         if has_upc and has_qty and (has_crd or has_fabric or has_style):
#             return True

#         if has_upc and has_qty and has_po:
#             return True

#         return False

#     if is_real_header(header_row):

#         headers = [
#             str(h).strip().upper() if str(h).strip()
#             else f"COL_{i}"
#             for i, h in enumerate(df.iloc[0])
#         ]

#         df = df.iloc[1:].reset_index(drop=True)

#     elif prev_headers and len(prev_headers) == df.shape[1]:

#         headers = prev_headers

#     else:

#         headers = [f"col_{i}" for i in range(df.shape[1])]

#     # --------------------------------------------------
#     # ALIGN HEADER LENGTH
#     # --------------------------------------------------
#     if len(headers) < df.shape[1]:
#         headers += [
#             f"col_{i}"
#             for i in range(len(headers), df.shape[1])
#         ]

#     elif len(headers) > df.shape[1]:
#         headers = headers[:df.shape[1]]

#     df.columns = headers

#     # --------------------------------------------------
#     # HEADER NORMALIZATION
#     # --------------------------------------------------
#     df.columns = [
#         str(col).strip().upper()
#         for col in df.columns
#     ]

#     # --------------------------------------------------
#     # FINAL CLEANUP
#     # --------------------------------------------------
#     df = df.loc[
#         ~(df.apply(
#             lambda row: all(cell == "" for cell in row),
#             axis=1
#         ))
#     ].reset_index(drop=True)

#     if df.empty:
#         return None, headers

#     # --------------------------------------------------
#     # RETURN
#     # --------------------------------------------------
#     return table_to_json(df), headers


def process_table(df, prev_headers=None):

    if df is None or df.empty:
        return None, prev_headers

    # --------------------------------------------------
    # Basic cleaning
    # --------------------------------------------------
    df = df.dropna(how="all").reset_index(drop=True)

    if df.empty:
        return None, prev_headers

    df = df.astype(str).apply(lambda col: col.str.strip())

    # --------------------------------------------------
    # PRESERVE EMPTY COLUMNS + FIX SHIFTED CELLS
    # --------------------------------------------------
    expected_cols = len(df.columns)
    normalized_rows = []

    for row_idx, row in enumerate(df.values.tolist()):

        fixed_row = []

        for col_idx, cell in enumerate(row):

            # Preserve empty columns
            if cell is None:
                fixed_row.append("")
                continue

            text = str(cell)

            # Normalize whitespace only
            text = re.sub(r"[ \t]+", " ", text)
            text = re.sub(r"\n+", "\n", text)

            cleaned = text.strip()
            fixed_row.append(cleaned)

        # NEVER REMOVE EMPTY CELLS

        # pad safely
        if len(fixed_row) < expected_cols:
            fixed_row.extend([""] * (expected_cols - len(fixed_row)))

        # truncate overflow safely
        fixed_row = fixed_row[:expected_cols]

        normalized_rows.append(fixed_row)

    # rebuild dataframe
    df = pd.DataFrame(normalized_rows, columns=df.columns)

    # --------------------------------------------------
    # NO ROW MERGING
    # --------------------------------------------------
    #
    # This PDF already has correct Camelot rows.
    # IM# rows are template artifacts.
    #
    # So DO NOT merge rows.
    # --------------------------------------------------

    # --------------------------------------------------
    # FIX SPLIT SEASON CODE (F + A26 -> FA26)
    # --------------------------------------------------
    for idx in range(len(df)):

        try:
            season_val = str(df.iloc[idx, 5]).strip()
            fabric_val = str(df.iloc[idx, 6]).strip()

            if (
                re.fullmatch(r"[A-Z]", season_val)
                and re.fullmatch(r"[A-Z0-9]{2,5}", fabric_val)
            ):
                repaired = season_val + fabric_val
                df.iloc[idx, 5] = repaired
                df.iloc[idx, 6] = ""

        except Exception as e:
            pass

        # --------------------------------------------------
        # FIX GCW + TEAM CODE SPLIT
        # --------------------------------------------------
        for idx in range(len(df)):

            try:
                gcw_val = str(df.iloc[idx, 2]).strip()
                team_val = str(df.iloc[idx, 3]).strip()

                if (
                    re.match(r"^GCW#\d+$", gcw_val, re.IGNORECASE)
                    and re.match(r"^[A-Z0-9]+$", team_val, re.IGNORECASE)
                ):
                    repaired = f"{gcw_val} {team_val}"
                    df.iloc[idx, 2] = repaired
                    df.iloc[idx, 3] = ""

            except Exception as e:
                pass

    # --------------------------------------------------
    # REMOVE TEMPLATE ARTIFACT ROWS
    # --------------------------------------------------
    #
    # Example:
    # ['', '', '', '', '', '', '', 'IM#']
    #
    # These are Avery template placeholders.
    # --------------------------------------------------
    artifact_rows = []

    for idx in range(len(df)):

        row_values = [str(v).strip() for v in df.iloc[idx].tolist()]
        non_empty = [v for v in row_values if v]

        is_artifact = (
            len(non_empty) == 1
            and non_empty[0] == "IM#"
        )

        if is_artifact:
            artifact_rows.append(idx)

    if artifact_rows:
        df = df.drop(index=artifact_rows).reset_index(drop=True)

    # Normalize possible LibreOffice booleans
    df.replace({"True": "TRUE", "False": "FALSE"}, inplace=True)

    # --------------------------------------------------
    # BOOLEAN NORMALIZATION (1/0 -> TRUE/FALSE)
    # --------------------------------------------------
    for col in df.columns:

        values = df[col].astype(str).str.strip().str.upper()

        if len(values) == 0:
            continue

        boolean_like = values.isin(["1", "0", "TRUE", "FALSE", "", "NIL"])
        ratio = boolean_like.sum() / max(1, len(values))

        # If column behaves like boolean
        if ratio > 0.7:
            df[col] = values.replace({"1": "TRUE", "0": "FALSE"})

    # --------------------------------------------------
    # HEADER DETECTION (Continuation Safe)
    # --------------------------------------------------
    header_row_raw = df.iloc[0].astype(str).tolist()
    header_row = [h.lower().strip() for h in header_row_raw]

    def is_real_header(row):

        joined = " ".join(row)

        has_item = "item" in joined
        has_fit = "fit" in joined
        has_lead = "lead" in joined
        has_season = "season" in joined
        has_coo = "coo" in joined
        has_quantity = "quantity" in joined
        has_po = "po" in joined
        has_qty = "qty" in joined
        has_upc = "upc" in joined
        has_crd = "crd" in joined
        has_fabric = "fabric" in joined
        has_style = "style" in joined

        starts_with_product = any(
            cell.strip().startswith("HS-")
            for cell in row
        )

        starts_with_atv = any(
            cell.strip().startswith("ATV")
            for cell in row
        )

        if starts_with_product or starts_with_atv:
            return False

        if has_item and (has_fit or has_lead):
            return True

        if has_item and has_season and has_coo and has_quantity:
            return True

        if has_po and has_season and has_quantity and has_coo:
            return True

        if has_upc and has_qty and (has_crd or has_fabric or has_style):
            return True

        if has_upc and has_qty and has_po:
            return True

        return False

    if is_real_header(header_row):

        headers = [
            str(h).strip().upper() if str(h).strip()
            else f"COL_{i}"
            for i, h in enumerate(df.iloc[0])
        ]

        df = df.iloc[1:].reset_index(drop=True)

    elif prev_headers and len(prev_headers) == df.shape[1]:
        headers = prev_headers

    else:
        headers = [f"col_{i}" for i in range(df.shape[1])]

    # --------------------------------------------------
    # ALIGN HEADER LENGTH
    # --------------------------------------------------
    if len(headers) < df.shape[1]:
        headers += [f"col_{i}" for i in range(len(headers), df.shape[1])]

    elif len(headers) > df.shape[1]:
        headers = headers[:df.shape[1]]

    df.columns = headers

    # --------------------------------------------------
    # HEADER NORMALIZATION
    # --------------------------------------------------
    df.columns = [str(col).strip().upper() for col in df.columns]

    # --------------------------------------------------
    # FINAL CLEANUP
    # --------------------------------------------------
    df = df.loc[
        ~(df.apply(lambda row: all(cell == "" for cell in row), axis=1))
    ].reset_index(drop=True)

    if df.empty:
        return None, headers



    # --------------------------------------------------
    # RETURN
    # --------------------------------------------------
    return table_to_json(df), headers


# Canonical key mapping

key_map = {

    # ── SITE / TEL ──────────────────────────────────────────────────────────
    "Site #":               ["Site #"],
    "Site#":                ["Site#", "Site"],
    "TEL#":                 ["TEL#", "TEL No", "Tel No."],
    "TEL":                  ["Tel", "TEL"],
    "Tel#":                 ["Tel#", "Tel"],

    # ── PO / ORDER NUMBERS ──────────────────────────────────────────────────
    "PO NUMBER":            ["PO NUMBER", "P.O NUMBER"],
    "P.O. #":               ["P.O. #", "*P.O. #"],
    "PO#":                  ["PO#", "P O #"],
    "PO #":                 ["PO #", "P O #"],
    "Customer PO#":         ["Customer PO#", "*Customer PO#", "Customer P O#", "Customer PO#:", "Customer P O#:"],
    "Customer PO No":       ["Customer PO No"],
    "PURCHASE ORDER #":     ["PURCHASE ORDER #"],
    "Purchase Order":       ["Purchase Order"],

    # ── BILL TO ─────────────────────────────────────────────────────────────
    "Bill To Company name": ["Bill To Company name", "Bill to Company name", "Bill To Company Name", "Bill To Company name:", "Bill to Company name:"],
    "Bill to Company":      ["BILL TO COMPANY", "Bill to company", "Company"],
    "Bill to":              ["BILL TO", "Bill to"],
    "Billing address":      ["Billing address", "Billing Address", "Billing address:", "Billing Address:"],
    "Bill to Address":      ["BILL TO ADDRESS", "Bill to Address"],
    "Bill To Location":     ["Bill To Location", "Bill to Location"],
    "Bill to contact name": ["Bill to contact name", "Bill To Contact Name", "Bill to contact name:", "Bill To Contact Name:"],
    "*Bill To Contact":     ["*Bill To Contact", "BILL TO CONTACT", "Bill To Contact"],
    "*Bill To Code":        ["*Bill To Code"],
    "Bill to phone number": ["Bill to phone number", "Bill To Phone Number", "Bill to phone number:", "Bill To Phone Number:"],
    "Bill to fax number":   ["Bill to fax number", "Bill To Fax Number", "Bill to fax number:", "Bill To Fax Number:"],

    # ── SHIP TO ─────────────────────────────────────────────────────────────
    "Ship To Company name": ["Ship To Company name", "Ship to Company name", "Ship To Company Name", "Ship To Company name:", "Ship to Company name:"],
    "Ship to Company":      ["SHIP TO COMPANY", "Ship to company"],
    "Ship to":              ["SHIP TO", "Ship to"],
    "Shipping address":     ["Shipping address", "Shipping Address", "Shipping address:", "Shipping Address:"],
    "Shipping Address":     ["Shipping Address"],
    "Ship to Address":      ["SHIP TO ADDRESS", "Ship to Address"],
    "Ship To Location":     ["Ship To Location", "Ship to Location"],
    "Ship to contact name": ["Ship to contact name", "Ship To Contact Name", "Ship to contact name:", "Ship To Contact Name:"],
    "*Ship To Contact":     ["*Ship To Contact", "SHIP TO CONTACT"],
    "Ship To Code":         ["*Ship To Code"],
    "Ship to phone number": ["Ship to phone number", "Ship To Phone Number", "Ship to phone number:", "Ship To Phone Number:"],
    "Ship to fax number":   ["Ship to fax number", "Ship To Fax Number", "Ship to fax number:", "Ship To Fax Number:"],
    "Ship To Attn":         ["SHIP TO ATTN", "Ship To Attn", "Ship to Attn"],
    "Ship To Phone":        ["SHIP TO PHONE", "Ship To Phone"],

    # ── SHIPPING ────────────────────────────────────────────────────────────
    "Shipping Method":      ["Shipping Method", "SHIP METHOD", "Ship Method", "Shipping method", "*Shipping Method"],
    "*Shipping Method":     ["*Shipping Method"],
    "Shipping Instructions":["Shipping Instructions", "Shipping Instruction", "Shipping Instructions:"],
    "PACKING INSTRUCTIONS": ["PACKING INSTRUCTIONS", "Packing Instructions", "PACKINGINSTRUCTIONS"],
    "SPECIAL INSTRUCTIONS": ["SPECIAL INSTRUCTIONS", "Special Instructions", "SPECIALINSTRUCTIONS"],
    "Ship via":             ["Ship via", "*Ship via"],
    "Ship mode":            ["*Ship mode"],
    "Ship mode & A/C#":     ["Ship mode & A/C#"],
    "Ship Mode+Freight A/C# ": ["Ship Mode+Freight A/C# ", "*Ship Mode+Freight A/C# "],
    "*Shipment Priority":   ["*Shipment Priority"],
    "Shipment Consolidated":["SHIPMENT CONSOLIDATED", "Shipment Consolidated"],
    "Freight Terms":        ["FREIGHT TERMS", "Freight Terms"],
    "*Freight Terms":       ["*Freight Terms"],
    "Courier Acct #":       ["Courier Acct #", "*Courier Acct #"],
    "Courier Name":         ["Courier Name", "Courier Name:", "*Courier Name"],
    "Assigned Forwarder":   ["Assigned Forwarder"],
    "assigned":             ["*Assigned", "Assigned", "Assignee"],
    "assigned forwards":    ["*Assigned Forwards", "Assigned Forwards", "Assignee Forwards"],
    "assigned forward":     ["*Assigned Forward", "Assigned Forward", "Assignee Forward"],
    "Self Collect":         ["Self Collect"],
    "Local Delivery (HK) only": ["Local Delivery (HK) only"],
    "Collect AC#":          ["Collect AC#", "Collect Ac#", "Collect Account #", "Collect AC#:", "Collect Ac#:"],
    "A/C No":               ["A/C no"],

    # ── CONTACT / COMPANY ───────────────────────────────────────────────────
    "*Customer Name":       ["*Customer Name", "*Customer name"],
    "Customer#":            ["*Customer#"],
    "End Customer":         ["*End Customer"],
    "Company Name":         ["Company Name"],
    "Contact":              ["CONTACT", "contact name", "contact phone", "Contact"],
    "Contact person":       ["Contact person"],
    "Contact Information":  ["Contact Information", "Contact info", "Contact details"],
    "Attn":                 ["ATTN", "Attn Name", "Attn/Phone#"],
    "Phone#": ["Phone#", "Phone No.", "Phone No", "Contact Phone", "Phone #"],
    "Phone":                ["PHONE", "Phone", "phone no"],
    "Fax#":   ["FAX#", "Fax#", "Fax #"],
    "Fax":                  ["FAX", "Fax"],
    "Email":                ["Email", "EMAIL"],
    "E-mail":               ["E-mail", "E-MAIL", "email"],
    "CSR":                  ["*CSR"],
    "CSR Email":            ["CSR EMAIL", "CSR Email", "Csr Email"],
    "*CS Name & Ext":       ["*CS Name & Ext", "*C S Name & Ext."],
    "CS Ext":               ["C S Ext", "CS Ext."],
    "Service Bureau":       ["SERVICE BUREAU", "Service Bureau"],

    # ── ADDRESS ─────────────────────────────────────────────────────────────
    "Address":              ["ADDRESS", "Address"],
    "Address 1":            ["*Address 1"],
    "Address 2":            ["*Address 2"],
    "City":                 ["City", "CITY"],
    "City.st.,zip":         ["*City.st.,zip", "City, St., Zip"],
    "Zip":                  ["Zip", "ZIP"],
    "Country":              ["Country"],
    "portal code":          ["portal code", "Portal code", "Portal Code"],

    # ── DATES ───────────────────────────────────────────────────────────────
    "Date":                 ["Date", "DATE"],
    "Order Date":           ["Order Date"],
    "Order date":           ["Order date"],
    "Date Ordered":         ["Date Ordered", "*Date Ordered"],
    "Date of Purchase":     ["Date of Purchase"],
    "Confirm Date":         ["Confirm Date"],
    "FOB Confirm Date":     ["FOB Confirm Date"],
    "Request Ship Date":    ["Request Ship Date", "Request Ship Date:"],
    "Requested ship date":  ["Requested ship date", "Requested Ship Date", "Requested ship date:", "Requested Ship Date:"],
    "Req.Ship Date":        ["Req.Ship Date"],
    "*Request Date":        ["*Request Date"],
    "*Promised Date":       ["*Promised Date"],
    "Request Date":         ["REQUEST DATE", "Request Date"],
    "Request delivery date":["*Request delivery date", "Request Delivery Date"],
    "REQUESTED DELIVERY DATE": ["REQUESTED DELIVERY DATE", "Requested Delivery Date"],
    "UpDate Date":          ["UpDate Date"],
    "Updated":              ["Updated"],

    # ── ORDER IDENTIFIERS ───────────────────────────────────────────────────
    "SO#":                  ["SO#", "*SO#"],
    "SO":                   ["SO"],
    "Sales Order#":         ["*Sales Order#"],
    "OCF#":                 ["*OCF#"],
    "Ref#":                 ["*Ref#"],
    "Ref. Number":          ["Ref. Number", "Ref Number", "Ref. no"],
    "Web Order #":          ["Web Order #", "WEB ORDER #"],
    "Your order number":    ["Your order number"],
    "Customer reference#":  ["*Customer reference#"],
    "Account #":            ["Account #"],
    "Account number":       ["*Acct number", "Account number", "Acct#"],
    "Account Number":       ["ACCOUNT NUMBER", "Account Number"],

    # ── PRODUCT / ITEM ──────────────────────────────────────────────────────
    "Item#":                ["Item#", "Item #", "Item"],
    "item_number":          ["item#", "item #", "Item#"],
    "ITEM CODE":            ["ITEM CODE", "Item Code", "Item code"],  # ← add "Item code"
    "Customer Item Code":   ["*Customer Item Code"],
    "Customer Item Number": ["Customer Item Number", "CUSTOMER ITEM NUMBER"],
    "Oracle part#":          ["Oracle part#", "Oracle Part#", "Oracle Part #"],
    "Part#":                ["Part#", "Part #", "Part"],
    "Style":                ["Style", "Style(if any)"],
    "Style No":             ["Style No"],
    "Vendor Name":          ["*Vendor Name", "Vendor name"],
    "Vendor Purchase Order #": ["Vendor Purchase Order #", "VENDOR PURCHASE ORDER #"],
    "Dept#":                ["*Dept#"],
    "Product line":         ["Product line"],
    "PROGRAM":              ["PROGRAM", "Program"],
    "MOQ":                  ["MOQ"],
    "MOQ per order":        ["MOQ per order", "MOQ per Order", "MOQ Per Order"],
    "MOQ per SKU":          ["MOQ per SKU", "MOQ per Sku", "MOQ Per SKU"],
    "Lead-time":            ["Lead-time", "Lead Time"],
    "Dimension":            ["Dimension", "Dimensions", "Dimension(cm)", "Dimensions(cm)"],
    "Sample":               ["Sample"],
    "Sample Request":       ["Sample Request", "Sample Request:"],
    "Garment Type":         ["Garment Type"],
    "Made in":              ["Made in"],
    "Fabric IM#":           ["Fabric IM#", "*Fabric IM#"],
    "Care code":            ["*care code", "Care code"],
    "Content code":         ["*Content code", "Content code"],
    "TOT. QUANTITY":        ["TOT. QUANTITY"],
    "Total Order Quantity": ["*Total Order Quantity", "Total order QTY"],
    "Total":                ["*Total"],
    "quantity_pcs":         ["quantity (pcs)", "Quantity (pcs)", "quantity pcs", "quantity"],
    "Avery Dennison Rotary Part Number":  ["Avery Dennison Rotary Part Number"],
    "Avery Dennison Thermal Part Number": ["Avery Dennison Thermal Part Number"],

    # ── SUPPLIER / FACTORY ──────────────────────────────────────────────────
    "Supplier":             ["Supplier"],
    "Factory":              ["Factory"],
    "Factory No":           ["Factory No", "Factory No :"],
    "Factory P.O. #":     ["Factory P.O. #", "Factory P.O.#", "Factory PO#"],
    "Contractor":           ["Contractor"],
    "Contractor Billing Address": ["Contractor Billing Address"],

    # ── INTERNAL / OM ───────────────────────────────────────────────────────
    "OM Name":              ["*OM Name"],
    "Reviewed by":          ["*Reviewed by", "Reviewed By"],
    "Ordered By":           ["ORDERED BY", "Ordered By", "Ordered by"],
    "*Organization":        ["*Organization"],
    "*System":              ["*System"],
    "*TTL# of Lines":       ["*TTL# of Lines"],
    "Vips bill code":       ["*Vips bill code"],
    "*Team":                ["*Team"],
    "Team":                 ["Team"],
    "Special Instruction":  ["Special Instruction", "Special Instructions", "SPECIAL INSTRUCTIONS"],
    "ORDER FORM":           ["ORDER FORM", "Order Form", "Order for"],

    # ── NIKE SPECIFIC ───────────────────────────────────────────────────────
    "Nike IM#":             ["Nike IM#", "Nike IM #"],
    "Nike Season/ Buy Month": ["Nike Season/ Buy Month", "Nike Season / Buy Month", "Nike Season Buy Month"],
    "Nike PO# (Optional)":  ["Nike PO# (Optional)", "Nike PO# Optional", "Nike PO#"],
    "Colourway":            ["Colourway"],
    "Sizematrix #":         ["Sizematrix #"],

    # ── AVERY SPECIFIC ──────────────────────────────────────────────────────
    "RN/CA":                ["RN/CA", "RN / CA", "RN/CA:", "RN / CA:", "RN/CA :", "RN /CA"],
    "For Avery Internal Use only": ["(For Avery Internal Use only)", "For Avery Internal Use only"],
    "SBU":                  ["SBU"],   
    "ITEM CODE":            ["ITEM CODE", "Item Code", "Item code"],  # ← add "Item code"
    "For item#GCL125479 only": ["For item#GCL125479 only"],
    "Canada SBU email":     ["Canada SBU email"],

    # ── DELIVERY / LOGISTICS ────────────────────────────────────────────────
    "Deliver To":           ["Deliver To", "Deliver to"],
    "Goods For":            ["Goods For", "Goods for"],
    "Department":           ["Department"],
    "Season":               ["Season"],
    "Inco Term":            ["Inco Term", "Inco term"],
    "Internal Control Ref. No.": ["Internal Control Ref. No.", "Internal Control Ref. No"],

    # ── AD REPORT — HEADER LEVEL ────────────────────────────────────────────
    "Run Date":             ["Run Date"],
    "Page":                 ["Page"],
    "Report":               ["Report", "Report:"],

    # ── AD REPORT — ORDER CORE ──────────────────────────────────────────────
    "Engineering Number":   ["Engineering Number"],
    "Order Number":         ["Order Number"],
    "Line Number":          ["Line Number"],
    "Item Number":          ["Item Number"],
    "Product Group":        ["Product Group", "PRODUCT GROUP"],
    "Format Number":        ["Format Number"],
    "Revision":             ["Revision", "REVISION"],
    "Customer Service Rep": ["Customer Service Rep", "CUSTOMER SERVICE REP"],
    "Date Ordered":         ["Date Ordered", "*Date Ordered"],

    # ── AD REPORT — ORDER META ──────────────────────────────────────────────
    "Ordered Quantity":     ["Ordered Quantity", "ORDERED QUANTITY"],
    "Ordered Item":         ["Ordered Item", "ORDERED ITEM"],
    "Order Type":           ["Order Type", "ORDER TYPE", "*Order Type"],
    "Web Confirmation No":  ["Web Confirmation No", "WEB CONFIRMATION NO"],
    "GOES Order Line":      ["GOES Order Line", "GOES ORDER LINE"],
    "Texas Xref No":        ["Texas Xref No", "TEXAS XREF NO"],
    "Production Method":    ["Production Method", "PRODUCTION METHOD"],
    "Planner Code":         ["Planner Code", "PLANNER CODE"],
    "Entry Type":           ["Entry Type", "ENTRY TYPE"],
    "Entry Status":         ["Entry Status", "ENTRY STATUS"],
    "Artwork Hold":         ["Artwork Hold", "ARTWORK HOLD"],
    "DoubleKey Required":   ["DoubleKey Required", "DOUBLEKEY REQUIRED"],
    "MFG Notes":            ["MFG Notes", "MFG NOTES"],
    "Special Logic":        ["Special Logic", "SPECIAL LOGIC"],

    # ── AD REPORT — DESIGN / LAYOUT ─────────────────────────────────────────
    "DESIGN DETAILS":       ["DESIGN DETAILS"],
    "LAYOUT DETAILS":       ["LAYOUT DETAILS", "LAYOUT DETAILS :"],
    "Label Reference":      ["Label Reference"],

    # ── AD REPORT — FIELD BASED VALUES ──────────────────────────────────────
    "Season Code":               ["Season Code", "SEASON CODE", "* SEASON", "*SEASON"],
    "Garment Style":        ["GARMENT_STYLE", "Garment style","* GARMENTS STYLE", "*GARMENTS STYLE"],
    "Performance Size Matrix": [
        "PERFORMANCE_SIZE_MATRIX_NO",
        "PERFORMANCE_SIZE_MATRIX_N",
        "Performance size Matrix#",
         "* SIZE MATRIX", 
         "*SIZE MATRIX"
    ],
    "Fit Modifier(optional)": ["Fit Modifier", "Fit Modifier(optional)", "FIT MODIFIER OPTIONAL"],
    "Inseam Style": [
        "INSEAM_STYLE_OPTIONAL",
        "INSEAM STYLE OPTIONAL",   
        "INSEAM STYLE",            
        "INSEAM_STYLE", 
        "* INSEAM",
        "*INSEAM"          
    ],
    "Country of Origin": ["COUNTRY OF ORIGIN", "COO", "* COO", "*COO"],    "COO French":           ["COO_FRENCH", "COO 1"],

    # ── AD REPORT — SIZE / QTY BLOCK ────────────────────────────────────────
    "Size":                 ["SIZE"],
    "Entered Qty":          ["Entered Qty"],
    "Ordered Qty":          ["Ordered Qty"],

    # ── MISC ────────────────────────────────────────────────────────────────
    "Category Logo":        ["Category Logo"],
    "Fit System Logo":      ["Fit System Logo"],
    "Silhouette (optional)":["Silhouette (optional)"],
    "Customer Store":       ["Customer Store", "Customer Store#"],
}

priority = [

    # ── AD REPORT — HEADER ───────────────────────────────────────────────────
    "Run Date",
    "Report",
    "Page",

    # ── AD REPORT — ORDER CORE ───────────────────────────────────────────────
    "Engineering Number",
    "Order Number",
    "Line Number",
    "Item Number",
    "Product Group",
    "Format Number",
    "Revision",
    "Customer PO No",
    "Ordered By",
    "Date Ordered",
    "Customer Service Rep",
    # ── NIKE ASTERISK FIELDS ─────────────────────────────────────────────────
    "* COO",
    "* SEASON",
    "* SIZE MATRIX",
    "* INSEAM",
    # ── AD REPORT — ORDER META ───────────────────────────────────────────────
    "Ordered Quantity",
    "Order Type",
    "Ordered Item",
    "Web Confirmation No",
    "GOES Order Line",
    "Texas Xref No",
    "Production Method",
    "Planner Code",
    "Entry Type",
    "Entry Status",
    "Artwork Hold",
    "DoubleKey Required",
    "Special Logic",
    "MFG Notes",

    # ── AD REPORT — FIELD VALUES ─────────────────────────────────────────────
    "Season Code",
    "Garment Style",
    "Performance Size Matrix",
    "Fit Modifier(optional)",
    "Inseam Style",
    "Country of Origin",
    "COO French",

    # ── ORDER / PO ───────────────────────────────────────────────────────────
    "PO NUMBER",
    "PO#",
    "PO #",
    "Customer PO#",
    "SO#",
    "SO",
    "Sales Order#",
    "OCF#",
    "Ref#",
    "Dept#",
    "Order Date",
    "Order date",

    # ── SHIPPING ─────────────────────────────────────────────────────────────
    "Shipping Method",
    "*Shipping Method",
    "Ship via",
    "Ship mode",
    "Ship mode & A/C#",
    "Ship Mode+Freight A/C# ",
    "*Shipment Priority",
    "Freight Terms",
    "*Freight Terms",
    "Courier Acct #",
    "Courier Name",
    "Assigned Forwarder",
    "Collect AC#",
    "A/C No",
    "Shipping Instructions",

    # ── SHIP TO ──────────────────────────────────────────────────────────────
    "Ship to",
    "Ship to Company",
    "Ship To Company name",
    "Ship To Code",
    "Ship To Location",
    "Ship to Address",
    "Shipping address",
    "Shipping Address",
    "*Ship To Contact",
    "Ship To Attn",
    "Ship To Phone",
    "Ship to contact name",
    "Ship to phone number",
    "Ship to fax number",

    # ── BILL TO ──────────────────────────────────────────────────────────────
    "Bill to",
    "Bill to Company",
    "Bill To Company name",
    "*Bill To Code",
    "Bill To Location",
    "Bill to Address",
    "Billing address",
    "*Bill To Contact",
    "Bill to contact name",
    "Bill to phone number",
    "Bill to fax number",

    # ── CUSTOMER / CONTACT ───────────────────────────────────────────────────
    "*Customer Name",
    "Customer#",
    "End Customer",
    "Company Name",
    "Contact",
    "Contact person",
    "Contact Information",
    "Attn",
    "Tel#",
    "TEL",
    "TEL#",
    "Phone",
    "Phone#",
    "Fax",
    "Fax#",
    "E-mail",
    "Email",
    "CSR",
    "CSR Email",
    "*CS Name & Ext",
    "CS Ext",
    "Service Bureau",

    # ── ADDRESS ──────────────────────────────────────────────────────────────
    "Address",
    "Address 1",
    "Address 2",
    "City",
    "City.st.,zip",
    "Zip",
    "Country",
    "portal code",
    "Site#",
    "Site #",

    # ── INTERNAL ─────────────────────────────────────────────────────────────
    "*Organization",
    "*System",
    "*Team",
    "Team",
    "OM Name",
    "Reviewed by",
    "Product line",
    "PROGRAM",
    "SBU",
    "RN/CA",
    "For Avery Internal Use only",
    "Vips bill code",

    # ── VENDOR / SUPPLIER ────────────────────────────────────────────────────
    "Vendor Name",
    "Vendor Purchase Order #",
    "Supplier",
    "Factory",
    "Factory No",
    "Contractor",
    "Contractor Billing Address",

    # ── PRODUCT / ITEM ───────────────────────────────────────────────────────
    "Item#",
    "item_number",
    "ITEM CODE",
    "Customer Item Code",
    "Customer Item Number",
    "Part#",
    "Style",
    "Style No",
    "Garment Type",
    "Made in",
    "Fabric IM#",
    "Care code",
    "Content code",
    "TOT. QUANTITY",
    "Total Order Quantity",
    "Total",
    "quantity_pcs",
    "MOQ",
    "MOQ per order",
    "MOQ per SKU",
    "Lead-time",
    "Dimension",
    "Sample",
    "Sample Request",

    # ── DATES ────────────────────────────────────────────────────────────────
    "Date",
    "Date of Purchase",
    "Confirm Date",
    "FOB Confirm Date",
    "Request Ship Date",
    "Requested ship date",
    "Req.Ship Date",
    "*Request Date",
    "*Promised Date",
    "Request Date",
    "Request delivery date",
    "REQUESTED DELIVERY DATE",
    "UpDate Date",
    "Updated",

    # ── DELIVERY ─────────────────────────────────────────────────────────────
    "Deliver To",
    "Goods For",
    "Department",
    "Season",
    "Inco Term",
    "Internal Control Ref. No.",
    "Ref. Number",

    # ── NIKE ─────────────────────────────────────────────────────────────────
    "Nike IM#",
    "Nike Season/ Buy Month",
    "Nike PO# (Optional)",
    "Colourway",
    "Sizematrix #",

    # ── AVERY ────────────────────────────────────────────────────────────────
    "Avery Dennison Rotary Part Number",
    "Avery Dennison Thermal Part Number",
    "For item#GCL125479 only",
    "Canada SBU email",
    "ITEM CODE",
    "Category Logo",
    "Fit System Logo",
    "Silhouette (optional)",
    "Label Reference",

    # ── MISC ─────────────────────────────────────────────────────────────────
    "Special Instruction",
    "Shipping Instructions",
    "Account #",
    "Account number",
    "Account Number",
    "Web Order #",
    "Your order number",
    "Customer reference#",
    "Customer Store",
    "ORDER FORM",
    "Ship To Attn",

    # ── AD REPORT — SIZE BLOCK ───────────────────────────────────────────────
    "Size",
    "Entered Qty",
    "Ordered Qty",
]

headings = [
                "Sales Order Line",
                "Line Shipment Priority",
                "Other Reminder for OM",
                "Others"
            ]

pair_pattern = re.compile(r"([^:]+):\s*(.*)")
key_map_lower = {k.lower(): k for k in key_map}
# Also map aliases → canonical key so "Fax #", "Phone #" etc. match in CASE 2
for _canonical, _aliases in key_map.items():
    for _alias in (_aliases or []):
        _alias_lower = _alias.lower()
        if _alias_lower not in key_map_lower:
            key_map_lower[_alias_lower] = _canonical

def _compact_alnum(text: str) -> str:
    return "".join(ch for ch in str(text).upper() if ch.isalnum())

def _compact_alnum_with_index(text: str):
    compact_chars = []
    index_map = []
    for idx, ch in enumerate(str(text)):
        if ch.isalnum():
            compact_chars.append(ch.upper())
            index_map.append(idx)
    return "".join(compact_chars), index_map

def _collapse_exact_repetition(value: str) -> str:
    words = [w for w in str(value).split() if w]
    n = len(words)
    if n < 4:
        return str(value).strip()

    for chunk_len in range(1, (n // 2) + 1):
        if n % chunk_len != 0:
            continue
        repeats = n // chunk_len
        if repeats < 2:
            continue
        chunk = words[:chunk_len]
        if words == chunk * repeats:
            return " ".join(chunk)

    return str(value).strip()

def _build_kv_repair_alias_entries():
    excluded = {
        "DATE", "TOTAL", "ITEM", "STYLE", "TEAM", "CITY", "PAGE", "SIZE",
        "EMAIL", "PHONE", "FAX", "ADDRESS", "COUNTRY", "COMPANY", "CONTACT","MADEIN"
    }
    alias_to_key = {}

    for canonical, aliases in key_map.items():
        labels = [canonical] + list(aliases or [])
        for label in labels:
            compact = _compact_alnum(label)
            if len(compact) < 5:
                continue
            if compact in excluded:
                continue
            alias_to_key.setdefault(compact, canonical)

    return sorted(alias_to_key.items(), key=lambda item: len(item[0]), reverse=True)

KV_REPAIR_ALIAS_ENTRIES = _build_kv_repair_alias_entries()
_SHIPMENT_TAIL_RE = re.compile(r"SHIPMENT\s*CONSOLI(?:DATED)?\s*$", re.IGNORECASE)
_YES_NO_VALUE_RE = re.compile(r"^[A-Z]?\s*[:\-]?\s*(YES|NO)\s*$", re.IGNORECASE)

_DANGLING_LABEL_SUFFIXES = ("TERM", "PRINTED")
_COLON_REQUIRED_SHORT_KEYS = {"so"}

def _find_key_occurrences(line_lower: str, key_lower: str):
    """
    Return real key-label occurrences in a lower-cased line.

    Very short aliases are noisy in PDF text (for example SO inside ACCESSORY),
    so they must match token boundaries.  SO is especially risky and is only a
    key when written as SO: / SO :.
    """
    text = str(line_lower or "")
    key = str(key_lower or "").lower()
    if not key:
        return []

    if key in _COLON_REQUIRED_SHORT_KEYS:
        pattern = rf'(?<![a-z0-9]){re.escape(key)}(?![a-z0-9])\s*:'
        return [(m.start(), m.start() + len(key), key) for m in re.finditer(pattern, text)]

    if len(key) <= 3:
        pattern = rf'(?<![a-z0-9]){re.escape(key)}(?![a-z0-9])\s*:?'
        return [(m.start(), m.start() + len(key), key) for m in re.finditer(pattern, text)]

    return [(m.start(), m.end(), key) for m in re.finditer(re.escape(key), text)]

def _is_known_key_line(text: str) -> bool:
    lower = str(text or "").strip().lower()
    if not lower:
        return False

    for k in key_map_lower:
        if len(k) < 4:
            continue
        if lower.startswith(k):
            return True

    return False

def _looks_like_plain_continuation(text: str) -> bool:
    raw = str(text or "").strip()
    if not raw or ":" in raw:
        return False
    if _is_known_key_line(raw):
        return False
    if is_noise_line(raw):
        return False
    return bool(re.match(r"^[A-Za-z0-9_#\-/.,&'%() ]+$", raw))

def _append_plain_continuation_value(value: str, line_items: list, start_idx: int):
    text = str(value or "").strip()
    idx = start_idx

    while idx < len(line_items):
        next_ln = str(line_items[idx] or "").strip()
        if not _looks_like_plain_continuation(next_ln):
            break
        text = f"{text} {next_ln}".strip()
        idx += 1

    return text, idx

def _strip_dangling_label_suffix(value: str) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""

    compact, idx_map = _compact_alnum_with_index(raw)
    if not compact:
        return raw

    for suffix in _DANGLING_LABEL_SUFFIXES:
        if not compact.endswith(suffix):
            continue
        start_compact = len(compact) - len(suffix)
        if start_compact < 0 or start_compact >= len(idx_map):
            continue
        cut_idx = idx_map[start_compact]
        trimmed = raw[:cut_idx].rstrip(" :;|,/\\-")
        if trimmed:
            return trimmed

    return raw

def _repair_truncated_key_prefix(key: str, value: str):
    current_key = str(key or "").strip()
    raw = str(value or "").strip()
    if not current_key or not raw:
        return current_key, raw

    current_compact = _compact_alnum(current_key)
    value_compact, idx_map = _compact_alnum_with_index(raw)
    if not current_compact or not value_compact:
        return current_key, raw

    for alias_compact, canonical in KV_REPAIR_ALIAS_ENTRIES:
        if canonical == current_key:
            continue
        if len(alias_compact) <= len(current_compact):
            continue
        if not alias_compact.startswith(current_compact):
            continue

        suffix = alias_compact[len(current_compact):]
        if not suffix or not value_compact.startswith(suffix):
            continue
        if len(suffix) > len(idx_map):
            continue

        cut_idx = idx_map[len(suffix) - 1] + 1
        repaired_value = raw[cut_idx:].lstrip(" :;|,/\\-")
        return canonical, repaired_value

    return current_key, raw

def _promote_value_only_key(key: str, value: str):
    current_key = str(key or "").strip()
    raw = str(value or "").strip()
    if not current_key or not raw:
        return None

    current_compact = _compact_alnum(current_key)
    value_compact, idx_map = _compact_alnum_with_index(raw)
    if not value_compact:
        return None

    for alias_compact, canonical in KV_REPAIR_ALIAS_ENTRIES:
        if alias_compact == current_compact:
            continue
        if not value_compact.startswith(alias_compact):
            continue
        if len(alias_compact) > len(idx_map):
            continue

        cut_idx = idx_map[len(alias_compact) - 1] + 1
        promoted_value = raw[cut_idx:].lstrip(" :;|,/\\-")
        return canonical, promoted_value

    return None

def _split_value_on_embedded_key(current_key: str, value: str):
    raw = str(value or "").strip()
    if not raw:
        return None

    compact, idx_map = _compact_alnum_with_index(raw)
    if len(compact) < 8:
        return None

    current_compact = _compact_alnum(current_key)

    for alias_compact, canonical in KV_REPAIR_ALIAS_ENTRIES:
        if alias_compact == current_compact:
            continue

        pos = compact.find(alias_compact)
        if pos <= 0:
            continue
        end = pos + len(alias_compact)
        if end > len(idx_map):
            continue

        split_start = idx_map[pos]
        split_end = idx_map[end - 1] + 1

        left = raw[:split_start].strip(" :;|,/\\-")
        right = raw[split_end:].lstrip(" :;|,/\\-")

        if not left:
            continue

        # Allow empty right side so key labels are not kept as values.
        return left, canonical, right

    return None

def _split_merged_kv_row(key: str, value: str):
    parts = []
    current_key = str(key).strip()
    current_value = _strip_dangling_label_suffix(str(value).strip())
    guard = 0

    current_key, current_value = _repair_truncated_key_prefix(current_key, current_value)

    while current_value and guard < 8:
        guard += 1
        split = _split_value_on_embedded_key(current_key, current_value)
        if not split:
            promoted = _promote_value_only_key(current_key, current_value)
            if promoted:
                current_key, current_value = promoted
                split = _split_value_on_embedded_key(current_key, current_value)
        if not split:
            parts.append((current_key, current_value))
            break

        left_value, next_key, next_value = split
        parts.append((current_key, left_value))
        current_key = next_key
        current_value = next_value

    if not parts and current_value:
        parts.append((current_key, current_value))

    return parts
def _fix_shipment_consolidated_bleed(rows):
    repaired = list(rows)
    for i in range(len(repaired) - 1):
        key, value = repaired[i]
        next_key, next_value = repaired[i + 1]

        if not _SHIPMENT_TAIL_RE.search(str(value)):
            continue

        if _compact_alnum(next_key) != "DATE":
            continue

        yes_no = _YES_NO_VALUE_RE.match(str(next_value).strip())
        if not yes_no:
            continue

        cleaned = _SHIPMENT_TAIL_RE.sub("", str(value)).rstrip(" :;|,/\\-")
        repaired[i] = (key, cleaned)
        repaired[i + 1] = ("Shipment Consolidated", yes_no.group(1).upper())

    return repaired

def _remove_keylike_values(rows):
    cleaned = []
    alias_set = set(alias for alias, _ in KV_REPAIR_ALIAS_ENTRIES)

    for key, value in rows:
        key = str(key).strip()
        value = " ".join(str(value).split()).strip()
        if not key or not value:
            continue

        compact = _compact_alnum(value)
        if not compact:
            continue

        # Hard rule: a key label cannot survive as another key's value.
        if compact in alias_set:
            continue

        # Drop noisy prefixes like "#PACKINGINSTRUCTIONS" that normalize to key labels.
        stripped = re.sub(r"^[#:\-_/\\]+", "", value).strip()
        stripped_compact = _compact_alnum(stripped)
        if stripped_compact in alias_set:
            continue

        cleaned.append((key, value))

    return cleaned

def _postprocess_flat_kv_pairs(flat_kv_pairs):
    if not isinstance(flat_kv_pairs, dict):
        return flat_kv_pairs

    repaired_pages = {}

    for page, rows in flat_kv_pairs.items():
        if not isinstance(rows, list):
            repaired_pages[page] = rows
            continue

        expanded = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            key = str(row.get("key", "")).strip()
            value = str(row.get("value", "")).strip()
            if not key or not value:
                continue

            value = _strip_hidden_country_tail(key, value)
            if not value:
                continue

            value = _collapse_exact_repetition(value)
            split_rows = _split_merged_kv_row(key, value)
            for rk, rv in split_rows:
                rv_clean = _strip_hidden_country_tail(rk, rv)
                if rv_clean:
                    expanded.append((str(rk).strip(), rv_clean))

        expanded = _fix_shipment_consolidated_bleed(expanded)
        expanded = _remove_keylike_values(expanded)

        deduped = []
        for rk, rv in expanded:
            if deduped and deduped[-1][0] == rk and deduped[-1][1] == rv:
                continue
            deduped.append((rk, rv))

        repaired_pages[page] = [{"key": rk, "value": rv} for rk, rv in deduped]

    return repaired_pages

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

def _repair_csr_email_value(raw: str) -> str:
    text = str(raw or "").strip().replace(" ", "")
    if not text:
        return ""

    text = re.split(r"REQUEST\s*DATE", text, flags=re.IGNORECASE)[0].strip(" .:;")
    text = text.replace("..", ".")

    m = re.search(r"([A-Za-z0-9._%+-]+@ap)(?:\.|$)", text, re.IGNORECASE)
    if m:
        local = m.group(1)
        return f"{local}.averydennison.com"

    email_match = re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", text)
    if email_match:
        return email_match.group(0)

    return text

_INLINE_INSTRUCTION_LABEL_RE = re.compile(
    r"\s+(?:"
    r"SHIPPING\s+INSTRUCTIONS"
    r"|PACKING\s+INSTRUCTIONS"
    r"|SAMPLING\s+INSTRUCTIONS"
    r"|SPECIAL\s+INSTRUCTIONS"
    r")\s*:?.*$",
    re.IGNORECASE,
)

def _strip_inline_instruction_labels(value: str) -> str:
    text = " ".join(str(value or "").split()).strip()
    if not text:
        return ""
    return _INLINE_INSTRUCTION_LABEL_RE.sub("", text).rstrip(" :;|,/\\-")

def _repair_freight_terms_value(raw: str, next_line: str = "") -> str:
    text = _strip_inline_instruction_labels(raw)
    next_text = " ".join(str(next_line or "").split()).strip()

    if text and "(" in text and ")" not in text:
        m = re.match(r"(?i)^(Below\))(?=\s|$|[:;,.])", next_text)
        if m:
            text = f"{text} {m.group(1)}".strip()

    return text.rstrip(" :;|,/\\-")

def _is_better_value(new_value: str, old_value: str) -> bool:
    new_value = str(new_value or "").strip()
    old_value = str(old_value or "").strip()
    if not old_value:
        return bool(new_value)
    if not new_value:
        return False

    if len(new_value) > len(old_value):
        return True
    if (" " in new_value) and (" " not in old_value):
        return True
    if ("@" in new_value and "REQUEST" not in new_value.upper()) and (
        "@" in old_value and "REQUEST" in old_value.upper()
    ):
        return True
    return False

def _upsert_kv_row(rows, key, value, after_key=None):
    value = " ".join(str(value or "").split()).strip()
    if not key or not value:
        return rows

    nk = _norm_key_token(key)
    existing_idx = None
    for i, row in enumerate(rows):
        if _norm_key_token(row.get("key", "")) == nk:
            existing_idx = i
            break

    if existing_idx is not None:
        current = rows[existing_idx].get("value", "")
        if _is_better_value(value, current):
            rows[existing_idx]["value"] = value
        return rows

    insert_idx = None
    if after_key:
        na = _norm_key_token(after_key)
        for i, row in enumerate(rows):
            if _norm_key_token(row.get("key", "")) == na:
                insert_idx = i + 1
                break

    entry = {"key": key, "value": value}
    if insert_idx is None:
        rows.append(entry)
    else:
        rows.insert(insert_idx, entry)
    return rows

def _split_three_repeated_segments(line):
    tokens = str(line or "").split()
    if len(tokens) >= 3 and len(tokens) % 3 == 0:
        third = len(tokens) // 3
        a = tokens[:third]
        b = tokens[third:third * 2]
        c = tokens[third * 2:]
        if a == b == c:
            part = " ".join(a).strip()
            return [part, part, part]

    return None

def _looks_like_three_column_header(line):
    normalized = re.sub(r"\s+", " ", str(line or "").upper()).strip(" :")
    return normalized in {
        "BILL TO SOLD TO SHIP TO",
        "BILL TO / SOLD TO / SHIP TO",
    }

def _split_triplicate_prefix_segments(line):
    tokens = str(line or "").split()
    if len(tokens) < 3:
        return None

    max_prefix = len(tokens) // 2
    for prefix_len in range(max_prefix, 0, -1):
        left = tokens[:prefix_len]
        middle_end = prefix_len * 2
        if tokens[prefix_len:middle_end] != left:
            continue

        right = tokens[middle_end:]
        if not right:
            continue

        left_text = " ".join(left).strip()
        right_text = " ".join(right).strip()
        if left_text and right_text:
            return [left_text, left_text, right_text]

    return None

def _extract_three_column_address_blocks(lines):
    if not isinstance(lines, list):
        return {}

    header_idx = None
    for idx, line in enumerate(lines):
        normalized = re.sub(r"\s+", " ", str(line or "").upper()).strip()
        if re.search(r"\bBILL\s+TO\b", normalized) and re.search(r"\bSOLD\s+TO\b", normalized) and re.search(r"\bSHIP\s+TO\b", normalized):
            header_idx = idx
            break

    if header_idx is None:
        return {}

    blocks = {"bill_to": [], "sold_to": [], "ship_to": []}
    for line in lines[header_idx + 1:]:
        text = str(line or "").strip()
        if not text:
            continue
        if re.search(r"\bORDERED\s+BY\s*:", text, re.IGNORECASE):
            break

        parts = _split_three_repeated_segments(text)
        if not parts:
            parts = _split_triplicate_prefix_segments(text)
        if not parts:
            continue

        for key, part in zip(("bill_to", "sold_to", "ship_to"), parts):
            if part and part not in blocks[key]:
                blocks[key].append(part)

    out = {}
    for key, parts in blocks.items():
        value = ", ".join(str(part).strip(" ,") for part in parts if str(part).strip(" ,"))
        if value:
            out[key] = value

    return out

def _extract_factory_no_header_value(lines):
    if not isinstance(lines, list):
        return ""

    def _extract_codes(text: str):
        found = re.findall(r'(?:OL\s*)?(\d{6,})', str(text or ""), flags=re.IGNORECASE)
        cleaned = []
        for code in found:
            norm = code.strip()
            if norm and norm not in cleaned:
                cleaned.append(norm)
        return cleaned

    def _is_kv_boundary(text: str) -> bool:
        stripped = text.strip()
        if " : " in stripped or stripped.endswith(":"):
            return True
        return False

    def _is_noise_line(text: str) -> bool:
        stripped = text.strip()
        if re.search(r'\b(LTD|INC|CO|CORP|PTE|LLC|GmbH)\.?\b', stripped, re.IGNORECASE):
            return True
        if re.match(r'^\.{2,}etc', stripped, re.IGNORECASE):
            return True
        return False

    for idx, line in enumerate(lines):
        text = str(line or "").strip()
        lower = text.lower()

        if "factory no" not in lower:
            continue
        if "style no" in lower:
            continue

        codes = _extract_codes(text)
        if not codes:
            continue

        for j in range(idx + 1, min(len(lines), idx + 10)):
            cont = str(lines[j] or "").strip()
            if not cont:
                break
            if _is_kv_boundary(cont):
                break
            if _is_noise_line(cont):
                continue
            cont_codes = _extract_codes(cont)
            if not cont_codes:
                if len(cont) < 20:
                    continue
                break
            for code in cont_codes:
                if code not in codes:
                    codes.append(code)

        if codes:
            return ",".join(codes)

    return ""
   
def _augment_kv_from_full_text(flat_kv_pairs, full_text):
    if not isinstance(flat_kv_pairs, dict) or not isinstance(full_text, dict):
        return flat_kv_pairs

    out = {}
    for page, rows in flat_kv_pairs.items():
        page_rows = [dict(r) for r in rows] if isinstance(rows, list) else []
        lines = _sorted_page_text_lines(full_text, page)
        is_nike_woven_page = _is_nike_woven_order_text("\n".join(lines))

        found = {
            "request_date": "",
            "packing": "",
            "sampling": "",
            "special": "",
            "version": "",
            "csr_email": "",
            "sold_to": "",
            "ship_to": "",
            "ship_via": "",
            "freight_terms": "",
        }

        address_blocks = _extract_three_column_address_blocks(lines)

        for idx, line in enumerate(lines):
            next_line = lines[idx + 1] if idx + 1 < len(lines) else ""

            m = re.search(r"REQUEST\s*DATE\s*:\s*([0-9]{1,2}/[0-9]{1,2}/[0-9]{2,4})", line, re.IGNORECASE)
            if m:
                found["request_date"] = m.group(1).strip()

            m = re.search(r'\bCustomer\s+P\s*O#?\s*:\s*(.+)$', line, re.IGNORECASE)
            if m:
                po_value = _strip_hidden_country_tail("Customer PO#", m.group(1))
                po_value = re.split(
                    r'\s+(?:Request\s+Ship\s+Date|Ship\s+mode|Special\s+Instruction)\b',
                    po_value,
                    maxsplit=1,
                    flags=re.IGNORECASE,
                )[0].strip(" :;|,/\\-")
                if po_value:
                    page_rows = _upsert_kv_row(page_rows, "Customer PO#", po_value)

            # ── SPECIAL: Customer PO# at end of line, value on next line ──
            m = re.search(r'Customer\s+PO#?\s*$', line, re.IGNORECASE)
            if m:
                next_line = lines[idx + 1] if idx + 1 < len(lines) else ""
                if next_line:
                    # Extract PO number — pattern like 25ATW22760-TW2514890
                    po_match = re.search(
                        r'([A-Z0-9]{5,}-[A-Z0-9]{5,}(?:\([^)]+\))?)',
                        next_line,
                        re.IGNORECASE
                    )
                    if po_match:
                        found_po = po_match.group(1).strip()
                        if found_po:
                            page_rows = _upsert_kv_row(page_rows, "Customer PO#", found_po)
            # ── END SPECIAL ──

            # ── SPECIAL: Country of Origin label on one line, value on next ──
            if re.search(r'Country\s+of\s+Origin', line, re.IGNORECASE):
                # Skip LAYOUT DETAILS definition rows: "COUNTRY OF ORIGIN 83 COO ORDER"
                _is_layout_details_row = bool(re.search(
                    r'\b\d{1,3}\s+\S+\s+(?:ORDER|LINE|FIBRE|COMMENT)\s*$',
                    line, re.IGNORECASE
                ))
                if not _is_layout_details_row:
                    after_key = re.sub(
                        r'.*?Country\s+of\s+Origin\s*(\([^)]*\))?\s*[:\-]*\s*',
                        '', line, flags=re.IGNORECASE
                    ).strip()
                    after_key = re.sub(r'[^\x00-\x7F]+', '', after_key).strip(' :-')
                    if after_key and len(after_key) > 2:
                        page_rows = _upsert_kv_row(page_rows, "Country of Origin", after_key)
                    elif next_line:
                        coo_val = " ".join(next_line.split()).strip()
                        coo_val = re.sub(r'[^\x00-\x7F]+', '', coo_val).strip()
                        if coo_val and len(coo_val) > 2:
                            page_rows = _upsert_kv_row(page_rows, "Country of Origin", coo_val)
            # ── END SPECIAL ──

            # ── SPECIAL: Item code label ──
            m = re.search(r'Item\s+code\s*:\s*(.+)$', line, re.IGNORECASE)
            if m:
                item_code_val = m.group(1).strip()
                if item_code_val:
                    page_rows = _upsert_kv_row(page_rows, "ITEM CODE", item_code_val)
            # ── END SPECIAL ──

            m = re.search(r"PACKING\s+INSTRUCTIONS\s*:\s*(.+)$", line, re.IGNORECASE)
            if m:
                found["packing"] = m.group(1).strip()

            m = re.search(r"SAMPLING\s+INSTRUCTIONS\s*:\s*(.+)$", line, re.IGNORECASE)
            if m:
                found["sampling"] = m.group(1).strip()

            m = re.search(r"SPECIAL\s+INSTRUCTIONS\s*:\s*(.+)$", line, re.IGNORECASE)
            if m:
                found["special"] = m.group(1).strip()

            m = re.search(r"^\s*Version\b\s*[:\-]?\s*(.+)$", line, re.IGNORECASE)
            if m:
                found["version"] = m.group(1).strip()

            m = re.search(r"CSR\s*EMAIL\s*:\s*(.+)$", line, re.IGNORECASE)
            if m:
                found["csr_email"] = _repair_csr_email_value(m.group(1))

            m = re.search(r"SHIP\s+VIA\s*:\s*(.+)$", line, re.IGNORECASE)
            if m and m.group(1).strip():
                found["ship_via"] = _strip_inline_instruction_labels(m.group(1))

            m = re.search(r"FREIGHT\s+TERMS\s*:\s*(.+)$", line, re.IGNORECASE)
            if m and m.group(1).strip():
                found["freight_terms"] = _repair_freight_terms_value(m.group(1), next_line)

            m = re.search(r"\bSOLD\s+TO\s*:\s*(.+)$", line, re.IGNORECASE)
            if m and m.group(1).strip():
                found["sold_to"] = _strip_hidden_country_tail("Sold to", m.group(1))

            m = re.search(r"\bSHIP\s+TO\s*:\s*(.+)$", line, re.IGNORECASE)
            if m and m.group(1).strip():
                found["ship_to"] = _strip_hidden_country_tail("Ship to", m.group(1))

        if address_blocks.get("bill_to"):
            page_rows = _upsert_kv_row(page_rows, "Bill to", address_blocks["bill_to"])
        if address_blocks.get("sold_to"):
            found["sold_to"] = address_blocks["sold_to"]
        if address_blocks.get("ship_to"):
            found["ship_to"] = address_blocks["ship_to"]

        bill_to_val = ""
        for row in page_rows:
            if _norm_key_token(row.get("key", "")) == "billto":
                bill_to_val = str(row.get("value", "")).strip()
                break

        if not found["sold_to"] and bill_to_val:
            found["sold_to"] = bill_to_val
        if not found["ship_to"] and bill_to_val:
            found["ship_to"] = bill_to_val
            
        for line in lines:
            m = re.match(
                r'^\s*BILL\s+TO\s*:\s*(.+?)\s+\1\s*$',
                line, re.IGNORECASE
            )
            if m:
                bill_val = m.group(1).strip()
                page_rows = _upsert_kv_row(page_rows, "Bill to Company", bill_val)
                page_rows = _upsert_kv_row(
                    page_rows, "Ship to Company", bill_val, after_key="Bill to Company"
                )
                break

        if found["sold_to"]:
            page_rows = _upsert_kv_row(page_rows, "Sold to", found["sold_to"], after_key="Bill to")
        if found["ship_to"]:
            page_rows = _upsert_kv_row(page_rows, "Ship to", found["ship_to"], after_key="Sold to")
        if found["ship_via"]:
            page_rows = _upsert_kv_row(page_rows, "Ship via", found["ship_via"])
        if found["freight_terms"]:
            page_rows = _upsert_kv_row(page_rows, "Freight Terms", found["freight_terms"])

        if found["csr_email"]:
            page_rows = _upsert_kv_row(page_rows, "CSR Email", found["csr_email"])
        else:
            for row in page_rows:
                if _norm_key_token(row.get("key", "")) == "csremail":
                    row["value"] = _repair_csr_email_value(row.get("value", ""))

        if found["request_date"]:
            page_rows = _upsert_kv_row(page_rows, "Request Date", found["request_date"])
        if found["packing"]:
            page_rows = _upsert_kv_row(page_rows, "PACKING INSTRUCTIONS", found["packing"])
        if found["sampling"]:
            page_rows = _upsert_kv_row(page_rows, "SAMPLING INSTRUCTIONS", found["sampling"])
        if found["special"]:
            page_rows = _upsert_kv_row(page_rows, "SPECIAL INSTRUCTIONS", found["special"])
        if found["version"]:
            page_rows = _upsert_kv_row(page_rows, "Version", found["version"])

        factory_no_header = _extract_factory_no_header_value(lines)
        if factory_no_header:
            page_rows = _upsert_kv_row(page_rows, "Factory No", factory_no_header)

        out[page] = page_rows

    return out


_TABLE_CONT_ROW_RE = re.compile(
    r"^\s*(\d+)\s+(CB[A-Z0-9]+)\s+(YES|NO)\s+([A-Z0-9]+)\s+(S\d{2,4})\s+([A-Z0-9]+)\s+(\d{12,14})(?:\s+([A-Z0-9/\-]+))?\s+(\d+)\s*$",
    re.IGNORECASE,
)

def _extract_prev_size_hint(lines, idx):
    for j in range(idx - 1, max(-1, idx - 4), -1):
        up = str(lines[j]).upper()
        m = re.search(r"([A-Z]{1,4}(?:-[A-Z0-9]{0,8}){1,4})\s*$", up)
        if not m:
            continue
        token = m.group(1).strip("-")
        if token and token not in {"BOYS", "TOPS"}:
            return token
    return ""

def _extract_next_size_suffix(lines, idx):
    for j in range(idx + 1, min(len(lines), idx + 3)):
        compact = re.sub(r"\s+", "", str(lines[j]).upper())
        m = re.search(r"(-\d{1,2}-\d{2,3}/\d{2,3}|/\d{2,3})", compact)
        if m:
            return m.group(1)
    return ""

def _extract_continuation_rows_from_lines(lines):
    rows = []
    for idx, line in enumerate(lines):
        m = _TABLE_CONT_ROW_RE.match(str(line).strip())
        if not m:
            continue

        size = (m.group(8) or "").strip()
        if not size:
            prev_hint = _extract_prev_size_hint(lines, idx)
            next_suffix = _extract_next_size_suffix(lines, idx)
            if prev_hint and next_suffix and next_suffix not in prev_hint:
                size = f"{prev_hint}{next_suffix}"
            elif prev_hint:
                size = prev_hint
            elif next_suffix:
                size = next_suffix.strip("-")

        rows.append(
            {
                "Line #": m.group(1),
                "Part Number": m.group(2).upper(),
                "CE & UKCA_Mark": m.group(3).upper(),
                "Style/material#": m.group(4).upper(),
                "Season and Date": m.group(5).upper(),
                "Color code": m.group(6).upper(),
                "UPC-A/EAN-13": m.group(7),
                "Size": size,
                "Quantity": m.group(9),
            }
        )

    return rows

_ORDER_LINE_HEADERS = [
    "Line #",
    "Part Number",
    "CE & UKCA_Mark",
    "Style/material#",
    "Season and Date",
    "Utah Sterilization Permit No.",
    "Color code",
    "UPC-A/EAN-13",
    "Size category",
    "Size",
    "Quantity",
]

_CUT_STYLE_ORDER_HEADERS = [
    "Line #",
    "Part Number",
    "CE & UKCA_Mark",
    "Cut",
    "Style",
    "Utah Sterilization Permit No.",
    "Quantity",
]

def _order_total_row(total):
    row = {header: "" for header in _ORDER_LINE_HEADERS}
    row["Line #"] = "Total Quantity"
    row["Quantity"] = str(total).strip()
    return row

def _cut_style_total_row(total):
    row = {header: "" for header in _CUT_STYLE_ORDER_HEADERS}
    row["Line #"] = "Total Quantity"
    row["Quantity"] = str(total).strip()
    return row

def _clean_pdf_table_cell(value):
    return re.sub(r"\s+", " ", str(value or "").replace("\n", " ")).strip()

def _is_boardriders_line_header(row):
    joined = " ".join(_clean_pdf_table_cell(c).lower() for c in row)
    return (
        "line" in joined
        and "part number" in joined
        and "quantity" in joined
        and ("upc" in joined or "ean" in joined)
    )

def _is_cut_style_line_header(row):
    joined = " ".join(_clean_pdf_table_cell(c).lower() for c in row)
    return (
        "line" in joined
        and "part number" in joined
        and "quantity" in joined
        and "cut" in joined
        and "style" in joined
        and ("upc" not in joined and "ean" not in joined)
    )

def _semantic_cut_style_row_from_pdfplumber(row):
    cells = [_clean_pdf_table_cell(c) for c in row]
    if len(cells) < 7 or not cells[0].isdigit():
        return None
    if not cells[1].upper().startswith("CB"):
        return None

    qty = cells[-1]
    if not re.fullmatch(r"\d+", qty):
        return None

    permit = ""
    if len(cells) > 7:
        permit = cells[7]

    return {
        "Line #": cells[0],
        "Part Number": cells[1],
        "CE & UKCA_Mark": cells[2],
        "Cut": cells[4] if len(cells) > 4 else "",
        "Style": cells[5] if len(cells) > 5 else "",
        "Utah Sterilization Permit No.": permit,
        "Quantity": qty,
    }

def _semantic_order_row_from_pdfplumber(row, has_header):
    cells = [_clean_pdf_table_cell(c) for c in row]
    if not cells:
        return None

    if not cells[0].isdigit():
        return None
    if len(cells) < 10 or not cells[1].upper().startswith("CB"):
        return None

    if has_header:
        idx = {
            "line": 0,
            "part": 1,
            "ce": 2,
            "style": 3,
            "season": 5,
            "permit": 6,
            "color": 7,
            "upc": 8,
            "category": 10,
            "size": 11,
            "quantity": 12,
        }
    else:
        idx = {
            "line": 0,
            "part": 1,
            "ce": 2,
            "style": 3,
            "season": 4,
            "permit": 5,
            "color": 6,
            "upc": 7,
            "category": 8,
            "size": 9,
            "quantity": 10,
        }

    def get(name):
        pos = idx[name]
        return cells[pos] if pos < len(cells) else ""

    qty = get("quantity")
    if not re.fullmatch(r"\d+", qty):
        return None

    return {
        "Line #": get("line"),
        "Part Number": get("part"),
        "CE & UKCA_Mark": get("ce"),
        "Style/material#": get("style"),
        "Season and Date": get("season"),
        "Utah Sterilization Permit No.": get("permit"),
        "Color code": get("color"),
        "UPC-A/EAN-13": get("upc"),
        "Size category": get("category"),
        "Size": _normalize_size_value(get("size")),
        "Quantity": qty,
    }

def _join_fragments(*values):
    return "".join(_clean_pdf_table_cell(v) for v in values if _clean_pdf_table_cell(v))

def _words_from_fragment_rows(rows, row_indexes, col_indexes):
    words = []
    for ri in row_indexes:
        if ri < 0 or ri >= len(rows):
            continue
        cells = [_clean_pdf_table_cell(c) for c in rows[ri]]
        for ci in col_indexes:
            if ci < len(cells) and cells[ci]:
                words.append(cells[ci])
    return words

def _semantic_fragmented_order_row_from_pdfplumber(table_rows, row_idx):
    cells = [_clean_pdf_table_cell(c) for c in table_rows[row_idx]]
    if len(cells) < 17 or not cells[0].isdigit():
        return None

    part = _join_fragments(cells[2] if len(cells) > 2 else "", cells[3] if len(cells) > 3 else "")
    if not part.upper().startswith("CB"):
        return None

    qty = cells[16] if len(cells) > 16 else ""
    if not re.fullmatch(r"\d+", qty):
        return None

    category_words = _words_from_fragment_rows(
        table_rows,
        [row_idx - 2, row_idx - 1, row_idx, row_idx + 1, row_idx + 2],
        [13, 14],
    )
    category_pairs = []
    for i in range(0, len(category_words), 2):
        left = category_words[i]
        right = category_words[i + 1] if i + 1 < len(category_words) else ""
        category_pairs.append(_join_fragments(left, right))
    category = " ".join(category_pairs)
    category = _clean_cell_text(category)
    category = (
        category
        .replace("ANDELA STICBOT TOMS", "AND ELASTIC BOTTOMS")
        .replace("ELASTICBOT TOMS", "ELASTIC BOTTOMS")
    )

    size_parts = _words_from_fragment_rows(
        table_rows,
        [row_idx - 1, row_idx, row_idx + 1],
        [15],
    )
    size = _normalize_size_value(" ".join(size_parts))

    return {
        "Line #": cells[0],
        "Part Number": part.upper(),
        "CE & UKCA_Mark": cells[4] if len(cells) > 4 else "",
        "Style/material#": cells[5] if len(cells) > 5 else "",
        "Season and Date": cells[7] if len(cells) > 7 else "",
        "Utah Sterilization Permit No.": cells[8] if len(cells) > 8 else "",
        "Color code": cells[9] if len(cells) > 9 else "",
        "UPC-A/EAN-13": cells[11] if len(cells) > 11 else "",
        "Size category": category,
        "Size": size,
        "Quantity": qty,
    }

def _merge_order_continuation(prev_row, continuation_cells):
    if not prev_row:
        return

    cells = [_clean_pdf_table_cell(c) for c in continuation_cells]
    meaningful = [c for c in cells if c]
    if not meaningful:
        return
    if cells and cells[0].isdigit():
        return

    category_tail = ""
    size_tail = ""

    if len(cells) >= 10:
        category_tail = cells[-3]
        size_tail = cells[-2]
    elif len(meaningful) >= 2:
        category_tail = meaningful[-2]
        size_tail = meaningful[-1]
    else:
        only = meaningful[0]
        if re.search(r"\d", only) or "每" in only:
            size_tail = only
        else:
            category_tail = only

    if category_tail:
        current = _clean_cell_text(prev_row.get("Size category", ""))
        if category_tail not in current:
            prev_row["Size category"] = _clean_cell_text(f"{current} {category_tail}")

    if size_tail:
        current = _clean_cell_text(prev_row.get("Size", ""))
        if size_tail not in current:
            prev_row["Size"] = _normalize_size_value(f"{current} {size_tail}")

def _extract_next_order_prefix_from_cells(cells):
    cells = [_clean_pdf_table_cell(c) for c in cells]
    if not cells or cells[0].isdigit():
        return None

    meaningful = [c for c in cells if c]
    if not meaningful:
        return None

    category = ""
    size = ""

    if len(cells) >= 13:
        category = cells[10]
        size = cells[11]
    elif len(cells) >= 11:
        category = cells[8]
        size = cells[9]

    if not category and not size:
        if len(meaningful) >= 2:
            category, size = meaningful[-2], meaningful[-1]
        elif re.search(r"\b(Women|Men|Boys|Girls|TOPS|BOTTOMS)\b", meaningful[0], re.IGNORECASE):
            category = meaningful[0]
        else:
            size = meaningful[0]

    category = _clean_cell_text(category)
    size = _normalize_size_value(size)

    if not category and not size:
        return None
    if category.lower().startswith("total quantity"):
        return None

    return {"category": category, "size": size}

def _apply_next_order_prefix(row, prefix):
    if not isinstance(row, dict) or not prefix:
        return row

    prefix_category = _clean_cell_text(prefix.get("category", ""))
    prefix_size = _normalize_size_value(prefix.get("size", ""))

    if prefix_category:
        current = _clean_cell_text(row.get("Size category", ""))
        if current and prefix_category.lower() not in current.lower():
            row["Size category"] = _clean_cell_text(f"{prefix_category} {current}")
        elif not current:
            row["Size category"] = prefix_category

    if prefix_size:
        current = _normalize_size_value(row.get("Size", ""))
        if current and not current.upper().startswith(prefix_size.upper()):
            row["Size"] = _normalize_size_value(f"{prefix_size}{current}")
        elif not current:
            row["Size"] = prefix_size

    return row

def _extract_boardriders_order_tables(pdf_path):
    """
    Parse Boardriders/Avery order line tables from pdfplumber's table grid.

    Camelot lattice often creates many empty spacer columns for this template.
    pdfplumber keeps the semantic item columns, including continuation pages.
    """
    page_tables = {}
    previous_row = None
    pending_next_prefix = None

    try:
        with pdfplumber.open(pdf_path) as pdf:
            for page_number, page in enumerate(pdf.pages, start=1):
                rows_for_page = []
                found_header = False
                found_cut_style_header = False

                for tbl in page.extract_tables() or []:
                    for row_idx, raw_row in enumerate(tbl or []):
                        cells = [_clean_pdf_table_cell(c) for c in raw_row]
                        if not any(cells):
                            continue

                        if _is_boardriders_line_header(cells):
                            found_header = True
                            continue

                        if _is_cut_style_line_header(cells):
                            found_cut_style_header = True
                            continue

                        if cells[0].lower().startswith("total quantity"):
                            total = next((c for c in reversed(cells) if re.fullmatch(r"\d+", c)), "")
                            if total:
                                if found_cut_style_header and not found_header:
                                    rows_for_page.append(_cut_style_total_row(total))
                                else:
                                    rows_for_page.append(_order_total_row(total))
                            continue

                        if found_cut_style_header and not found_header:
                            parsed = _semantic_cut_style_row_from_pdfplumber(cells)
                            if parsed:
                                rows_for_page.append(parsed)
                                previous_row = parsed
                                continue

                        parsed = _semantic_fragmented_order_row_from_pdfplumber(tbl, row_idx)
                        if parsed:
                            parsed = _apply_next_order_prefix(parsed, pending_next_prefix)
                            pending_next_prefix = None
                            rows_for_page.append(parsed)
                            previous_row = parsed
                            continue

                        parsed = _semantic_order_row_from_pdfplumber(cells, found_header)
                        if parsed:
                            parsed = _apply_next_order_prefix(parsed, pending_next_prefix)
                            pending_next_prefix = None
                            rows_for_page.append(parsed)
                            previous_row = parsed
                            continue

                        if previous_row and not rows_for_page:
                            _merge_order_continuation(previous_row, cells)
                        elif rows_for_page:
                            maybe_prefix = _extract_next_order_prefix_from_cells(cells)
                            if maybe_prefix:
                                pending_next_prefix = maybe_prefix

                data_rows = [
                    r for r in rows_for_page
                    if isinstance(r, dict) and str(r.get("Line #", "")).isdigit()
                ]
                if data_rows:
                    page_tables[f"page_{page_number}"] = [rows_for_page]
                elif rows_for_page:
                    page_tables.setdefault(f"page_{page_number}", []).append(rows_for_page)
    except Exception:
        return {}

    return page_tables

def _prefer_semantic_order_tables(existing_tables, order_tables):
    if not order_tables:
        return existing_tables

    out = {
        page: (list(tables) if isinstance(tables, list) else tables)
        for page, tables in (existing_tables or {}).items()
    }

    for page, semantic_tables in order_tables.items():
        current = out.get(page, [])
        if not isinstance(current, list):
            current = []

        kept = []
        for table in current:
            if _is_synthetic_col_table(table):
                continue
            if _is_total_only_table(table):
                continue
            if _is_col_layout_table(table) and _table_has_line_items(table):
                continue
            if _table_has_line_items(table):
                continue
            kept.append(table)

        out[page] = semantic_tables + kept

    return out

def _is_line_level_table(table):
    if not isinstance(table, list) or not table or not isinstance(table[0], dict):
        return False
    first_keys = {_norm_key_token(k) for k in table[0].keys()}
    return {"seq", "enteredqty", "orderedqty"}.issubset(first_keys)

def _normalize_line_level_size_value(value):
    text = str(value or "").upper()
    text = re.sub(r"\s+", "", text)
    return text

def _line_level_signature(table):
    if not _is_line_level_table(table):
        return None

    rows = []
    for row in table:
        if not isinstance(row, dict):
            continue
        rows.append((
            str(row.get("Seq", "")).strip(),
            _normalize_line_level_size_value(row.get("Size", "")),
            str(row.get("Entered Qty", "")).strip(),
            str(row.get("Ordered Qty", "")).strip(),
        ))

    rows = [r for r in rows if any(part for part in r)]
    return tuple(rows) if rows else None

def _is_line_detail_table(table):
    if not isinstance(table, list) or not table or not isinstance(table[0], dict):
        return False
    return set(table[0].keys()) == {"Seq", "Field Name", "Default Value"}

def _line_detail_row_keys(table):
    if not _is_line_detail_table(table):
        return frozenset()

    keys = set()
    for row in table:
        if not isinstance(row, dict):
            continue

        seq = str(row.get("Seq", "")).strip()
        field_name = str(row.get("Field Name", "")).strip().upper()
        default_value = str(row.get("Default Value", "")).strip()
        if seq and field_name:
            keys.add((seq, field_name, default_value))

    return frozenset(keys)

def _dedupe_repeated_line_level_tables(tables_by_page):
    if not isinstance(tables_by_page, dict):
        return tables_by_page
 
    out = {
        page: (list(tables) if isinstance(tables, list) else tables)
        for page, tables in tables_by_page.items()
    }
 
    page_names = sorted(out.keys(), key=lambda p: _page_num(p) or 10**9)
 
    # ── Pass 1 (original): exact-signature dedup ─────────────────────────────
    for idx in range(len(page_names) - 1):
        prev_page = page_names[idx]
        next_page = page_names[idx + 1]
 
        prev_tables = out.get(prev_page)
        next_tables = out.get(next_page)
        if not isinstance(prev_tables, list) or not isinstance(next_tables, list):
            continue
 
        prev_line = [t for t in prev_tables if _is_line_level_table(t)]
        next_line = [t for t in next_tables if _is_line_level_table(t)]
        if not prev_line or not next_line:
            continue
 
        prev_non_line = [t for t in prev_tables if not _is_line_level_table(t)]
        next_non_line = [t for t in next_tables if not _is_line_level_table(t)]
 
        next_sigs = {sig for sig in (_line_level_signature(t) for t in next_line) if sig}
        if not next_sigs:
            continue
 
        if prev_non_line and not next_non_line:
            filtered_prev = []
            for table in prev_tables:
                sig = _line_level_signature(table)
                if sig and sig in next_sigs:
                    continue
                filtered_prev.append(table)
            out[prev_page] = filtered_prev
 
    # ── Pass 2 (NEW): subset dedup ────────────────────────────────────────────
    # Drop any page's line-level tables whose (Seq, EnteredQty) rows are all
    # already present in a prior page's line-level tables.
 
    def _ll_row_keys(table):
        """Return frozenset of (seq, entered_qty) for a line-level table."""
        keys = set()
        for row in table:
            if not isinstance(row, dict):
                continue
            seq = str(row.get("Seq", "")).strip()
            qty = str(row.get("Entered Qty", "")).strip()
            if seq and qty:
                keys.add((seq, qty))
        return frozenset(keys)
 
    # Build cumulative prior-page row-key sets per page
    cumulative_keys: set = set()
    cumulative_detail_keys: set = set()
    for page in page_names:
        tables = out.get(page, [])
        if not isinstance(tables, list):
            continue
 
        curr_ll_tables = [t for t in tables if _is_line_level_table(t)]
        curr_ll_keys = set()
        for tbl in curr_ll_tables:
            curr_ll_keys.update(_ll_row_keys(tbl))

        curr_detail_keys = set()
        for tbl in tables:
            if _is_line_detail_table(tbl):
                curr_detail_keys.update(_line_detail_row_keys(tbl))

        # Repeated qty rows can still be legitimate if the page introduces
        # new per-seq detail rows, such as distinct style numbers for the
        # same size/qty grid.
        has_new_detail_context = bool(curr_detail_keys - cumulative_detail_keys)
 
        # If ALL rows of this page's line-level tables already appeared earlier,
        # drop the line-level tables (keep non-line tables untouched).
        if curr_ll_keys and curr_ll_keys.issubset(cumulative_keys) and not has_new_detail_context:
            out[page] = [t for t in tables if not _is_line_level_table(t)]
        else:
            # Add this page's row keys to the cumulative set for future pages
            cumulative_keys.update(curr_ll_keys)
        cumulative_detail_keys.update(curr_detail_keys)
    # ── END Pass 2 ────────────────────────────────────────────────────────────
 
    return out

def _is_synthetic_col_table(table):
    if not isinstance(table, list) or not table:
        return False
    dict_rows = [row for row in table if isinstance(row, dict)]
    if not dict_rows:
        return False

    keys = set()
    for row in dict_rows:
        keys.update(str(k) for k in row.keys())

    if keys and all(re.match(r"^COL_\d+$", k) for k in keys):
        return True
    return _is_col_layout_table(dict_rows)


def _sync_page_wise_tables(page_wise_results, tables_by_page):
    if not isinstance(page_wise_results, dict) or not isinstance(tables_by_page, dict):
        return page_wise_results

    all_pages = set(page_wise_results.keys()) | set(tables_by_page.keys())

    for page in all_pages:
        tables = tables_by_page.get(page, [])
        if page not in page_wise_results or not isinstance(page_wise_results[page], dict):
            page_wise_results[page] = {
                "header_information": [],
                "other_information": {},
                "tables": tables,
            }
            continue

        page_wise_results[page]["tables"] = tables

    return page_wise_results

def _table_has_line_items(table):
    if not isinstance(table, list):
        return False
    for row in table:
        if not isinstance(row, dict):
            continue
        values = [str(v).strip() for v in row.values()]
        has_part = any(v.upper().startswith("CB") for v in values)
        has_qty_like = any(v.isdigit() for v in values)
        if has_part and has_qty_like:
            return True
        for k, v in row.items():
            nk = _norm_key_token(k)
            sv = str(v).strip()
            if nk in {"line", "line#", "lineno", "linenumber"} and sv.isdigit():
                return True
            if nk in {"partnumber", "part"} and sv.upper().startswith("CB"):
                return True
    return False

def _page_num(page_name):
    m = re.search(r"(\d+)", str(page_name))
    return int(m.group(1)) if m else None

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

def _build_col_layout_template(table):
    if not _is_col_layout_table(table):
        return None
    if not _table_has_line_items(table):
        return None

    header_row = dict(table[0])
    col_keys = _sorted_col_keys(header_row)
    field_to_col = {}

    for col in col_keys:
        h = _norm_key_token(header_row.get(col, ""))
        if not h:
            continue
        if "line" in h and "size" not in h:
            field_to_col.setdefault("line", col)
        elif "partnumber" in h or h == "part":
            field_to_col.setdefault("part", col)
        elif "ce" in h and "ukca" in h:
            field_to_col.setdefault("ce", col)
        elif "style" in h:
            field_to_col.setdefault("style", col)
        elif "season" in h:
            field_to_col.setdefault("season", col)
        elif "colorcode" in h or h == "color" or "color" in h:
            field_to_col.setdefault("color", col)
        elif "upc" in h or "ean13" in h or "ean" in h:
            field_to_col.setdefault("upc", col)
        elif h == "size" or ("size" in h and "category" not in h):
            field_to_col.setdefault("size", col)
        elif "quantity" in h or h == "qty":
            field_to_col.setdefault("quantity", col)

    return {
        "header_row": header_row,
        "col_keys": col_keys,
        "field_to_col": field_to_col,
    }

def _find_nearest_col_template(all_tables_by_page, target_page):
    target_num = _page_num(target_page)
    best = None
    best_dist = 10**9

    for page_name, tables in all_tables_by_page.items():
        if not isinstance(tables, list):
            continue
        for table in tables:
            template = _build_col_layout_template(table)
            if not template:
                continue
            pn = _page_num(page_name)
            dist = abs((pn or 10**6) - (target_num or 10**6))
            if dist < best_dist:
                best_dist = dist
                best = template

    return best

def _project_continuation_rows_to_layout(continuation_rows, template):
    if not template:
        return continuation_rows

    col_keys = template["col_keys"]
    header_row = template["header_row"]
    fmap = dict(template["field_to_col"])

    # Fallbacks for known order-form layout.
    fallback = {
        "line": "COL_1",
        "part": "COL_3",
        "ce": "COL_5",
        "style": "COL_7",
        "season": "COL_11",
        "color": "COL_15",
        "upc": "COL_17",
        "size": "COL_23",
        "quantity": "COL_25",
    }
    for k, v in fallback.items():
        if k not in fmap and v in col_keys:
            fmap[k] = v

    projected = [{k: header_row.get(k, "") for k in col_keys}]
    for src in continuation_rows:
        row = {k: "" for k in col_keys}
        if "line" in fmap:
            row[fmap["line"]] = src.get("Line #", "")
        if "part" in fmap:
            row[fmap["part"]] = src.get("Part Number", "")
        if "ce" in fmap:
            row[fmap["ce"]] = src.get("CE & UKCA_Mark", "")
        if "style" in fmap:
            row[fmap["style"]] = src.get("Style/material#", "")
        if "season" in fmap:
            row[fmap["season"]] = src.get("Season and Date", "")
        if "color" in fmap:
            row[fmap["color"]] = src.get("Color code", "")
        if "upc" in fmap:
            row[fmap["upc"]] = src.get("UPC-A/EAN-13", "")
        if "size" in fmap:
            row[fmap["size"]] = src.get("Size", "")
        if "quantity" in fmap:
            row[fmap["quantity"]] = src.get("Quantity", "")
        projected.append(row)

    return projected

def _is_total_only_table(table):
    if not isinstance(table, list) or len(table) != 1 or not isinstance(table[0], dict):
        return False
    values = [str(v).strip() for v in table[0].values()]
    joined = " ".join(values).lower()
    if "total quantity" not in joined:
        return False
    meaningful = [v for v in values if v and v.lower() not in {"none", "nil"}]
    return len(meaningful) <= 3

def _table_to_continuation_rows(table):
    if not isinstance(table, list):
        return []

    rows = []
    for row in table:
        if not isinstance(row, dict):
            continue

        canon = {}
        for k, v in row.items():
            nk = _norm_key_token(k)
            sv = str(v).strip()
            if not sv:
                continue
            if "line" in nk and "size" not in nk:
                canon["Line #"] = sv
            elif "partnumber" in nk or nk == "part":
                canon["Part Number"] = sv
            elif "ukca" in nk or (nk.startswith("ce") and "mark" in nk):
                canon["CE & UKCA_Mark"] = sv
            elif "style" in nk:
                canon["Style/material#"] = sv
            elif "season" in nk:
                canon["Season and Date"] = sv
            elif "color" in nk:
                canon["Color code"] = sv
            elif "upc" in nk or "ean" in nk:
                canon["UPC-A/EAN-13"] = sv
            elif nk == "size" or ("size" in nk and "category" not in nk):
                canon["Size"] = sv
            elif "quantity" in nk or nk == "qty":
                canon["Quantity"] = sv

        line = str(canon.get("Line #", "")).strip()
        part = str(canon.get("Part Number", "")).upper().strip()
        qty = str(canon.get("Quantity", "")).strip()

        if line.isdigit() and part.startswith("CB") and qty.isdigit():
            rows.append(canon)

    return rows

def _clean_cell_text(value):
    txt = re.sub(r"\s+", " ", str(value or "")).strip()
    if txt.lower() in {"none", "nil"}:
        return ""
    return txt

def _normalize_size_value(value):
    txt = _clean_cell_text(value)
    if not txt:
        return ""
    txt = re.sub(r"\s*-\s*", "-", txt)
    txt = re.sub(r"\s*/\s*", "/", txt)
    return txt

def _find_col_by_header(header_row, col_keys, required_tokens, banned_tokens=None):
    banned_tokens = banned_tokens or []
    for col in col_keys:
        h = _norm_key_token(header_row.get(col, ""))
        if not h:
            continue
        if all(tok in h for tok in required_tokens) and all(tok not in h for tok in banned_tokens):
            return col
    return None

def _find_main_col_layout_table(tables):
    if not isinstance(tables, list):
        return None
    for t in tables:
        if _is_col_layout_table(t) and len(t) >= 2:
            return t
    return None

def _normalize_col_layout_table(table):
    if not _is_col_layout_table(table):
        return table
    if not table or not isinstance(table[0], dict):
        return table

    out = [dict(r) if isinstance(r, dict) else r for r in table]
    header = out[0]
    col_keys = _sorted_col_keys(header)

    # Merge split Style/material# fragments spread across blank-header columns.
    style_col = _find_col_by_header(header, col_keys, ["style"], [])
    style_trail = []
    if style_col and style_col in col_keys:
        sidx = col_keys.index(style_col)
        for c in col_keys[sidx + 1:]:
            h = _norm_key_token(header.get(c, ""))
            if h:
                break
            style_trail.append(c)

    size_col = _find_col_by_header(header, col_keys, ["size"], ["category"])
    size_cat_col = _find_col_by_header(header, col_keys, ["size", "category"], [])

    for i in range(1, len(out)):
        row = out[i]
        if not isinstance(row, dict):
            continue

        if style_col and style_trail:
            parts = []
            for c in [style_col] + style_trail:
                v = _clean_cell_text(row.get(c, ""))
                if v:
                    parts.append(v)
            if len(parts) >= 2:
                merged = "".join(p.replace(" ", "") for p in parts)
                row[style_col] = merged
                for c in style_trail:
                    row[c] = ""
            elif len(parts) == 1:
                row[style_col] = parts[0].replace(" ", "")

        if size_col:
            row[size_col] = _normalize_size_value(row.get(size_col, ""))
        if size_cat_col:
            row[size_cat_col] = _clean_cell_text(row.get(size_cat_col, ""))

    return out

def _extract_page_leading_overflow(lines):
    if not isinstance(lines, list):
        return {"size_suffix": "", "category_text": "", "first_row_prefix": ""}

    first_row_idx = None
    for i, line in enumerate(lines):
        if _TABLE_CONT_ROW_RE.match(str(line).strip()):
            first_row_idx = i
            break
    if first_row_idx is None or first_row_idx <= 0:
        return {"size_suffix": "", "category_text": "", "first_row_prefix": ""}

    lead = [str(x).strip() for x in lines[:first_row_idx] if str(x).strip()]
    lead_joined = " ".join(lead)

    size_suffix = ""
    m = re.search(r"/\d{2,3}", lead_joined)
    if m:
        size_suffix = m.group(0)

    cat_base = ""
    if re.search(r"\bBOYS\s+TOPS\b", lead_joined, re.IGNORECASE):
        cat_base = "Boys TOPS"

    cat_tail = ""
    m = re.search(r":\s*\d+\s*-\s*\d+", lead_joined)
    if m:
        cat_tail = re.sub(r"\s+", " ", m.group(0)).strip()

    category_text = ""
    if cat_base and cat_tail:
        category_text = f"{cat_base} {cat_tail}"
    elif cat_base:
        category_text = cat_base

    first_row_prefix = ""
    for ln in lead:
        up = ln.upper().strip()
        m = re.match(r"^([A-Z]{1,4}(?:-[A-Z]{1,4})-)$", up)
        if m:
            first_row_prefix = m.group(1)
            break

    return {
        "size_suffix": size_suffix,
        "category_text": category_text,
        "first_row_prefix": first_row_prefix,
    }

def _find_last_data_row_index(table, line_col):
    if not isinstance(table, list):
        return None
    for i in range(len(table) - 1, 0, -1):
        row = table[i]
        if not isinstance(row, dict):
            continue
        if line_col:
            lv = _clean_cell_text(row.get(line_col, ""))
            if lv.isdigit():
                return i
    return None

def _find_first_data_row_index(table, line_col):
    if not isinstance(table, list):
        return None
    for i in range(1, len(table)):
        row = table[i]
        if not isinstance(row, dict):
            continue
        if line_col:
            lv = _clean_cell_text(row.get(line_col, ""))
            if lv.isdigit():
                return i
    return None

def _stitch_page_break_overflow(all_tables_by_page, full_text):
    if not isinstance(all_tables_by_page, dict) or not isinstance(full_text, dict):
        return all_tables_by_page

    page_names = sorted(all_tables_by_page.keys(), key=lambda p: _page_num(p) or 10**9)
    for idx in range(1, len(page_names)):
        prev_page = page_names[idx - 1]
        curr_page = page_names[idx]

        prev_table = _find_main_col_layout_table(all_tables_by_page.get(prev_page))
        curr_table = _find_main_col_layout_table(all_tables_by_page.get(curr_page))
        if not prev_table or not curr_table:
            continue

        prev_header = prev_table[0]
        curr_header = curr_table[0]
        prev_cols = _sorted_col_keys(prev_header)
        curr_cols = _sorted_col_keys(curr_header)

        prev_line_col = _find_col_by_header(prev_header, prev_cols, ["line"], ["size"])
        prev_size_col = _find_col_by_header(prev_header, prev_cols, ["size"], ["category"])
        prev_cat_col = _find_col_by_header(prev_header, prev_cols, ["size", "category"], [])

        curr_line_col = _find_col_by_header(curr_header, curr_cols, ["line"], ["size"])
        curr_size_col = _find_col_by_header(curr_header, curr_cols, ["size"], ["category"])
        curr_cat_col = _find_col_by_header(curr_header, curr_cols, ["size", "category"], [])

        lines = _sorted_page_text_lines(full_text, curr_page)
        overflow = _extract_page_leading_overflow(lines)
        if not any(overflow.values()):
            continue

        prev_row_idx = _find_last_data_row_index(prev_table, prev_line_col)
        if prev_row_idx is not None and prev_size_col:
            prev_size = _normalize_size_value(prev_table[prev_row_idx].get(prev_size_col, ""))
            if overflow["size_suffix"] and prev_size and overflow["size_suffix"] not in prev_size:
                prev_table[prev_row_idx][prev_size_col] = _normalize_size_value(f"{prev_size}{overflow['size_suffix']}")

            if prev_cat_col and overflow["category_text"]:
                prev_cat = _clean_cell_text(prev_table[prev_row_idx].get(prev_cat_col, ""))
                if overflow["category_text"] not in prev_cat:
                    if prev_cat:
                        if ":" in prev_cat:
                            # keep existing rich value
                            pass
                        else:
                            prev_table[prev_row_idx][prev_cat_col] = overflow["category_text"]
                    else:
                        prev_table[prev_row_idx][prev_cat_col] = overflow["category_text"]

        curr_row_idx = _find_first_data_row_index(curr_table, curr_line_col)
        if curr_row_idx is not None and curr_size_col:
            curr_size = _normalize_size_value(curr_table[curr_row_idx].get(curr_size_col, ""))
            prefix = overflow["first_row_prefix"]
            if prefix and curr_size and not curr_size.upper().startswith(prefix.upper()):
                curr_table[curr_row_idx][curr_size_col] = _normalize_size_value(f"{prefix}{curr_size.lstrip('-')}")

        if curr_cat_col and overflow["category_text"]:
            for i in range(1, len(curr_table)):
                row = curr_table[i]
                if not isinstance(row, dict):
                    continue
                lv = _clean_cell_text(row.get(curr_line_col, "")) if curr_line_col else ""
                if not lv.isdigit():
                    continue
                cv = _clean_cell_text(row.get(curr_cat_col, ""))
                if not cv:
                    row[curr_cat_col] = overflow["category_text"]

    return all_tables_by_page

def _augment_pdf_tables_from_full_text(pdf_tables, full_text):
    if not isinstance(pdf_tables, dict) or not isinstance(full_text, dict):
        return pdf_tables

    out = {k: (list(v) if isinstance(v, list) else v) for k, v in pdf_tables.items()}
    for page in set(list(out.keys()) + list(full_text.keys())):
        lines = _sorted_page_text_lines(full_text, page)
        continuation_rows = _extract_continuation_rows_from_lines(lines)
        if len(continuation_rows) < 2:
            continue

        tables = out.get(page)
        if not isinstance(tables, list):
            tables = []

        template = _find_nearest_col_template(out, page)
        normalized_tables = []
        for t in tables:
            if _is_total_only_table(t):
                continue
            if _table_has_line_items(t) and not _is_col_layout_table(t):
                semantic_rows = _table_to_continuation_rows(t)
                if semantic_rows:
                    normalized_tables.append(_project_continuation_rows_to_layout(semantic_rows, template))
                    continue
            normalized_tables.append(t)

        has_line_items = any(_table_has_line_items(t) for t in normalized_tables)
        if has_line_items:
            out[page] = normalized_tables
            continue

        continuation_layout = _project_continuation_rows_to_layout(continuation_rows, template)
        out[page] = [continuation_layout] + normalized_tables

    for page, tables in list(out.items()):
        if not isinstance(tables, list):
            continue
        out[page] = [_normalize_col_layout_table(t) if _is_col_layout_table(t) else t for t in tables]

    out = _stitch_page_break_overflow(out, full_text)

    return out

def _sync_page_wise_from_flat_kv(page_wise_results, flat_kv_pairs, priority_keys):
    if not isinstance(page_wise_results, dict) or not isinstance(flat_kv_pairs, dict):
        return page_wise_results

    priority_set = set(priority_keys or [])

    for page, rows in flat_kv_pairs.items():
        if not isinstance(rows, list):
            continue

        header_info = []
        other_info = {}

        for row in rows:
            if not isinstance(row, dict):
                continue
            key = str(row.get("key", "")).strip()
            value = str(row.get("value", "")).strip()
            if not key or not value:
                continue

            if key in priority_set:
                header_info.append({key: value})
            else:
                if key not in other_info:
                    other_info[key] = value
                else:
                    if isinstance(other_info[key], list):
                        other_info[key].append(value)
                    else:
                        other_info[key] = [other_info[key], value]

        if page not in page_wise_results or not isinstance(page_wise_results[page], dict):
            page_wise_results[page] = {"header_information": [], "other_information": {}, "tables": []}

        page_wise_results[page]["header_information"] = header_info
        page_wise_results[page]["other_information"] = other_info

    return page_wise_results

def group_by_headings(pdf_path, headings, key_map):
    grouped = {h: [] for h in headings}
    current_heading = None

    with pdfplumber.open(pdf_path) as pdf:
        for page in pdf.pages:
            page_text = page.extract_text() or ""
            if _is_order_creation_form_text(page_text):
                lines = _extract_positioned_text_lines(page)
            else:
                lines = page_text.splitlines() if page_text else []

            for text in lines:
                text = text.strip()
                if not text:
                    continue

                text_lower = text.lower()
                if "others" in text_lower:
                    current_heading = None
                    continue

                matched_heading = None
                for h in headings:
                    if h.casefold() in text_lower:
                        matched_heading = h
                        break

                if matched_heading:
                    current_heading = matched_heading
                elif current_heading:
                    grouped[current_heading].append(text)

    grouped = {h: v for h, v in grouped.items() if v}
    return [{"heading": h, "items": items} for h, items in grouped.items()]

def is_valid_table_row(row_values, expected_cols):
    row = [str(v).strip() for v in row_values]

    # 1️⃣ Reject colon-based KV lines
    colon_count = sum(1 for v in row if ":" in v)
    if colon_count >= 1 and sum(bool(v) for v in row) <= 2:
        return False

    # 2️⃣ Must match header width
    non_empty = sum(bool(v) for v in row)
    if non_empty < max(2, expected_cols // 2):
        return False

    return True

import math
from collections import Counter

def shannon_entropy(text):
    if not text:
        return 0
    freq = Counter(text)
    length = len(text)
    return -sum((c / length) * math.log2(c / length) for c in freq.values())

def is_noise_line(line: str) -> bool:
    if not line or len(line.strip()) < 3:
        return True

    if re.search(
        r'\b(?:Customer\s+P\s*O#?|Customer\s+PO\s+No|SO#?|Page|Request\s+Ship\s+Date)\b\s*:',
        line,
        re.IGNORECASE,
    ):
        return False

    s = line.strip()

    # ── TOTAL FIX: pure numeric strings are never noise ──
    if re.match(r'^\d[\d,]*$', s):
        return False
    # ── END TOTAL FIX ──

    # -------- 1️⃣ Single Character Token Ratio --------
    tokens = s.split()
    if len(tokens) > 6:
        single_ratio = sum(1 for t in tokens if len(t) == 1) / len(tokens)
        if single_ratio > 0.55:
            return True

    # -------- 2️⃣ Symbol Density --------
    symbol_ratio = sum(1 for c in s if not c.isalnum() and c != " ") / len(s)
    if symbol_ratio > 0.4:
        return True

    # -------- 3️⃣ Entropy Check --------
    ent = shannon_entropy(s)

    # OCR junk → low entropy (AAAAAA) or ultra random
    if ent < 2.2 or ent > 5.3:
        return True

    # -------- 4️⃣ Broken OCR Pattern --------
    # Detect spaced letters: A B C D E F G H
    if re.search(r'(?:[A-Za-z]\s){7,}', s):
        return True

    return False

from datetime import datetime
import re

def normalize_value(key: str, value: str):
    if not value:
        return ""

    value = value.strip()

    # ── QUANTITY_PCS FIX: if multiple space-separated numbers, sum them ──
    if key == "quantity_pcs":
        clean = value.replace(",", "")        # ← strip commas FIRST
        nums = re.findall(r'\d+', clean)
        if len(nums) > 1:
            return str(sum(int(n) for n in nums))
        return nums[0] if nums else ""
    # ── END QUANTITY_PCS FIX ──

    # -----------------------------
    # KEY GROUPS
    # -----------------------------
    NUMERIC_ONLY_KEYS = {
        "Nike IM#", "Care code", "Content code",
        "TOT. QUANTITY", "Quantity",
        # removed "Total" — it's wiping grand total numbers
    }

    PHONE_KEYS = {
        "Phone", "Phone#", "TEL#", "TEL", "Tel#", "Fax", "Fax#",
    }

    EMAIL_KEYS = {
        "Email", "E-mail", "Mail", "Contact Email"
    }

    DATE_KEYS = {
        "Date of Purchase", "Order date", "Date Ordered",
        "*Request Date", "*Promised Date",
        "REQUESTED DELIVERY DATE", "Req.Ship Date", "Request Ship Date",
        # removed plain "Date" — too greedy, matches Printed Date etc.
    }

    # -----------------------------
    # NUMERIC FIELDS
    # -----------------------------
    if key in NUMERIC_ONLY_KEYS:
        nums = re.findall(r"\d+", value)
        return nums[0] if nums else ""

    # -----------------------------
    # PHONE FIELDS
    # -----------------------------
    if key in PHONE_KEYS:
        phone_parts = re.findall(
            r'\+?\d[\d\-\s()]{6,}\d',
            value
        )
        if phone_parts:
            return " / ".join(p.strip() for p in phone_parts)
        return value

    # -----------------------------
    # EMAIL FIELDS
    # -----------------------------
    if key in EMAIL_KEYS:

        emails = re.findall(
            r'[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}',
            value
        )

        if not emails:
            return value

        # return first email OR join all
        return "; ".join(emails)

    # -----------------------------
    # DATE FIELDS
    # -----------------------------
    if key in DATE_KEYS:
        date_formats = [
            "%d/%b",
            "%d-%b",
            "%d/%m/%Y",
            "%d-%m-%Y",
            "%Y-%m-%d",
            "%d %b %Y",
            "%d/%m/%y",
            "%d-%b-%Y",
            "%d-%b-%y",
            "%d %b %y",
            "%Y/%m/%d",
        ]

        for fmt in date_formats:
            try:
                parsed = datetime.strptime(value, fmt)

                if "%Y" not in fmt and "%y" not in fmt:
                    return value

                return parsed.strftime("%Y-%m-%d")
            except:
                continue

        return value

    # -----------------------------
    # DEFAULT
    # -----------------------------
    return value

def parse_size_breakdown_col(df):
    """
    Detect and parse a single-column table containing an embedded size breakdown.

    Matches tables like:
        COL_0
        SIZES (Must Capital letters) : Quantity (pcs) :
        S 440
        M 1295
        L 1410
        XL 180
        Total Qty: 3325

    Returns a clean list of dicts:
        [{"Size": "S", "Quantity": "440"}, ..., {"Total Qty": "3325"}]
    or None if the pattern is not found.
    """
    if df.shape[1] == 1:
        # Plain single-column table
        col_values = df.iloc[:, 0].astype(str).str.strip().tolist()
    elif df.shape[1] == 2:
        # Metadata-style table: col-0 is a uniform key (e.g. all "COL_0"), col-1 is the data
        col0_unique = df.iloc[:, 0].astype(str).str.strip().unique()
        if len(col0_unique) == 1:
            col_values = df.iloc[:, 1].astype(str).str.strip().tolist()
        else:
            return None
    else:
        return None

    # Find header row: must contain both "sizes" and "quantity"
    header_idx = None
    for i, val in enumerate(col_values):
        lower = val.lower()
        if "sizes" in lower and "quantity" in lower:
            header_idx = i
            break

    if header_idx is None:
        return None

    size_pattern = re.compile(
        r'^(XS|S|M|L|XL|XXL|2XL|3XL|\d+[A-Z]*)\s+([\d,]+)$', re.IGNORECASE
    )
    total_pattern = re.compile(
        r'total\s*(?:qty|quantity)?\s*[:\-]?\s*([\d,]+)', re.IGNORECASE
    )

    records = []
    total_qty = None

    for val in col_values[header_idx + 1:]:
        if not val:
            continue

        total_match = total_pattern.search(val)
        if total_match:
            total_qty = total_match.group(1).replace(",", "")
            continue

        size_match = size_pattern.match(val)
        if size_match:
            records.append({
                "Size": size_match.group(1).upper(),
                "Quantity": size_match.group(2).replace(",", ""),
            })

    if not records:
        return None

    if total_qty:
        records.append({"Size": "Total Qty", "Quantity": total_qty})

    return records

# ─────────────────────────────────────────────────────────────

def _is_line_level_header_row(row_values: list) -> bool:
    cells = [str(v).strip().lower() for v in row_values if str(v).strip()]
    has_seq     = any("seq" == c for c in cells)
    has_qty_col = any("entered" in c or "ordered" in c for c in cells)
    return has_seq and has_qty_col

def _extract_line_level_table(df) -> list | None:
    """
    Handles TWO camelot extraction patterns for LINE LEVEL SUMMARY:

    Pattern A (pages 2,4,6,8,10) — clean 3-col extraction:
        row: ['Seq', 'Entered Qty',        'Ordered Qty']
        row: ['1',   '2283',               '2283'       ]
        row: ['',    '',                   'SIZE : XXL'  ]
        → SIZE is in col[2], values are clean

    Pattern B (pages 12,14,18) — camelot merged columns + split SIZE word:
        row: ['Seq', 'Entered Qty\nOrdered Qty', ''     ]  ← merged header
        row: ['1',   '119\n119',                 ''     ]  ← merged qty
        row: ['',    'S',                         'IZE : XXL']  ← SIZE split!
        → Need to: split \n values AND join 'S'+'IZE:XXL' without space
    """
    import re

    # ── Find header row ───────────────────────────────────────────────────────
    header_idx = None
    for idx in range(len(df)):
        if _is_line_level_header_row(df.iloc[idx].tolist()):
            header_idx = idx
            break

    if header_idx is None:
        return None

    # ── Build col_map, detect merged header (Pattern B) ──────────────────────
    raw_headers = [str(v).strip() for v in df.iloc[header_idx].tolist()]
    col_map = {}
    merged_qty_col = None  # col index where 'Entered Qty\nOrdered Qty' is merged

    for ci, h in enumerate(raw_headers):
        hl = h.lower()
        if hl == "seq":
            col_map[ci] = "Seq"
        elif "size" in hl:
            col_map[ci] = "Size"
        elif "entered" in hl and "ordered" in hl:
            # Pattern B: both headers merged into one cell with \n
            merged_qty_col = ci
            col_map[ci] = "MERGED_QTY"
        elif "entered" in hl:
            col_map[ci] = "Entered Qty"
        elif "ordered" in hl:
            col_map[ci] = "Ordered Qty"

    data_rows = df.iloc[header_idx + 1:].reset_index(drop=True)

    results = []
    pending = None

    for i in range(len(data_rows)):
        row   = data_rows.iloc[i]
        cells = [str(v).strip() for v in row.tolist()]

        first_cell = cells[0] if cells else ""

        # ── SIZE label detection ──────────────────────────────────────────────
        # Pattern A: SIZE is cleanly in one cell → " ".join hits it fine
        # Pattern B: SIZE is split as ['', 'S', 'IZE :     XXL']
        #            → must join WITHOUT space to reconstruct "SIZE : XXL"
        raw_concat = "".join(cells)          # no-space join catches Pattern B split
        is_size_row = (
            re.search(r'SIZE\s*:', raw_concat, re.I) is not None
            and not re.match(r'^\d', first_cell)
        )

        if is_size_row:
            m = re.search(r'SIZE\s*:\s*(\S+)', raw_concat, re.I)
            size_label = m.group(1).strip().upper() if m else raw_concat.strip()
            if pending is not None:
                pending["Size"] = size_label
                results.append(pending)
                pending = None
            continue


        # ── Skip non-numeric / noise rows ────────────────────────────────────
        if not re.match(r'^\d', first_cell):
            continue

        # Flush any pending that never got a SIZE (shouldn't happen, safety net)
        if pending is not None:
            results.append(pending)

        # ── Build record ──────────────────────────────────────────────────────
        record = {"Seq": "", "Size": "", "Entered Qty": "", "Ordered Qty": ""}

        for ci, name in col_map.items():
            if ci >= len(cells):
                continue
            val = cells[ci]

            if name == "MERGED_QTY":
                # Pattern B: '119\n119' → split by \n
                parts = [p.strip() for p in val.split("\n") if p.strip()]
                if len(parts) >= 2:
                    record["Entered Qty"] = parts[0].replace(",", "")
                    record["Ordered Qty"] = parts[1].replace(",", "")
                elif len(parts) == 1:
                    record["Entered Qty"] = parts[0].replace(",", "")
                    record["Ordered Qty"] = parts[0].replace(",", "")

            elif name in ("Entered Qty", "Ordered Qty"):
                # Pattern A: clean single value — but guard against \n just in case
                parts = [p.strip() for p in val.split("\n") if p.strip()]
                if len(parts) >= 2:
                    record["Entered Qty"] = parts[0].replace(",", "")
                    record["Ordered Qty"] = parts[1].replace(",", "")
                else:
                    record[name] = val.replace(",", "")

            elif name == "Size":
                if re.match(r'SIZE\s*:', val, re.I):
                    m_sz = re.search(r'SIZE\s*:\s*(\S+)', val, re.I)
                    record["Size"] = m_sz.group(1).strip().upper() if m_sz else val.strip().upper()

            else:
                record[name] = val

        # Fallback: ensure Seq is filled
        if not record["Seq"]:
            record["Seq"] = first_cell

        # ── Structure A: SIZE already in row → emit immediately ───────────────
        if record.get("Size") and re.match(r'SIZE\s*:', record["Size"], re.I):
            results.append(record)
            pending = None
        else:
            # Structure B: wait for following SIZE label row
            pending = record

    if pending is not None:
        results.append(pending)

    return results if results else None

def _is_real_header_row(row_values) -> bool:
    """Return True when a row contains ≥3 canonical PO column-header tokens."""
    joined = " ".join(str(v).strip().lower() for v in row_values if str(v).strip())
    HEADER_TOKENS = {
        "no.", "category", "code", "colour", "color",
        "size", "quantity", "u/p", "total", "delivery",
        "unit price", "amount",
    }
    return sum(1 for tok in HEADER_TOKENS if tok in joined) >= 3

# ── main function ─────────────────────────────────────────────────────────────
_LEFT_HEADER_TOKENS = {
    "size range", "size range:", "quantity", "quantity:",
    "size", "qty", "qty:",
    "批號/顔色", "批號/顏色", "批號", "顔色", "顏色",
    "color", "batch no.", "batch no",
}

def _table_has_left_side_headers(tbl: list) -> bool:
    """
    Return True if the table uses its first column as row-label headers
    (e.g. 'Size range:' / 'Quantity:' in COL_0), rather than being a
    normal data continuation table.
    """
    if not tbl or not isinstance(tbl[0], dict):
        return False
    first_col_key = list(tbl[0].keys())[0]
    first_col_values = [
        str(row.get(first_col_key, "")).strip().lower()
        for row in tbl
        if isinstance(row, dict)
    ]
    return any(v in _LEFT_HEADER_TOKENS for v in first_col_values)

def _merge_cross_page_continuation_tables(excel_tables_pagewise: dict) -> dict:
    if not excel_tables_pagewise:
        return excel_tables_pagewise

    def _page_num(key: str) -> int:
        m = re.search(r"\d+", key)
        return int(m.group()) if m else 0

    sorted_pages = sorted(excel_tables_pagewise.keys(), key=_page_num)
    result = {pg: list(tbls) for pg, tbls in excel_tables_pagewise.items()}

    for i in range(len(sorted_pages) - 1):
        current_page = sorted_pages[i]

        current_tables = result.get(current_page, [])
        if not current_tables:
            continue

        last_tbl = current_tables[-1]
        if (
            not isinstance(last_tbl, list) or not last_tbl
            or not isinstance(last_tbl[0], dict)
        ):
            continue

        curr_keys  = list(last_tbl[0].keys())
        last_ncols = len(curr_keys)

        # skip if this table uses left-side row headers (e.g. Size range / Quantity)
        if _table_has_left_side_headers(last_tbl):
            continue

        # Each Nike woven PDF page is a separate order — never merge across pages
        if _is_nike_woven_col_table(last_tbl):
            continue

        # ── Walk forward through subsequent pages, absorbing continuations ──
        for j in range(i + 1, len(sorted_pages)):
            next_page   = sorted_pages[j]
            next_tables = result.get(next_page, [])

            if not next_tables:
                continue

            first_next_tbl = next_tables[0]

            if (
                not isinstance(first_next_tbl, list) or not first_next_tbl
                or not isinstance(first_next_tbl[0], dict)
            ):
                break  # non-dict table — stop

            if len(first_next_tbl[0]) != last_ncols:
                break  # column count changed — stop

            # stop if the next table uses left-side row headers
            if _table_has_left_side_headers(first_next_tbl):
                break

            if _is_real_header_row(list(first_next_tbl[0].values())):
                break  # next page starts its own header — stop

            cont_keys = list(first_next_tbl[0].keys())

            merged_rows = []
            for row in first_next_tbl:
                if not isinstance(row, dict):
                    continue
                if _is_real_header_row(list(row.values())):
                    continue
                remapped = {
                    curr_keys[k]: row.get(cont_keys[k] if k < len(cont_keys) else curr_keys[k], "")
                    for k in range(len(curr_keys))
                }
                merged_rows.append(remapped)

            if merged_rows:
                last_tbl.extend(merged_rows)
                result[next_page] = next_tables[1:]
                print(
                    f"[CROSS-PAGE MERGE] Merged {len(merged_rows)} rows from "
                    f"{next_page}[0] into {current_page}[-1]"
                )
            # continue to next page — don't break

    return result

def _merge_fragment_tables_on_page(excel_tables_pagewise: dict) -> dict:
    out = {}

    for page, tables in excel_tables_pagewise.items():
        if not tables or len(tables) <= 1:
            out[page] = tables
            continue

        merged_tables = []
        last_header_by_width = {}

        for tbl in tables:
            if not tbl or not isinstance(tbl[0], dict):
                merged_tables.append(tbl)
                continue
            if (
                _is_col_layout_table(tbl)
                and len(tbl) <= 2
                and not _table_has_line_items(tbl)
                and "compulsory field" in " ".join(
                    str(v).lower()
                    for row in tbl
                    if isinstance(row, dict)
                    for v in row.values()
                )
            ):
                continue

            # Nike woven tables must stay separate — each is a standalone order
            if _is_nike_woven_col_table(tbl):
                merged_tables.append(list(tbl))
                continue

            # Laws Textile-style POs: two stacked tables share the same column
            # count but the second has its own Chinese header row in COL_0.
            # Treat it as a new independent table, not a continuation.
            if _table_has_left_side_headers(tbl):
                merged_tables.append(list(tbl))
                last_header_by_width[len(tbl[0])] = merged_tables[-1]
                continue

            ncols = len(tbl[0])
            curr_has_real_header = _is_real_header_row(list(tbl[0].keys()))

            if curr_has_real_header:
                merged_tables.append(list(tbl))
                last_header_by_width[ncols] = merged_tables[-1]
                continue

            previous_header_table = last_header_by_width.get(ncols)
            if previous_header_table:
                real_headers = list(previous_header_table[0].keys())
                tbl_headers = list(tbl[0].keys())
                for row in tbl:
                    if not isinstance(row, dict):
                        continue
                    if _is_real_header_row(list(row.values())):
                        continue
                    remapped = {
                        real_headers[i]: row.get(
                            tbl_headers[i] if i < len(tbl_headers) else real_headers[i], ""
                        )
                        for i in range(len(real_headers))
                    }
                    previous_header_table.append(remapped)
            else:
                merged_tables.append(list(tbl))

        out[page] = merged_tables

    return out

def _looks_like_order_header_values(row_values) -> bool:
    values = [str(v or "").strip() for v in row_values]
    non_empty = [value for value in values if value]
    if len(non_empty) < 5:
        return False

    joined = " ".join(non_empty)
    if re.search(r"[A-Z]{2}\d{6,}", joined, re.IGNORECASE):
        return False
    if re.search(r"\b\d{1,2}/\d{4}\b", joined):
        return False

    label_like = 0
    data_like = 0
    for value in non_empty:
        has_alpha = bool(re.search(r"[A-Za-z]", value))
        has_long_number = bool(re.search(r"\d{3,}", value))
        has_percent = "%" in value
        has_date = bool(re.search(r"\b\d{1,2}/\d{4}\b", value))
        has_item_code = bool(re.search(r"\bIM#|\b[A-Z]\.\d{3}", value, re.IGNORECASE))
        has_header_shape = (
            "\n" in value
            or "(" in value
            or "#" in value
            or len(re.findall(r"[A-Za-z]+", value)) <= 4
        )

        if has_alpha and not has_date and (has_header_shape or not (has_long_number or has_percent or has_item_code)):
            label_like += 1
        if has_long_number or has_percent or has_date or has_item_code:
            data_like += 1

    return (
        label_like >= 5
        and label_like >= max(5, int(len(non_empty) * 0.6))
        and data_like <= label_like
    )

def _looks_like_order_continuation_row(row_values) -> bool:
    values = [str(v or "").strip() for v in row_values]
    joined = " ".join(values).lower()
    if _looks_like_order_header_values(values):
        return False
    return (
        bool(values and re.search(r"[A-Z]{2}\d{6,}", values[0], re.IGNORECASE))
        and ("im#" in joined or "polyester" in joined or "cambodia" in joined)
        and any(re.fullmatch(r"\d+", value) for value in values[-3:])
    )

def _merge_split_col_order_tables_across_pages(tables_by_page: dict) -> dict:
    """
    Merge order-table continuations that survive the earlier cross-page pass.

    Some converted Excel pages split a wide Nike order table after extraction:
    page 1 keeps the header row under COL_* keys, while page 2 starts directly
    with data rows under fresh COL_* keys. Treat that first page-2 table as a
    headerless continuation when the column count and row shape match.
    """
    if not isinstance(tables_by_page, dict):
        return tables_by_page

    out = {
        page: (list(tables) if isinstance(tables, list) else tables)
        for page, tables in tables_by_page.items()
    }
    page_names = sorted(out.keys(), key=lambda p: _page_num(p) or 10**9)

    for idx in range(len(page_names) - 1):
        prev_page = page_names[idx]
        next_page = page_names[idx + 1]
        prev_tables = out.get(prev_page)
        next_tables = out.get(next_page)

        if not isinstance(prev_tables, list) or not isinstance(next_tables, list):
            continue
        if not prev_tables or not next_tables:
            continue

        prev_table = prev_tables[-1]
        next_table = next_tables[0]
        if (
            not isinstance(prev_table, list) or not prev_table
            or not isinstance(prev_table[0], dict)
            or not isinstance(next_table, list) or not next_table
            or not isinstance(next_table[0], dict)
        ):
            continue

        prev_keys = list(prev_table[0].keys())
        next_keys = list(next_table[0].keys())
        if len(prev_keys) != len(next_keys):
            continue
        if not all(re.match(r"^COL_\d+$", str(k), re.IGNORECASE) for k in prev_keys + next_keys):
            continue

        prev_header_idx = None
        for row_idx, row in enumerate(prev_table):
            if isinstance(row, dict) and _looks_like_order_header_values(row.values()):
                prev_header_idx = row_idx
                break
        if prev_header_idx is None:
            continue
        if not _looks_like_order_continuation_row(next_table[0].values()):
            continue

        merged_rows = []
        for row in next_table:
            if not isinstance(row, dict):
                continue
            row_values = [row.get(key, "") for key in next_keys]
            if _looks_like_order_header_values(row_values):
                continue
            remapped = {
                prev_keys[col_idx]: row.get(next_keys[col_idx], "")
                for col_idx in range(len(prev_keys))
            }
            merged_rows.append(remapped)

        if not merged_rows:
            continue

        prev_table.extend(merged_rows)
        out[next_page] = next_tables[1:]
        print(
            f"[COL ORDER CONTINUATION MERGE] Merged {len(merged_rows)} rows from "
            f"{next_page}[0] into {prev_page}[-1]"
        )

    return out

def _is_material_order_table(table) -> bool:
    if not isinstance(table, list) or len(table) < 2 or not isinstance(table[0], dict):
        return False

    keys_text = " ".join(str(k).lower() for k in table[0].keys())
    values_text = " ".join(str(v).lower() for v in table[0].values())
    header_text = f"{keys_text} {values_text}"

    return (
        "material content" in header_text
        and ("care set" in header_text or "coo" in header_text)
        and ("order quantity" in header_text or "quantity" in header_text)
    )


def _is_duplicate_material_fragment_table(table) -> bool:
    """
    Drop malformed one-row fragments from wide material order tables.

    In ENIJR/CNC-style forms, Camelot sometimes extracts the same order row
    twice: once correctly in the main COL_* table, and once as a tiny table
    whose dictionary keys are long product text and whose values are material
    fragments like "55% POLYESTER," / "23% SPANDEX,".
    """
    if not isinstance(table, list) or len(table) != 1 or not isinstance(table[0], dict):
        return False

    row = table[0]
    if len(row) > 5:
        return False

    keys_text = " ".join(str(k) for k in row.keys())
    values_text = " ".join(str(v) for v in row.values())
    joined = f"{keys_text} {values_text}"

    has_order_line_key = (
        ("IM#" in keys_text or "IM#" in joined)
        and re.search(r"\bDB\d{6,}", keys_text)
        and len(keys_text) > 80
    )
    material_fragments = len(re.findall(r"\b\d{1,3}%\s*[A-Za-z]", values_text))

    return has_order_line_key and material_fragments >= 2


def _drop_duplicate_material_fragment_tables(tables_by_page: dict) -> dict:
    if not isinstance(tables_by_page, dict):
        return tables_by_page

    out = {}
    for page, tables in tables_by_page.items():
        if not isinstance(tables, list):
            out[page] = tables
            continue

        has_main_material_table = any(_is_material_order_table(tbl) for tbl in tables)
        if not has_main_material_table:
            out[page] = tables
            continue

        out[page] = [
            tbl for tbl in tables
            if not _is_duplicate_material_fragment_table(tbl)
        ]

    return out

def _drop_empty_compulsory_col_tables(tables_by_page: dict) -> dict:
    if not isinstance(tables_by_page, dict):
        return tables_by_page

    out = {}
    for page, tables in tables_by_page.items():
        if not isinstance(tables, list):
            out[page] = tables
            continue

        kept = []
        for tbl in tables:
            if (
                isinstance(tbl, list)
                and tbl
                and _is_col_layout_table(tbl)
                and len(tbl) <= 2
                and not _table_has_line_items(tbl)
            ):
                joined = " ".join(
                    str(v).lower()
                    for row in tbl
                    if isinstance(row, dict)
                    for v in row.values()
                )
                if "compulsory field" in joined:
                    continue
            kept.append(tbl)
        out[page] = kept

    return out

def _is_zoom_form_layout_table(table) -> bool:
    """
    Detect the small metadata table that sits below some order matrices.

    Camelot usually extracts it as COL_0/COL_1, so generic COL_* cleanup can
    mistake it for a layout artifact. Keep the detection structural: a titled
    mini-table with multiple key/value-like rows, not a list of known fields.
    """
    if not isinstance(table, list) or not table or not isinstance(table[0], dict):
        return False

    rows = []
    for row in table:
        if not isinstance(row, dict):
            continue
        values = [_clean_cell_text(row.get(k, "")) for k in _sorted_col_keys(row)]
        values = [v for v in values if v]
        if values:
            rows.append(values)

    if not rows:
        return False

    # A real Zoom Form Layout block is a compact metadata table. Nike woven
    # order matrices can embed the same phrase inside the Fit Modifier cell;
    # those rows also contain item/style/size/quantity data and must stay as
    # order rows instead of being collapsed to Field/Value pairs.
    if any(len(values) >= 4 for values in rows):
        return False

    joined_rows = " ".join(" ".join(values).lower() for values in rows)
    if (
        "item code" in joined_rows
        and "season" in joined_rows
        and ("quantity" in joined_rows or "*size" in joined_rows or "garment style" in joined_rows)
    ):
        return False

    title_idx = next(
        (
            idx for idx, values in enumerate(rows)
            if any("zoom form layout" in value.lower() for value in values)
        ),
        None,
    )
    if title_idx is None:
        return False

    def _looks_like_meta_label(value):
        label = str(value or "").split(":", 1)[0].strip()
        if not label or len(label) > 80:
            return False
        return bool(re.search(r"[A-Za-z]", label)) and not re.fullmatch(r"[\d\s.,/-]+", label)

    meta_like_rows = 0
    for values in rows[title_idx + 1:]:
        field = values[0]
        value = values[1] if len(values) > 1 else ""
        if ":" in field and _looks_like_meta_label(field):
            meta_like_rows += 1
        elif value and _looks_like_meta_label(field):
            meta_like_rows += 1

    return meta_like_rows >= 2


def _normalize_zoom_form_layout_table(table):
    if not _is_zoom_form_layout_table(table):
        return table

    normalized = []
    for row in table:
        if not isinstance(row, dict):
            continue

        values = [_clean_cell_text(row.get(k, "")) for k in _sorted_col_keys(row)]
        values = [v for v in values if v]
        if not values:
            continue

        field = values[0]
        value = values[1] if len(values) > 1 else ""

        if ":" in field and not value:
            field, value = [part.strip() for part in field.split(":", 1)]

        normalized.append({"Field": field, "Value": value})

    return normalized or table


def _normalize_zoom_form_layout_tables(tables_by_page: dict) -> dict:
    if not isinstance(tables_by_page, dict):
        return tables_by_page

    out = {}
    for page, tables in tables_by_page.items():
        if not isinstance(tables, list):
            out[page] = tables
            continue
        out[page] = [_normalize_zoom_form_layout_table(tbl) for tbl in tables]
    return out

def _canonical_meta_label(label: str) -> str:
    raw = _clean_cell_text(label).strip(" :;|,/\\-")
    if not raw:
        return ""

    raw_lower = raw.lower()
    if raw_lower in key_map_lower:
        return key_map_lower[raw_lower]

    raw_compact = _compact_alnum(raw)
    if raw_compact:
        for alias_compact, canonical in KV_REPAIR_ALIAS_ENTRIES:
            if raw_compact == alias_compact:
                return canonical

    return raw

def _split_meta_label_prefix(label: str):
    raw = _clean_cell_text(label)
    compact, idx_map = _compact_alnum_with_index(raw)
    if not compact:
        return [], raw

    for alias_compact, canonical in KV_REPAIR_ALIAS_ENTRIES:
        if len(alias_compact) < 5:
            continue
        if not compact.endswith(alias_compact) or compact == alias_compact:
            continue

        suffix_start = len(compact) - len(alias_compact)
        if suffix_start >= len(idx_map):
            continue

        raw_suffix_start = idx_map[suffix_start]
        prefix = raw[:raw_suffix_start].strip(" :;|,/\\-")
        if not prefix:
            continue

        prefix_rows = []
        m_prefix = re.match(r"^(.+?)\s+([^:]+?#)$", prefix)
        if m_prefix:
            prefix_rows.append((
                _canonical_meta_label(m_prefix.group(2)),
                m_prefix.group(1).strip(),
            ))

        return prefix_rows, canonical

    return [], raw

def _split_generic_internal_meta_text(text: str):
    raw = _clean_cell_text(text)
    if not raw:
        return []

    rows = []

    # Split repeated inline KV fragments such as
    # "A: one B: two" without knowing the labels in advance.
    colon_matches = list(re.finditer(r"([A-Za-z][A-Za-z0-9_/#&().* -]{1,80}?)\s*:", raw))
    if colon_matches:
        prefix = raw[:colon_matches[0].start()].strip(" :;|,/\\-")

        for idx, match in enumerate(colon_matches):
            label_source = match.group(1)
            if idx == 0 and prefix:
                label_source = f"{prefix} {label_source}"
            prefix_rows, label_text = _split_meta_label_prefix(label_source)
            rows.extend(prefix_rows)
            label = _canonical_meta_label(label_text)
            value_start = match.end()
            value_end = colon_matches[idx + 1].start() if idx + 1 < len(colon_matches) else len(raw)
            value = raw[value_start:value_end].strip(" :;|,/\\-")
            if label:
                rows.append((label, value))

        return [(field, value) for field, value in rows if field]

    # Handles plain "value label#" rows generically.
    m = re.match(r"^(.+?)\s+([^:]+?#)$", raw)
    if m:
        return [(_canonical_meta_label(m.group(2)), m.group(1).strip())]

    # Preserve single-label metadata rows without template-specific checks.
    if not re.search(r"\d", raw) and len(raw.split()) <= 6:
        return [(_canonical_meta_label(raw), "")]

    return []

def _normalize_internal_meta_tables(tables_by_page: dict) -> dict:
    if not isinstance(tables_by_page, dict):
        return tables_by_page

    out = {}
    for page, tables in tables_by_page.items():
        if not isinstance(tables, list):
            out[page] = tables
            continue

        normalized_tables = []
        for table in tables:
            if not isinstance(table, list) or not table or not isinstance(table[0], dict):
                normalized_tables.append(table)
                continue

            meta_rows = []
            raw_row_count = 0
            for row in table:
                if not isinstance(row, dict):
                    continue
                values = [_clean_cell_text(v) for v in row.values()]
                non_empty = [v for v in values if v]
                if len(non_empty) < 2 or non_empty[0].upper() != "COL_0":
                    continue
                raw_row_count += 1
                for field, value in _split_generic_internal_meta_text(non_empty[1]):
                    meta_rows.append({"Field": field, "Value": value})

            if raw_row_count >= 3 and meta_rows:
                normalized_tables.append(meta_rows)
            else:
                normalized_tables.append(table)

        out[page] = normalized_tables

    return out

# PDF EXTRACTION (MAIL-FREE OUTPUT)
def _extract_invoice_impl(pdf_path: str):

    excel_tables_pagewise = {}
    tables_json = {}
    prev_headers = None
    full_text = {}
    coordinate_kv_by_page = {}
    page_wise_results = {}
    cleaned_tables_json = {}

    # STEP 1: Tables via Camelot
    
    try:
        # Try lattice FIRST (because this PDF has table borders)
        camelot_flavor = "lattice"
        camelot_tables = camelot.read_pdf(
            pdf_path,
            pages="all",
            flavor="lattice",
            line_scale=40,
            joint_tol=2,
            shift_text=["l","t"],
            split_text=False
        )

        # If lattice fails or finds nothing useful, fallback to stream
        if len(camelot_tables) == 0:
            camelot_flavor = "stream"
            camelot_tables = camelot.read_pdf(
                pdf_path,
                pages="all",
                flavor="stream",
                split_text=True
            )

        for table in camelot_tables:
            df = table.df
            page_no = int(table.parsing_report.get("page", table.page))
            _debug_raw_pdf_source(
                f"Camelot raw table | flavor={camelot_flavor} | page={page_no} | table={getattr(table, 'order', '?')} | shape={df.shape}",
                df,
            )

            if df.empty:
                continue

            # Clean raw DF before header detection
            clean_df = df.copy()
            clean_df = clean_df.dropna(how="all").reset_index(drop=True)

            # Keep all rows — only remove fully empty ones
            clean_df = clean_df.loc[
                ~(clean_df.apply(lambda row: all(str(cell).strip() == "" for cell in row), axis=1))
            ].reset_index(drop=True)

            if clean_df.empty:
                continue

            clean_df = split_merged_border_cells(clean_df)
            clean_df = _fix_camelot_spaced_merged_numbers(clean_df)

            # ─────────────────────────────────────
            # Detect header
            # ─────────────────────────────────────
            table_json, prev_headers = process_table(clean_df, prev_headers)

            page_key = f"page_{page_no}"

            generic_count = sum(str(col).strip().startswith("col_") for col in prev_headers) if prev_headers else 0

            if (
                prev_headers
                and generic_count >= len(prev_headers)
                and df.shape[0] <= 2
                and df.shape[1] <= 2
                and not any(len(str(cell).strip()) > 8 for cell in df.values.flatten())
            ):
                continue

            # ✅ NOW append
            if table_json:
                excel_tables_pagewise.setdefault(page_key, []).append(table_json)
            else:
                pass

    except Exception as e:
        pass

    # STEP 2: Fallback to pdfplumber
    camelot_pages = set(int(k.replace("page_", "")) for k in excel_tables_pagewise.keys())
    with pdfplumber.open(pdf_path) as _check_pdf:
        all_pages = set(range(1, len(_check_pdf.pages) + 1))
    missed_pages = all_pages - camelot_pages
    if not excel_tables_pagewise or missed_pages:
        

        with pdfplumber.open(pdf_path) as pdf:
            for page_number, page in enumerate(pdf.pages, start=1):
                if excel_tables_pagewise and page_number not in missed_pages:
                    continue

                tables = page.extract_tables()
                for t_idx, tbl in enumerate(tables):
                    _debug_raw_pdf_source(
                        f"pdfplumber raw fallback table | page={page_number} | table={t_idx + 1} | rows={len(tbl) if tbl else 0}",
                        tbl,
                    )
                    if not tbl:
                        continue

                    df = pd.DataFrame(tbl)

                    table_json, prev_headers = process_table(df, prev_headers)

                    page_key = f"page_{page_number}"

                    if table_json:
                        excel_tables_pagewise.setdefault(page_key, []).append(table_json)
                    else:
                        pass

    else:
        pass

    # STEP 3: Clean + Split Tables

    excel_tables_pagewise = _merge_cross_page_continuation_tables(excel_tables_pagewise)
    excel_tables_pagewise = _merge_fragment_tables_on_page(excel_tables_pagewise)  # ← ADD THIS
    excel_tables_pagewise = _merge_split_col_order_tables_across_pages(excel_tables_pagewise)
    excel_tables_pagewise = _drop_duplicate_material_fragment_tables(excel_tables_pagewise)

    for page, tables in excel_tables_pagewise.items():
        cleaned_page_tables = []
        _line_level_extracted = False 

        for t_idx, table in enumerate(tables):
            if not table:
                continue

            if isinstance(table, list) and isinstance(table[0], dict):

                # 🔥 Detect metadata-style table
                if all(len(row.keys()) == 1 for row in table):

                    rows = []
                    for row in table:
                        for k, v in row.items():
                            rows.append([k, v])

                    df = pd.DataFrame(rows)

                else:
                    df = pd.DataFrame.from_records(table)

                # ── GUARD: if this is already a merged PO item table, skip
                #    re-splitting — the header row would falsely trigger split ──
                _first_row_vals = df.iloc[0].tolist() if len(df) > 0 else []
                if _is_real_header_row(_first_row_vals):
                    for row_idx in range(len(df)):
                        for col_idx in range(len(df.columns) - 1):
                            val = str(df.iloc[row_idx, col_idx]).strip()
                            next_val = str(df.iloc[row_idx, col_idx + 1]).strip()
                            col0_val = str(df.iloc[row_idx, 0]).strip()
                            if col0_val.isdigit():
                                continue
                            # ── FIX: only join if next_val itself looks like a code fragment
                            #    (letter(s) followed by digits). Pure letters, pure digits, or
                            #    standalone tokens are left untouched — no header names hardcoded. ──
                            if not re.match(r'^[A-Za-z]+\d+', next_val):
                                continue
                            # ── END FIX ──
                            if (
                                len(val) == 1
                                and val.isalpha()
                                and re.match(r'^[A-Za-z0-9]\d+', next_val)
                            ):
                                df.iloc[row_idx, col_idx] = val + next_val
                                df.iloc[row_idx, col_idx + 1] = ""
                    chunk_json = table_to_json(df)
                    if chunk_json:
                        cleaned_page_tables.append(chunk_json)
                    continue
                # ── END GUARD ──

            for row_idx in range(len(df)):
                for col_idx in range(len(df.columns) - 1):
                    val = str(df.iloc[row_idx, col_idx]).strip()
                    next_val = str(df.iloc[row_idx, col_idx + 1]).strip()
                    col0_val = str(df.iloc[row_idx, 0]).strip()
                    if col0_val.isdigit():
                        continue
                    # ── FIX: only join if next_val itself looks like a code fragment
                    #    (letter(s) followed by digits). Pure letters, pure digits, or
                    #    standalone tokens are left untouched — no header names hardcoded. ──
                    if not re.match(r'^[A-Za-z]+\d+', next_val):
                        continue
                    # ── END FIX ──
                    if (
                        len(val) == 1
                        and val.isalpha()
                        and re.match(r'^[A-Za-z0-9]\d+', next_val)
                    ):
                        df.iloc[row_idx, col_idx] = val + next_val
                        df.iloc[row_idx, col_idx + 1] = ""

            # # ── LINE LEVEL SUMMARY detection (by header row, not page number) ──
            # line_level = _extract_line_level_table(df)
            # if line_level is not None:
            #     cleaned_page_tables.append(line_level)
            #     continue
            # # ── END LINE LEVEL SUMMARY ──

            # ── LINE LEVEL SUMMARY detection ──
            line_level = _extract_line_level_table(df)
            if line_level is not None:
                cleaned_page_tables.append(line_level)
                _line_level_extracted = True
                continue
            # ── END LINE LEVEL SUMMARY ──

            # Detect single-column size breakdown table (e.g. "S 440 / M 1295 / Total Qty: 3325")
            size_breakdown = parse_size_breakdown_col(df)
            if size_breakdown:
                cleaned_page_tables.append(size_breakdown)
                continue

            # 1. Remove top mostly-null rows
            drop_until = 0

            for idx in range(len(df)):
                row = df.iloc[idx]
                non_empty = sum(bool(str(v).strip()) for v in row)
                if non_empty == 0:
                    drop_until = idx + 1
                else:
                    break

            if drop_until > 0:
                df = df.iloc[drop_until:].reset_index(drop=True)

            if df.empty:
                continue

            # 2. Detect header rows

            header_indices = []

            for idx in range(len(df)):

                row_values = df.iloc[idx].tolist()
                row_text = " ".join(str(v) for v in row_values if str(v).strip())
                row_lower = row_text.lower()

                non_empty = sum(bool(str(v).strip()) for v in row_values)

                # Must have at least 3 meaningful cells
                if non_empty < 3:
                    continue

                # Must not look like product row (reject long numeric codes or dates)
                if re.search(r'\b\d{6,}\b', row_lower):
                    continue
                if re.search(r'\d{2}/\d{2}/\d{4}', row_lower):
                    continue

                # HEADER SIGNALS
                header_signals = [
                    "*", "#",
                    "permit", "content", "category",
                    "product", "bulk", "season",
                    "quantity", "style", "coo",
                    "rn", "ca",
                    "leadtime", "lead time",         
                    "minimum order", "minimum",      
                    "charges", "moq",               
                    "ex-factory", "ex factory",      
                    "pricing",                       
                    "working days",                  
                ]
                tokens = re.findall(r'\b\w+\b', row_lower)

                if any(sig in tokens for sig in header_signals):
                    header_indices.append(idx)

            if not header_indices:

                chunk_json = table_to_json(df)

                if chunk_json:
                    cleaned_page_tables.append(chunk_json)

                continue

            header_indices = sorted(set(header_indices))
            header_indices.append(len(df))

            # ── FIX: capture rows before the first detected header index ──
            if header_indices[0] > 0:
                pre_chunk = df.iloc[0:header_indices[0]].copy()
                if len(pre_chunk) > 0:
                    # Check if pre_chunk is a "Size range:" row paired with a "Quantity:" row
                    # in the immediately following split chunk — keep them as ONE table
                    pre_first_cell = str(pre_chunk.iloc[0, 0]).strip().lower()
                    first_split_chunk = df.iloc[header_indices[0]:header_indices[1]].copy()
                    first_split_cell = str(first_split_chunk.iloc[0, 0]).strip().lower() if len(first_split_chunk) > 0 else ""
                    
                    if 'size range' in pre_first_cell and 'quantity' in first_split_cell:
                        # Merge both into a single table and skip the first split chunk in the loop
                        merged = pd.concat([pre_chunk, first_split_chunk], ignore_index=True)
                        merged_json = table_to_json(merged)
                        if merged_json:
                            cleaned_page_tables.append(merged_json)
                        header_indices = header_indices[1:]  # skip the first split chunk
                    else:
                        pre_chunk_json = table_to_json(pre_chunk)
                        if pre_chunk_json:
                            cleaned_page_tables.append(pre_chunk_json)
            # ── END FIX ──

            # 3. Split table on header positions
            for i in range(len(header_indices) - 1):

                start = header_indices[i]
                end = header_indices[i + 1]
                chunk = df.iloc[start:end].copy()


                if len(chunk) == 0:
                    continue

                chunk_json, _ = process_table(chunk, None)

                if chunk_json:
                    cleaned_page_tables.append(chunk_json)
                else:
                    pass

        if cleaned_page_tables:
            tables_json[page] = cleaned_page_tables

    # STEP 4: Extract text + KV pairs via pdfplumber

    with pdfplumber.open(pdf_path) as pdf:
        for page_number, page in enumerate(pdf.pages, start=1):
            text = page.extract_text()
            positioned_lines = []
            if text and _is_order_creation_form_text(text):
                positioned_lines = _extract_positioned_text_lines(page)
                text = "\n".join(positioned_lines)
            _debug_raw_pdf_source(
                f"pdfplumber raw text | page={page_number}",
                text,
            )
            print(f"Extracted text for page {page_number}:\n{text}\n{'-'*40}")
            recovered_coordinate_kv = _extract_nike_equipment_header_kv_from_page(page)
            if recovered_coordinate_kv:
                coordinate_kv_by_page[f"page_{page_number}"] = recovered_coordinate_kv

            if text:
                if positioned_lines:
                    raw_lines = positioned_lines
                else:
                    raw_lines = [line.strip() for line in text.split("\n") if line.strip()]
                raw_lines = [
                    ln.replace('：', ':').replace('＊', '*').replace('＃', '#')
                    for ln in raw_lines
                ]
                lines = [ln for ln in raw_lines if not is_noise_line(ln)]
                #used for nike compare 7xl item code
                # ── JOIN: continuation lines starting with _ belong to previous line ──
                joined_lines = []
                for ln in lines:
                    if (
                        joined_lines
                        and re.match(r'^_[A-Za-z0-9]', ln)
                        and ":" not in ln
                    ):
                        joined_lines[-1] = joined_lines[-1] + " " + ln
                    else:
                        joined_lines.append(ln)
                lines = joined_lines
                # ── END JOIN ──

                page_kv = {f"line_{i+1}": line for i, line in enumerate(lines)}
                full_text[f"page_{page_number}"] = page_kv
            else:
                pass

    # STEP 5: Group sections by headings
    grouped_sections_list = group_by_headings(pdf_path, headings, key_map)

    # ── AD REPORT KV GUARDS ────────────────────────────────────

    _AD_SECTION_KEYS_LOWER = frozenset({
        "layout details", "design details",
        "order level summary", "line level summary",
        "ordered quantity", "web confirmation no",
        "goes order line", "order type", "ordered item",
        "field name", "default value",
        "seq", "entered qty",  "ordered qty", 
    })

    # Concatenated AD table column rows — pdfplumber merges these into one line
    _AD_CONCAT_SKIP_RE = re.compile(
        r'^(?:'
        r'Default\s*Value\S'                             # "Default Value3360BT−DAMASK…"
        r'|Code\s*[A-Z0-9]{3,}'                          # "Code6293…" / "CodeSU26…"
        r'|Level\s*(?:ORDER|LINE)'                       # "LevelORDERORDERORDER…"
        r'|Description\s*(?:Season|Garment|Perf|FIT)'    # "DescriptionSeason Code…"
        r'|_MATRIX'                                      # "_MATRIX_NIONALIONALN"
        r'|IONAL(?:N|Y)?$'                               # "IONALIONALN" tail fragments
        r'|(?:\d+\s*)?PYT\s+URG\s*IM#'                  # "107583PYT URGIM#725017"
        r'|_(?:MATRIX|OPTIONAL|INSEAM)'   # catches "_OPTIONAL REGULAR", "_MATRIX_N..."
        r'|[A-Z]{2}\d{6,}[A-Z]?$'                       # "WA105383A" standalone ref codes
        r')',
        re.IGNORECASE,
    )

    # All trailing AD-report metadata that bleeds onto value lines
    _TRAILING_AD_NOISE_RE = re.compile(
        r'\s+(?:'
        r'|Artwork\s+Hold\b'                             # "Artwork Hold"
        r'|Texas\s+Xref\s+No\b.*'                        # "Texas Xref No WA105383A"
        r'|DoubleKey\s+Required\b.*'                     # "DoubleKey Required N"
        r'|Customer\s+Service\s+Rep\b.*'                 # "Customer Service Rep CYNTHIACHEN"
        r'|Production\s+Method\b.*'                      # "Production Method Woven − Broad Loom"
        r'|Planner\s+Code\b.*'                           # "Planner Code PYWMA900"
        r'|Entry\s+(?:Type|Status)\b.*'                  # "Entry Type INITIAL" / "Entry Status COMPLETE"
        r'|(?:PYT\s+)?URG\s*IM#\s*\d+'                  # "PYT URGIM#725017"
        r'|Line\s+Number\b.*'                            # "Line Number 4"
        r'|WA\d{6,}[A-Z]?\b'                             # "WA105383A" inline ref
        r'|(?:GOES\s+)?Order\s+Line\b.*'                 # "GOES Order Line 4"
        r'|Web\s+Confirmation\s+No\b.*'                  # "Web Confirmation No"
        r')',
        re.IGNORECASE | re.DOTALL,
    )
    _AD_GARBAGE_VALUE_RE = re.compile(
        r'(?:'
        r'\b(?:ORDER|LINE)\b.*\b(?:ORDER|LINE)\b'
        r'|BT\s*[-−]\s*DAMASK'
        r'|LP\d{4,}'
        r'|LY\d{4,}'
        r'|CENTRE\s+FOLD\s+LOOP'
        r'|HALFSEP'
        r'|\bCOO\s*1?\b.*\bCOO\b'
        r'|_OPTIONAL'
        r'|_MATRIX'
        r'|^#\s*ORDER$'
        r'|^ORDER$'
        r'|OPTIONAL\s*\d+\s*(?:DESCRIPTION|FIT)'  # ← \s* catches no-space
        r'|code\s*\d+\s*sea'          # ← NEW: catches "code62sea" / "code 62 sea"
        r'|\d+\s*garment'             # ← NEW: catches "9garment" / "9 garment"
        r'|MADE\s*IN\s*THAILAND'      # ← NEW: catches "OFORIGINMADEINTHAILAND" tail
        r'|^\d{1,4}\s+[a-z]{2,9}$'   # requires space so item codes like 007WEGLBA (no space) are not filtered
        r'|^[a-z]{2,9}\s+\d{1,4}$'          # reverse of above
        r')',
        re.IGNORECASE | re.MULTILINE,
    )

    # ── END AD REPORT KV GUARDS ───────────────────────────────
    # ── AD Variable Data Capture Report marker (needed in STEP 6) ──
    _ad_marker = any(
        "AD Variable Data Capture Report" in str(line)
        for page_lines in full_text.values()
        for line in page_lines.values()
    )

    # STEP 6: Key-Value parsing per page
    for page, lines in full_text.items():

        detected = list(coordinate_kv_by_page.get(page, []))
        page_tables = tables_json.get(page, [])

        line_items = list(lines.values())

        # ── Pre-expand: split lines that contain multiple Chinese KV pairs ──
        expanded = []
        for _ln in line_items:
            expanded.extend(split_chinese_mixed_line(_ln))
        line_items = expanded
        # ── End pre-expand ──

        # ── Deduplicate consecutive repeated lines ──
        deduped = []
        for _ln in line_items:
            if not deduped or _ln != deduped[-1]:
                deduped.append(_ln)
        line_items = deduped
        # ── END dedup ──

        i = 0

        while i < len(line_items):
            line = line_items[i].strip()

            # ── AD Report: skip concatenated table lines ──
            if _AD_CONCAT_SKIP_RE.match(line):
                i += 1
                continue

            # ── AD REPORT: multi-column space-separated header lines ──
            if _ad_marker:
                ad_pairs = parse_ad_header_line(line)
                if ad_pairs:
                    for pair in ad_pairs:
                        for k, v in pair.items():
                            if _AD_GARBAGE_VALUE_RE.search(v):
                                continue
                            v = _TRAILING_AD_NOISE_RE.sub('', v).strip()
                            if v and len(v) > 0:
                                detected.append({k: v})
                    i += 1
                    continue
            # ── END AD REPORT multi-column ──

            # ── TOTAL FIX: standalone pure number → Total Order Quantity ──
            if re.match(r'^\d[\d,]*$', line) and len(re.sub(r',', '', line)) >= 3:
                already_set = any('Total Order Quantity' in d for d in detected)
                if not already_set:
                    detected.append({'Total Order Quantity': line.replace(',', '')})
                i += 1
                continue
            # ── END TOTAL FIX ──
            
            # ─── FIX 1: Inline Table Detection ───
            # ─── GENERIC 2-ROW MINI TABLE DETECTION ───
            # ─── SMART 2-ROW MINI TABLE DETECTION ───
            if ":" not in line and i + 1 < len(line_items):

                next_line = line_items[i + 1].strip()

                # Header must contain structural separator
                if (
                    "/" in line
                    and not (
                        re.search(r"\b[A-Z]{1,4}\d{6,}", line)
                        and "IM#" in line
                        and re.search(r"\b\d{1,3}%\s*[A-Za-z]", next_line)
                    )
                ):

                    # Split header by "/"
                    header_cols = [c.strip() for c in line.split("/") if c.strip()]

                    # Data row must contain numeric signal
                    if any(ch.isdigit() for ch in next_line):

                        # Split data row at numeric boundary
                        data_cols = re.split(r'\s+(?=\d|US\$|\$|€|£)', next_line)

                        data_cols = [c.strip() for c in data_cols if c.strip()]

                        if len(header_cols) == len(data_cols):

                            mini_table = []
                            row_dict = {}

                            for idx2, col in enumerate(header_cols):
                                row_dict[col] = data_cols[idx2]

                            mini_table.append(row_dict)

                            page_tables = tables_json.setdefault(page, [])
                            page_tables.append(mini_table)

                            i += 2
                            continue
            # ─── END SMART MINI TABLE ───
            # ─── END GENERIC MINI TABLE DETECTION ───
            # ─── END FIX 1 ───

            # ─── FIX 2: Inline multi-key split (de-overlapped) ───
            line_lower = line.lower()
            raw_hits = []
            for k in key_map_lower.keys():
                raw_hits.extend(_find_key_occurrences(line_lower, k))

            raw_hits_sorted = sorted(raw_hits, key=lambda x: (x[0], -(x[1] - x[0])))
            key_hits = []
            for start, end, k in raw_hits_sorted:
                if not any(ks <= start and ke >= end and kk != k for ks, ke, kk in key_hits):
                    key_hits.append((start, end, k))
            key_hits = [(start, k) for start, end, k in key_hits]
            # ─── END FIX 2 ───

            colon_pos = line.find(":")

            if len(key_hits) > 1 and colon_pos != -1:

                if len(key_hits) > 1 and colon_pos == -1:
                    key_hits.sort()
                    segments = []

                    for idx in range(len(key_hits)):
                        start = key_hits[idx][0]
                        end = key_hits[idx + 1][0] if idx + 1 < len(key_hits) else len(line)
                        seg = line[start:end].strip()
                        if seg and seg != line:
                            segments.append(seg)

                    if segments:
                        line_items = line_items[:i] + segments + line_items[i+1:]
                        continue

                keys_before_colon = [p for p, k in key_hits if p < colon_pos]

                if len(keys_before_colon) > 1:
                    key_hits.sort()
                    segments = []

                    for idx in range(len(key_hits)):
                        start = key_hits[idx][0]
                        end = key_hits[idx + 1][0] if idx + 1 < len(key_hits) else len(line)
                        seg = line[start:end].strip()

                        if seg and seg != line:
                            segments.append(seg)

                    # 🚀 HARD FIX: If last segment contains "see order form" → allow split once but prevent re-split loop
                    if segments:
                        last_seg_lower = segments[-1].lower()

                        if "see order form" in last_seg_lower:
                            # replace line with segments and move pointer forward
                            line_items = line_items[:i] + segments + line_items[i+1:]
                            i += 1
                            continue

                        # normal behavior
                        line_items = line_items[:i] + segments + line_items[i+1:]
                        continue
            # ─── FIX 2b: Split embedded keys that appear AFTER the colon ───
            # Handles: "Fax #: 84-61-393-6072 A/C No: Will advise later"
            # → ["Fax #: 84-61-393-6072", "A/C No: Will advise later"]
            if ":" in line and colon_pos != -1:
                first_colon = colon_pos
                after_value = line[first_colon + 1:]
                after_value_lower = after_value.lower()

                # Find the earliest known key in the value portion
                earliest_pos = None
                earliest_key_len = 0
                for k in sorted(key_map_lower.keys(), key=len, reverse=True):
                    if len(k) < 4:
                        continue
                    idx_in_value = after_value_lower.find(k)
                    if idx_in_value <= 0:
                        continue
                    # Must be preceded by a space (not mid-word)
                    if after_value_lower[idx_in_value - 1] not in (' ', '\t'):
                        continue
                    abs_pos = first_colon + 1 + idx_in_value
                    if earliest_pos is None or abs_pos < earliest_pos:
                        earliest_pos = abs_pos
                        earliest_key_len = len(k)

                if earliest_pos is not None:
                    seg1 = line[:earliest_pos].strip()
                    seg2 = line[earliest_pos:].strip()
                    if seg1 and seg2:
                        line_items = line_items[:i] + [seg1, seg2] + line_items[i + 1:]
                        continue  # re-process seg1 in next iteration
            # ─── END FIX 2b ───
            # CASE 1: Colon KV lines
            if ":" in line:
                print(f"Processing line with colon: {line}")
                rest = line
                matches = pair_pattern.findall(rest)

                if matches:
                    for raw_key, raw_value in matches:

                        key_part = raw_key.strip()
                        value = raw_value.strip()

                        # Strip leading asterisk/bullet from key_part before matching
                        key_part_normalized = re.sub(r'^\*\s*', '', key_part).strip()
                        words = key_part_normalized.split()
                        last_3_words = [
                            " ".join(words[j:])
                            for j in range(max(0, len(words) - 3), len(words))
                        ]
                        if words and words[0].lower() in key_map_lower:
                            last_3_words.append(words[0])
                        normalized_candidates = []
                        for cand in last_3_words:
                            normalized_candidates.append(cand)
                            collapsed = re.sub(r'\s+#', '#', cand)
                            if collapsed != cand:
                                normalized_candidates.append(collapsed)
                        last_3_words = normalized_candidates

                        found_key = None
                        for candidate in last_3_words:
                            if candidate.lower() in key_map_lower:
                                found_key = key_map_lower[candidate.lower()]
                                break

                        raw_proper = found_key if found_key else key_part
                        print(f"Extracted raw key: '{raw_proper}' from line: '{line}'")
                        proper_key = translate_chinese_key(raw_proper)

                        if found_key and not value and words:
                            matched_word = words[0]
                            remainder = key_part_normalized[len(matched_word):].strip().lstrip(":").strip()
                            remainder = re.sub(
                                r'\s+(Order\s+for|if\s+required.*)', '', remainder, flags=re.IGNORECASE
                            ).strip()
                            if remainder:
                                value = remainder

                        # ── Block AD section headers from being captured as KV keys ──
                        if proper_key.lower() in _AD_SECTION_KEYS_LOWER:
                            continue
                        # ── END block ──

                        if _AD_GARBAGE_VALUE_RE.search(value):
                            value = ""
                            break

                        if not re.match(r'^MADE\s+IN\b', value, re.I):
                            value = re.split(
                                r'\b(FABRIQUE\s+(EN|AU)|MADE\s+IN)\b',
                                value,
                                flags=re.I
                            )[0].strip()

                        value = trim_value_at_zh_boundary(value)
                        value = _strip_hidden_country_tail(proper_key, value)

                        # ── Trim trailing AD report noise from value ──
                        value = _TRAILING_AD_NOISE_RE.sub('', value).strip()
                        # ── END trim ──

                        # ── VALUE CONTINUATION: append next line if it looks like a suffix ──
                        # _cont_idx = i + 1
                        # while _cont_idx < len(line_items):
                        #     next_ln = line_items[_cont_idx].strip()
                        #     _is_known_key = any(
                        #         next_ln.lower().startswith(k)
                        #         for k in key_map_lower
                        #         if len(k) >= 4
                        #     )
                        #     _has_colon = ":" in next_ln
                        #     _looks_like_continuation = bool(
                        #         re.match(r"^[A-Za-z0-9_#\-/.,&'%() ]+$", next_ln)   # ← allow spaces, dots, commas
                        #     ) and len(next_ln) >= 3 and ":" not in next_ln

                        # ── VALUE CONTINUATION: append next line if it looks like a suffix ──
                        _cont_idx = i + 1
                        while _cont_idx < len(line_items):
                            next_ln = line_items[_cont_idx].strip()
                            _is_known_key = any(
                                next_ln.lower().startswith(k)
                                for k in key_map_lower
                                if len(k) >= 4
                            )
                            _has_colon = ":" in next_ln
                            _looks_like_continuation = bool(
                                re.match(r"^[A-Za-z0-9_#\-/.,&'%() ]+$", next_ln)   # ← allow spaces, dots, commas
                            ) and len(next_ln) >= 3 and ":" not in next_ln

                            _looks_like_company_name = bool(re.match(r'^[A-Z][a-z].*[A-Z][a-z]', next_ln))
                            if _looks_like_company_name:
                                break

                            if not _has_colon and not _is_known_key and _looks_like_continuation:
                                value = (value.strip() + " " + next_ln).strip()
                                _cont_idx += 1
                            else:
                                break

                        i = _cont_idx - 1
                        # ── EMPTY-VALUE MULTI-LINE LOOKAHEAD ──
                        if not value:
                            _look_idx = i + 1
                            _look_limit = min(i + 6, len(line_items))
                            while _look_idx < _look_limit:
                                _look_ln = line_items[_look_idx].strip()
                                if not _look_ln or re.match(r'^[-–—]+$', _look_ln):
                                    _look_idx += 1
                                    continue
                                if ":" in _look_ln:
                                    _before_colon = _look_ln.split(":", 1)[0].strip().lower()
                                    _is_other_kv = any(
                                        _before_colon.endswith(k)
                                        for k in key_map_lower
                                        if len(k) >= 3
                                    )
                                    if _is_other_kv:
                                        _look_idx += 1
                                        continue
                                    # Not a known key — treat as fibre sub-field (e.g. "body:Face/Back:100% Cotton")
                                    # Collect this and subsequent sub-field lines
                                    _fibre_parts = [_look_ln]
                                    _sub_idx = _look_idx + 1
                                    _FIBRE_STOP_WORDS = {
                                        "qty", "quantity", "note", "notes", "remark", "remarks",
                                        "instruction", "instructions",
                                    }
                                    while _sub_idx < _look_limit:
                                        _sub_ln = line_items[_sub_idx].strip()
                                        if not _sub_ln or re.match(r'^[-–—]+$', _sub_ln):
                                            _sub_idx += 1
                                            continue
                                        _sub_before = _sub_ln.split(":", 1)[0].strip().lower() if ":" in _sub_ln else ""
                                        if _sub_before in _FIBRE_STOP_WORDS:
                                            break
                                        _sub_is_known_kv = any(
                                            _sub_before.endswith(k)
                                            for k in key_map_lower
                                            if len(k) >= 3
                                        ) if _sub_before else False
                                        if _sub_is_known_kv:
                                            break
                                        _sub_looks_like_value = bool(
                                            re.match(r"^[A-Za-z0-9%\-/.,&'(): ]+$", _sub_ln)
                                        ) and len(_sub_ln) >= 2
                                        if not _sub_looks_like_value:
                                            break
                                        _fibre_parts.append(_sub_ln)
                                        _sub_idx += 1
                                    value = " ".join(_fibre_parts)
                                    i = _sub_idx - 1
                                    break
                                _looks_like_value = bool(
                                    re.match(r"^[A-Za-z0-9%\-/.,&'() ]+$", _look_ln)
                                ) and len(_look_ln) >= 2
                                if _looks_like_value:
                                    value = _look_ln
                                    i = _look_idx
                                    _look_idx += 1
                                    # Keep collecting further continuation lines
                                    while _look_idx < _look_limit:
                                        _cont_ln = line_items[_look_idx].strip()
                                        if not _cont_ln or re.match(r'^[-–—]+$', _cont_ln):
                                            _look_idx += 1
                                            continue
                                        # Stop if it's a known KV key
                                        if ":" in _cont_ln:
                                            _cont_before = _cont_ln.split(":", 1)[0].strip().lower()
                                            if any(_cont_before.endswith(k) for k in key_map_lower if len(k) >= 3):
                                                break
                                        _cont_looks_like_value = bool(
                                            re.match(r"^[A-Za-z0-9%\-/.,&'() ]+$", _cont_ln)
                                        ) and len(_cont_ln) >= 2
                                        if not _cont_looks_like_value:
                                            break
                                        value = value + " " + _cont_ln
                                        i = _look_idx
                                        _look_idx += 1
                                    break
                                break
                        # ── END EMPTY-VALUE MULTI-LINE LOOKAHEAD ──
                        # ── END VALUE CONTINUATION ──

                        # ─── Embedded key trimming loop ───
                        _pending_rn = None
                        loop_count = 0
                        while True:
                            loop_count += 1

                            match_star = re.search(r"\*{3,}", value)
                            if match_star:
                                value = value[:match_star.start()].strip(" :")
                                break

                            value_lower = value.lower()

                            # ── RN/CA FIX: strip leading text-only parenthetical annotation ──
                            value = re.sub(r'^\([^)0-9]*\)\s*', '', value)
                            value_lower = value.lower()
                            # ── END RN/CA FIX ──

                            # ── PROGRAM/RN# FIX ──
                            _rn_m = re.search(r'\bRN#\s*\d+', value, re.IGNORECASE)
                            if _rn_m:
                                _rn_val = value[_rn_m.start():].strip()
                                value = re.sub(r'\s*\([^)]*\)\s*$', '', value[:_rn_m.start()]).strip()
                                value_lower = value.lower()
                                _pending_rn = _rn_val
                            # ── END PROGRAM/RN# FIX ──

                            if value_lower.startswith("see order form"):
                                break
                            PROTECTED_VALUE_KEYS = {
                                "fob confirm date", "inco term", "ref. number",
                                "revision", "date of purchase", "your order number",
                            }
                            if proper_key.lower() in PROTECTED_VALUE_KEYS:
                                break

                            positions = {}
                            sorted_keys = sorted(key_map_lower.keys(), key=len, reverse=True)

                            for k_lower in sorted_keys:
                                if len(k_lower) <= 3:
                                    occurrences = _find_key_occurrences(value_lower, k_lower)
                                    if occurrences:
                                        positions[k_lower] = occurrences[0][0]
                                else:
                                    pos = value_lower.find(k_lower)
                                    if pos != -1:
                                        positions[k_lower] = pos

                            if not positions:
                                break

                            min_pos = min(positions.values())
                            candidates_at_min = [k for k, p in positions.items() if p == min_pos]
                            first_k_lower = max(candidates_at_min, key=len)
                            cut_pos = positions[first_k_lower]
                            next_key = key_map_lower[first_k_lower]
                            current_val = value[:cut_pos].strip(" :")

                            if len(current_val) > 2:
                                detected.append({proper_key: current_val})

                            remainder = value[cut_pos:].lstrip()

                            if remainder.lower().startswith(first_k_lower):
                                remainder = remainder[len(first_k_lower):].lstrip(" :")

                            if not remainder:
                                value = ""
                                break

                            proper_key = next_key
                            value = remainder

                        # ── PROGRAM/RN# FIX: append pending RN/CA value ──
                        if _pending_rn:
                            detected.append({'RN/CA': _pending_rn})
                        # ── END PROGRAM/RN# FIX ──

                        if value and len(value) > 2:
                            # ── EXCEL TOTAL FIX ──
                            # In CASE 1 colon block, where quantity_pcs is detected:
                            if proper_key == "quantity_pcs":
                                _raw_nums = re.findall(r'\d+', value.replace(",", ""))  # ← add .replace(",", "")
                                if len(_raw_nums) > 1:
                                    detected.append({"Ordered Quantity": str(sum(int(n) for n in _raw_nums))})
                            # ── END EXCEL TOTAL FIX ──
                            value = normalize_value(proper_key, value)
                            detected.append({proper_key: value})
                            # ── END EXCEL TOTAL FIX ──

            # CASE 2: No colon, but key exists
            else:
                print(f"Processing line without colon: {line}")
                line_lower = line.lower()
                if _looks_like_three_column_header(line):
                    i += 1
                    continue

                for key_lower, proper_key in sorted(key_map_lower.items(), key=lambda x: -len(x[0])):   # ← longer keys matched first

                    # ── SBU SPECIAL: allows no-colon match (e.g. "SBU Playwear" in ML sheets) ──
                    if key_lower == 'sbu':
                        sbu_m = re.search(r'(?<![A-Za-z0-9])sbu(?![A-Za-z0-9])\s+(\S.*)', line_lower)
                        if sbu_m:
                            value = line[sbu_m.start(1):].strip()
                            if value and len(value) > 2:
                                value = normalize_value(proper_key, value)
                                detected.append({proper_key: value})
                        continue  # always continue — SBU handled here exclusively
                    # ── END SBU SPECIAL ──

                    # if key_lower in line_lower:
                    # STRICT short-key matching
                    if len(key_lower) <= 3:
                        # pattern = rf'(?<![A-Za-z]){re.escape(key_lower)}\s*:'
                        pattern = rf'(?<![A-Za-z0-9]){re.escape(key_lower)}(?![A-Za-z0-9])\s*:'
                        if not re.search(pattern, line_lower):
                            continue
                    else:
                        if key_lower not in line_lower:
                            continue

                        pos = line_lower.find(key_lower)

                        # ── Guard: "address 2" must not match "Address 27..." (digit follows) ──
                        if key_lower == "address 2":
                            char_after = line_lower[pos + len(key_lower):pos + len(key_lower) + 1]
                            if char_after.isdigit():
                                continue
                        # ── END Guard ──

                        # ADD THIS BLOCK:
                        def _longer_is_real_match(longer, line_lower):
                            lpos = line_lower.find(longer)
                            if lpos == -1:
                                return False
                            char_after = line_lower[lpos + len(longer):lpos + len(longer) + 1]
                            if longer == "address 2" and char_after.isdigit():
                                return False
                            return True

                        is_substring_match = any(
                            longer != key_lower
                            and len(longer) > len(key_lower)
                            and longer in line_lower
                            and _longer_is_real_match(longer, line_lower)
                            and line_lower.find(longer) <= pos < line_lower.find(longer) + len(longer)
                            for longer in key_map_lower.keys()
                        )

                        if is_substring_match:
                            continue

                        # ─── FIX 3: Prose-line guard ───
                        PROSE_ONLY_KEYS = {"total", "style", "team", "date"}
                        if (
                            len(line) > 60
                            and pos > 10
                            and not line[:pos].rstrip().endswith((":", "#", "-"))
                        ):
                            continue
                        if key_lower in PROSE_ONLY_KEYS and len(line) > 40 and pos >= 4:
                            continue
                        # ─── END FIX 3 ───

                        value = line[pos + len(key_lower):].strip()

                        # ── FIX: strip duplicated value tail, emit twice for Bill/Ship pairing ──
                        _dup_pos = value.lower().find(key_lower)
                        if _dup_pos != -1:
                            value = value[:_dup_pos].strip()
                            _is_duplicated_line = True
                        else:
                            _is_duplicated_line = False
                        # ── END FIX ──

                        # ── Trim trailing AD report noise in no-colon branch too ──
                        value = _TRAILING_AD_NOISE_RE.sub('', value).strip()
                        # ── END trim ──

                        if len(value) <= 2:
                            continue

                        # ── FIX: reject word-fragment values like "per", "son" ──
                        if re.match(r'^[a-zA-Z]{2,5}$', value) and not any(c.isdigit() for c in value):
                            continue
                        # ── END FIX ──

                        if not re.match(r'^MADE\s+IN\b', value, re.I):   # ← guard
                            value = re.split(
                                r'\b(FABRIQUE\s+(EN|AU)|MADE\s+IN)\b',
                                value,
                                flags=re.I
                            )[0].strip()

                        proper_key = translate_chinese_key(proper_key)
                        value = _strip_hidden_country_tail(proper_key, value)

                        if proper_key.lower().endswith("address") or proper_key.lower() == "address":
                            value, _next_idx = _append_plain_continuation_value(
                                value, line_items, i + 1
                            )
                            i = _next_idx - 1
                        
                        remainder_to_insert = None
                        for k in sorted(key_map_lower.keys(), key=lambda x: -len(x)):
                            value_lower_temp = value.lower()
                            if len(k) <= 3:
                                occurrences = _find_key_occurrences(value_lower_temp, k)
                                cut = occurrences[0][0] if occurrences else -1
                            else:
                                cut = value_lower_temp.find(k)

                            if cut != -1:
                                # ── FIX: skip if this match is a substring of a longer key also present ──
                                is_substring_of_longer = any(
                                    longer != k
                                    and len(longer) > len(k)
                                    and value_lower_temp.find(longer) != -1
                                    and value_lower_temp.find(longer) <= cut < value_lower_temp.find(longer) + len(longer)
                                    for longer in key_map_lower.keys()
                                )
                                if is_substring_of_longer:
                                    continue
                                # ── END FIX ──
                                remainder_to_insert = value[cut:].strip()  # preserves original casing
                                value = value[:cut].strip()                # preserves original casing
                                break

                        if remainder_to_insert:
                            line_items.insert(i + 1, remainder_to_insert)

                        if not value and i + 1 < len(line_items):
                            value = line_items[i + 1].strip()
                            i += 1

                        if _ad_marker and _AD_GARBAGE_VALUE_RE.search(value):
                            break

                        if value and len(value) > 2:
                            # ── EXCEL TOTAL FIX ──
                            if proper_key == "quantity_pcs":
                                _raw_nums = re.findall(r'\d+', value.replace(",", ""))  # ← add .replace(",", "")
                                if len(_raw_nums) > 1:
                                    detected.append({"Ordered Quantity": str(sum(int(n) for n in _raw_nums))})
                            # ── END EXCEL TOTAL FIX ──
                            value = normalize_value(proper_key, value)
                            detected.append({proper_key: value})
                            # ── emit second copy so Bill To/Ship To pairing works ──
                            if _is_duplicated_line:
                                detected.append({proper_key: value})
                            # ── END ──

                        break
            i += 1

        # ── FALLBACK: if no KV detected, try word-bbox based extraction ──
        if not detected:
            page_num = int(page.replace("page_", ""))
            with pdfplumber.open(pdf_path) as _pdf:
                _page = _pdf.pages[page_num - 1]
                _words = _page.extract_words(use_text_flow=False, x_tolerance=5)
                _rows = {}
                for w in _words:
                    y = round(w["top"] / 4) * 4
                    _rows.setdefault(y, []).append(w)
                for y, row_words in sorted(_rows.items()):
                    row_text = " ".join(w["text"] for w in sorted(row_words, key=lambda w: w["x0"]))
                    row_text = row_text.strip()
                    if not row_text or is_noise_line(row_text):
                        continue
                    if ":" in row_text:
                        matches = pair_pattern.findall(row_text)
                        for raw_key, raw_value in matches:
                            key_part = raw_key.strip()
                            value = raw_value.strip()
                            if not value or len(value) <= 2:
                                continue
                            words_k = key_part.split()
                            last_3 = [" ".join(words_k[j:]) for j in range(max(0, len(words_k)-3), len(words_k))]
                            found_key = None
                            for candidate in last_3:
                                if candidate.lower() in key_map_lower:
                                    found_key = key_map_lower[candidate.lower()]
                                    break
                            proper_key = found_key if found_key else key_part
                            proper_key = translate_chinese_key(proper_key)
                            value = _strip_hidden_country_tail(proper_key, value)
                            value = normalize_value(proper_key, value)
                            if value:
                                detected.append({proper_key: value})

        # Bill To / Ship To pairing logic
        BILL_SHIP_KEYS = {
            "company", "company name",   # ← add "company name"
            "address", "attn",
            "tel", "tel#", "fax", "fax#", "fax #",
            "phone", "phone#", "phone #",
            "email", "contact", "contact person", "country"
        }

        processed_detected = []
        i2 = 0

        while i2 < len(detected):

            item = detected[i2]
            (k, v), = item.items()
            key_lower = k.lower()

            if (
                i2 + 1 < len(detected)
                and key_lower in BILL_SHIP_KEYS
            ):
                next_item = detected[i2 + 1]
                (k2, v2), = next_item.items()

                if k.lower() == k2.lower():

                    processed_detected.append({f"Bill To {k}": v})
                    processed_detected.append({f"Ship To {k2}": v2})

                    i2 += 2
                    continue

            processed_detected.append(item)
            i2 += 1

        detected = processed_detected

        # ── DEBUG PRINT ──────────────────────────────────────────────
        print(f"\n{'='*60}")
        print(f"[DEBUG KV] Page: {page}")
        print(f"{'='*60}")
        for item in detected:
            for k, v in item.items():
                print(f"  KEY: {repr(k):<40} VALUE: {repr(v)}")
        print(f"{'='*60}\n")
        # ── END DEBUG PRINT ─────────────────────────────────────────

        # Split detected → header_info + others
        header_info = []
        others = {}

        for item in detected:
            (k, v), = item.items()

            if not v or not str(v).strip():
                continue

            if k in priority:
                header_info.append({k: v})
            else:
                if k not in others:
                    others[k] = v
                else:
                    if isinstance(others[k], list):
                        others[k].append(v)
                    else:
                        others[k] = [others[k], v]

        page_wise_results[page] = {
            "header_information": header_info,
            "other_information": others,
            "tables": page_tables
        }

    cleaned_tables_json = tables_json

    # ── Flatten page_wise into {key, value} list per page ──
    flat_kv_pairs = {}
    for page, pdata in page_wise_results.items():
        flat_rows = []
        for item in pdata.get("header_information", []):
            for k, v in item.items():
                if v and str(v).strip():
                    flat_rows.append({"key": k, "value": str(v).strip()})
        for k, v in pdata.get("other_information", {}).items():
            if v and str(v).strip():
                if isinstance(v, list):
                    for vi in v:
                        flat_rows.append({"key": k, "value": str(vi).strip()})
                else:
                    flat_rows.append({"key": k, "value": str(v).strip()})
        if flat_rows:
            flat_kv_pairs[page] = flat_rows

    flat_kv_pairs = _postprocess_flat_kv_pairs(flat_kv_pairs)
    flat_kv_pairs = _augment_kv_from_full_text(flat_kv_pairs, full_text)
    flat_kv_pairs = _filter_nike_apparel_upc_flat_kv(flat_kv_pairs, full_text)
    _nike_below_points = _extract_nike_woven_below_points_from_pdf(pdf_path, full_text)
    if _nike_below_points:
        for _page_key, _rows in _nike_below_points.items():
            flat_kv_pairs[_page_key] = [
                _row for _row in flat_kv_pairs.get(_page_key, [])
                if not re.match(
                    r"(?i)^below\s+(?:4\s+points\s+forim#3111-ta|point\s+for\s+im#3111-ta\s+only)",
                    str(_row.get("key", "")),
                )
            ]
            flat_kv_pairs.setdefault(_page_key, []).extend(_rows)

    cleaned_tables_json = _augment_pdf_tables_from_full_text(cleaned_tables_json, full_text)
    cleaned_tables_json = _dedupe_repeated_line_level_tables(cleaned_tables_json)
    cleaned_tables_json = _prefer_semantic_order_tables(
        cleaned_tables_json,
        _extract_boardriders_order_tables(pdf_path),
    )

    # ── DBDR cut-style template ──
    if _is_dbdr_cut_style_pdf(full_text):
        print("[DBDR] DBDR cut-style template detected")
        _dbdr_tables = _extract_dbdr_order_tables(pdf_path)
        print(f"[DBDR] Extracted tables from pages: {list(_dbdr_tables.keys())}")
        for _pg, _tbls in _dbdr_tables.items():
            for _ti, _tbl in enumerate(_tbls):
                print(f"[DBDR]   {_pg} table[{_ti}] → {len(_tbl)} rows")
                for _row in _tbl:
                    print(f"[DBDR]     {_row}")
        cleaned_tables_json = _prefer_dbdr_order_tables(
            cleaned_tables_json,
            _dbdr_tables,
        )
        print(f"[DBDR] Final pages after merge: {list(cleaned_tables_json.keys())}")
    else:
        print("[DBDR] Not a DBDR cut-style PDF — skipping")
    # ── END DBDR cut-style ──

    # ── AD Variable Data Capture Report: replace tables with clean regex extraction ──
    _ad_marker = any(
        "AD Variable Data Capture Report" in str(line)
        for page_lines in full_text.values()
        for line in page_lines.values()
    )

    if _ad_marker:
            try:
                _ad_tables = extract_ad_report_tables(full_text, pdf_path=pdf_path)
                _order_ctx = _resolve_ad_order_context(_ad_tables, flat_kv_pairs)

                # ── Build ll_lookup FIRST ──
                ll_lookup = {}
                for _pk, _tbls in _ad_tables.items():
                    _lines_pk = _sorted_page_text_lines(full_text, _pk)
                    _ok_ll = _get_page_order_key(_lines_pk) or "default"
                    for _tbl in _tbls:
                        if (isinstance(_tbl, list) and _tbl
                                and isinstance(_tbl[0], dict)
                                and "Entered Qty" in _tbl[0]):
                            for _row in _tbl:
                                _seq = str(_row.get("Seq", "")).strip()
                                _qty = str(_row.get("Entered Qty", "")).strip()
                                if _seq and _qty:
                                    ll_lookup.setdefault(_ok_ll, {})[_seq] = _qty

                # ── Build first pages map ──
                _first_pages = {}
                _all_pages_sorted = sorted(
                    full_text.keys(),
                    key=lambda k: int(k.replace("page_", "")) if k.replace("page_", "").isdigit() else 0
                )
                for _pk in _all_pages_sorted:
                    _lines_pk = _sorted_page_text_lines(full_text, _pk)
                    _ok_fp = _get_page_order_key(_lines_pk) or "default"
                    _first_pages.setdefault(_ok_fp, _pk)

                # ── NOW call extractor with ll_lookup ──
                _line_items_by_order = _extract_ad_line_items_from_pages(
                    full_text, _order_ctx, pdf_path=pdf_path, ll_lookup=ll_lookup
                )

                # ── Back-fill Country of Origin from ORDER LEVEL SUMMARY ──
                # Pages 1, 11, etc. have no COO in their own text;
                # it lives in the ORDER LEVEL SUMMARY on pages 3, 13, etc.
                _coo_by_order_key = {}
                for _pk, _tbls in _ad_tables.items():
                    _lines_pk = _sorted_page_text_lines(full_text, _pk)
                    _ok = _get_page_order_key(_lines_pk) or "default"
                    for _tbl in _tbls:
                        if not isinstance(_tbl, list) or not _tbl or not isinstance(_tbl[0], dict):
                            continue
                        if not _is_ad_order_summary_table(_tbl):
                            continue
                        for _row in _tbl:
                            if not isinstance(_row, dict):
                                continue
                            _fn = str(_row.get("Field Name", "")).strip().upper()
                            _cv = str(_row.get("Code Value", "")).strip()
                            if "COUNTRY" in _fn and "ORIGIN" in _fn and _cv:
                                _coo_by_order_key[_ok] = _cv
                                break

                for _pk, _rows in flat_kv_pairs.items():
                    if not isinstance(_rows, list):
                        continue
                    # Skip if already has a valid COO (not the bad "83 COO ORDER" value)
                    _existing_coo = next(
                        (str(r.get("value", "")).strip()
                         for r in _rows
                         if _norm_key_token(r.get("key", "")) in ("countryoforigin", "coo")
                         and str(r.get("value", "")).strip()
                         and not re.search(r'\b(?:ORDER|LINE|FIBRE|COO)\b',
                                           str(r.get("value", "")), re.I)),
                        ""
                    )
                    if _existing_coo:
                        continue
                    _lines_pk = _sorted_page_text_lines(full_text, _pk)
                    _ok = _get_page_order_key(_lines_pk) or "default"
                    _coo = _coo_by_order_key.get(_ok, "")
                    if _coo:
                        flat_kv_pairs[_pk] = _upsert_kv_row(list(_rows), "Country of Origin", _coo)
                # ── END back-fill ──

                if _ad_tables:
                    for _page_key, _page_tables in _ad_tables.items():
                        existing = cleaned_tables_json.get(_page_key, [])
                        cleaned_tables_json[_page_key] = _merge_ad_page_tables(existing, _page_tables)

            except Exception as _ad_err:
                import traceback
                print(f"[AD REPORT] Non-fatal error in AD table extraction: {_ad_err}")
                traceback.print_exc()
            # Continue without AD tables rather than failing the whole job

    # ── For AD reports: strip all COL_* camelot artifacts from every page ──
    if _ad_marker:
        for _pk in list(cleaned_tables_json.keys()):
            filtered = []
            for tbl in cleaned_tables_json.get(_pk, []):
                if not isinstance(tbl, list) or not tbl or not isinstance(tbl[0], dict):
                    filtered.append(tbl)
                    continue
                first_keys = list(tbl[0].keys())
                if all(re.match(r'^COL_\d+$', str(k)) for k in first_keys):
                    continue  # skip COL_* tables entirely
                filtered.append(tbl)
            cleaned_tables_json[_pk] = filtered
    # ── END COL_* filter ──

    cleaned_tables_json = _drop_empty_compulsory_col_tables(cleaned_tables_json)
    cleaned_tables_json = _merge_nike_size_continuation_tables(cleaned_tables_json)
    cleaned_tables_json = _normalize_internal_meta_tables(cleaned_tables_json)
    _nike_woven_tables = _extract_nike_woven_tables_from_full_text(full_text, pdf_path=pdf_path)
    if _nike_woven_tables:
        for _page_key, _page_tables in _nike_woven_tables.items():
            _existing = cleaned_tables_json.get(_page_key, [])
            if not isinstance(_existing, list):
                _existing = []
            cleaned_tables_json[_page_key] = _page_tables + [
                _tbl for _tbl in _existing
                if not (
                    isinstance(_tbl, list)
                    and _tbl
                    and isinstance(_tbl[0], dict)
                    and all(re.match(r"^COL_\d+$", str(k)) for k in _tbl[0].keys())
                    and not _is_zoom_form_layout_table(_tbl)
                )
            ]

    if _is_nike_apparel_upc_pdf(full_text):
        _nike_upc_tables = _extract_nike_apparel_upc_tables(pdf_path)
        if _nike_upc_tables:
            cleaned_tables_json = _nike_upc_tables

    cleaned_tables_json = _fill_missing_seq_in_line_detail_tables(cleaned_tables_json)

    # ── ADD THESE TWO NEW CALLS: ──
    if _ad_marker:
        cleaned_tables_json = _backfill_missing_line_level_sizes(cleaned_tables_json, full_text)

    cleaned_tables_json = _normalize_zoom_form_layout_tables(cleaned_tables_json)
    cleaned_tables_json = _drop_ad_consumed_line_level_continuation_pages(
        cleaned_tables_json,
        full_text,
    )

    page_wise_results = _sync_page_wise_from_flat_kv(page_wise_results, flat_kv_pairs, priority)
    page_wise_results = _sync_page_wise_tables(page_wise_results, cleaned_tables_json)
    # print("flat_kv_pairs:", flat_kv_pairs)

    # ── TERMINAL OUTPUT ──────────────────────────────────────────────────────
    print("\n" + "="*70)
    print("EXTRACTION COMPLETE — FINAL OUTPUT SUMMARY")
    print("="*70)

    # HEADER INFO
    print("\n📋 HEADER INFO")
    print("-"*70)
    for page, pdata in page_wise_results.items():
        header_info = pdata.get("header_information", [])
        if header_info:
            print(f"  [{page}]")
            for item in header_info:
                for k, v in item.items():
                    print(f"    {k:<40} {v}")

    # OTHER INFO
    print("\n📌 OTHER INFO")
    print("-"*70)
    for page, pdata in page_wise_results.items():
        other_info = pdata.get("other_information", {})
        if other_info:
            print(f"  [{page}]")
            for k, v in other_info.items():
                if isinstance(v, list):
                    for vi in v:
                        print(f"    {k:<40} {vi}")
                else:
                    print(f"    {k:<40} {v}")


    # GROUPED SECTIONS
    print("\nGROUPED SECTIONS")
    print("-"*70)
    if grouped_sections_list:
        for section_idx, section in enumerate(grouped_sections_list, start=1):
            if isinstance(section, dict):
                heading = section.get("heading") or f"Section {section_idx}"
                items = section.get("items", [])
                print(f"  [{heading}]")
                if isinstance(items, list):
                    for item in items:
                        print(f"    {item}")
                elif items:
                    print(f"    {items}")
            else:
                print(f"  Section {section_idx}: {section}")
    else:
        print("  <none>")


    # CLEANED TABLES
    print("\n🧹 CLEANED TABLES")
    print("-"*70)
    for page, tables in cleaned_tables_json.items():
        print(f"  [{page}]")
        for t_idx, table in enumerate(tables):
            print(f"    Table {t_idx + 1}:")
            if isinstance(table, list):
                for row in table:
                    print(f"      {row}")
            else:
                print(f"      {table}")

    # EXCEL TABLES (raw Camelot/pdfplumber extraction)
    print("\n📊 EXCEL TABLES (raw)")
    print("-"*70)
    for page, tables in excel_tables_pagewise.items():
        print(f"  [{page}]")
        for t_idx, table in enumerate(tables):
            print(f"    Table {t_idx + 1}:")
            if isinstance(table, list):
                for row in table:
                    print(f"      {row}")
            else:
                print(f"      {table}")

    # PDF TABLES (final merged output from page_wise_results)
    print("\n📄 PDF TABLES (final)")
    print("-"*70)
    for page, pdata in page_wise_results.items():
        page_tables = pdata.get("tables", [])
        if not page_tables:
            continue
        print(f"  [{page}]")
        for t_idx, table in enumerate(page_tables):
            row_count = len(table) if isinstance(table, list) else "?"
            print(f"    Table {t_idx + 1}: ({row_count} rows)")
            if isinstance(table, list):
                for row in table:
                    print(f"      {row}")
            else:
                print(f"      {table}")

    print("\n" + "="*70 + "\n")
    # ── END TERMINAL OUTPUT ──────────────────────────────────────────────────

    return {
        "excel_tables": excel_tables_pagewise,
        "tables_json": cleaned_tables_json,
        "full_text": full_text,
        "grouped_sections": grouped_sections_list,
        "page_wise": page_wise_results,
        "pdf_kv_pairs": flat_kv_pairs,
        "pdf_tables": cleaned_tables_json,
        "pdf_full_text": full_text,
    }


def extract_invoice(pdf_path: str):
    # with capture_invoice_logs(pdf_path) as extraction_log_path:
        result = _extract_invoice_impl(pdf_path)
        # if isinstance(result, dict):
        #     result["extraction_log_path"] = extraction_log_path
        return result
