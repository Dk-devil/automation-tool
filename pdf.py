# # pdf.py

from paddleocr import PaddleOCR
import tempfile
import re
import numpy as np
import cv2
import pandas as pd
import fitz
import os
from collections import deque
import pickle
import statistics


import gc
from deep_translator import GoogleTranslator

translator = GoogleTranslator(source='zh-CN', target='en')


translation_cache = {}

def translate_if_chinese(text):
    if text in translation_cache:
        return translation_cache[text]

    text = text.replace("行", "Row ")

    parts = re.findall(r'[\u4e00-\u9fff]+', text)
    translated_text = text

    for p in parts:
        try:
            translated = translator.translate(p)
            translated_text = translated_text.replace(p, translated)
        except:
            pass

    # 🔥 FIX: 尺碼 translates to "ruler" but means "size" in this context
    # Strip the word "ruler" when it appears as a standalone prefix before known size tokens
    translated_text = re.sub(
        r'\bruler\s*(?=PRE|NB|\d+-\d+M|\d+M)',
        '',
        translated_text,
        flags=re.I
    ).strip()

    translation_cache[text] = translated_text
    return translated_text

# Load ML model
def load_key_model():
    with open("rf_key_predictor.pkl", "rb") as f:
        return pickle.load(f)

rf_model = load_key_model()

# Helper: Clean text
def clean(s):
    return re.sub(r'[^A-Za-z0-9:/#() ,.\-\u4e00-\u9fff]', '', s).strip()

def contains_chinese(text):
    """Check if text contains Chinese characters."""
    return bool(re.search(r'[\u4e00-\u9fff]', text))

def contains_english(text):
    """Check if text contains English alphabetic characters."""
    return bool(re.search(r'[a-zA-Z]', text))

def has_alphanumeric(text):
    """Check if text contains any letters or numbers."""
    return bool(re.search(r'[a-zA-Z0-9]', text))

def should_keep_ocr_box(text):

    has_chinese = contains_chinese(text)
    has_english = contains_english(text)
    has_any_alphanumeric = has_alphanumeric(text)

    # Remove only pure symbols like ### --- ///
    if not (has_chinese or has_any_alphanumeric):
        return False, ""

    # Chinese only
    if has_chinese and not has_english:
        translated = translate_if_chinese(text)
        return True, translated

    # Mixed Chinese + English
    if has_chinese and has_english:
        translated = translate_if_chinese(text)
        return True, translated

    # ✅ English / numbers → keep as is
    return True, text

def detect_and_correct_rotation(img, page_idx=None):
    """
    Detect and correct 90° or 270° page rotation using projection profile analysis.
    Adds debug logging and resolves CW/CCW ambiguity when variances are equal.
    """

    if page_idx is not None:
        print(f"\n--- Rotation check for page {page_idx} ---")

    def horizontal_variance(image):
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        _, binary = cv2.threshold(
            gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU
        )
        return float(np.var(np.sum(binary, axis=1)))

    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)

    h_var = float(np.var(np.sum(binary, axis=1)))
    v_var = float(np.var(np.sum(binary, axis=0)))

    print(f"Horizontal variance: {h_var:.2f}")
    print(f"Vertical variance:   {v_var:.2f}")

    # If horizontal variance is strong enough → assume upright
    if h_var >= v_var * 0.5:
        print("Page considered upright (no rotation applied).")
        return img

    print("Page appears rotated — testing 90° rotations.")

    cw = cv2.rotate(img, cv2.ROTATE_90_CLOCKWISE)
    ccw = cv2.rotate(img, cv2.ROTATE_90_COUNTERCLOCKWISE)

    cw_var = horizontal_variance(cw)
    ccw_var = horizontal_variance(ccw)

    print(f"90° CW horizontal variance:  {cw_var:.2f}")
    print(f"90° CCW horizontal variance: {ccw_var:.2f}")

    # If both almost equal → force consistent direction (CW)
    if abs(cw_var - ccw_var) < cw_var * 0.01:
        print("Variances nearly equal → forcing 90° CW rotation.")
        return cw

    if cw_var > ccw_var:
        print("Selected rotation: 90° CW")
        return cw
    else:
        print("Selected rotation: 90° CCW")
        return ccw


# PDF -> images (rotation-corrected)
def pdf_to_images(pdf_path, dpi=200):
    doc = fitz.open(pdf_path)
    try:
        for i, page in enumerate(doc):
            mat = fitz.Matrix(dpi / 72, dpi / 72)
            pix = page.get_pixmap(matrix=mat)

            img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(
                pix.height, pix.width, pix.n
            ).copy()  # copy before releasing pix

            del pix  # free pixmap immediately

            if img.shape[2] == 4:
                img = cv2.cvtColor(img, cv2.COLOR_BGRA2BGR)
            else:
                img = cv2.cvtColor(img, cv2.COLOR_RGB2BGR)

            img = detect_and_correct_rotation(img, i + 1)

            yield img
    finally:
        doc.close()

def merge_and_filter_kv(left_kv: dict, right_kv: dict):
    merged = []
    
    for src in (left_kv, right_kv):
        for k, v in src.items():
            if v is None:
                continue
            
            if isinstance(v, list):
                for item in v:
                    item_str = str(item).replace("\n", " ").replace("\t", " ").strip()
                    if item_str:
                        merged.append((k, item_str))
            else:
                value = str(v)
                value = value.replace("\n", " ").replace("\t", " ")
                value = value.strip()
                
                if not value:
                    continue
                
                merged.append((k, value))
    
    return merged

def clean_display_key(k: str):
    k = k.replace("(optional)", "")
    k = k.replace("(Optional)", "")
    k = re.sub(r'[^A-Za-z0-9 ]+', ' ', k)
    k = re.sub(r'\s+', ' ', k).strip()
    return k.title()
def value_score(v):

    v = v.strip()
    score = 0

    if not v:
        return -10

    # Reasonable length
    if 2 <= len(v) <= 40:
        score += 2
    elif len(v) <= 80:
        score += 1
    else:
        score -= 3

    # Penalize paragraph-like text
    if len(v.split()) > 8:
        score -= 3

    # Prefer digit-heavy values (dates, phones, codes, amounts)
    digit_ratio = sum(c.isdigit() for c in v) / max(len(v), 1)
    if digit_ratio > 0.2:
        score += 2

    # Penalize symbol-only junk
    if not any(c.isalnum() for c in v):
        score -= 5

    return score

def are_similar(v1, v2):
    """
    Check if two values are essentially the same (OCR duplicates)
    """
    v1n = re.sub(r"\W+", "", v1.lower())
    v2n = re.sub(r"\W+", "", v2.lower())

    if not v1n or not v2n:
        return False

    overlap = len(set(v1n) & set(v2n)) / max(len(set(v1n)), 1)
    return overlap > 0.70

def final_clean_kv(kv_pairs):
    grouped = {}

    for k, v in kv_pairs:
        k = k.strip()
        v = v.strip()
        if not k or not v:
            continue
        grouped.setdefault(k, []).append(v)

    final = []

    for key, values in grouped.items():
        # Remove exact duplicates
        uniq = list(dict.fromkeys(values))

        # Score values
        scored = [(v, value_score(v)) for v in uniq]
        scored = [x for x in scored if x[1] > 0]

        if not scored:
            continue

        # Sort best → worst
        scored.sort(key=lambda x: x[1], reverse=True)

        kept = []

        for v, score in scored:
            # Keep if not similar to already kept values
            if not any(are_similar(v, kept_v) for kept_v in kept):
                kept.append(v)

        # 🔑 IMPORTANT RULE:
        # If multiple GOOD distinct values exist → keep ALL
        if len(kept) > 1:
            for v in kept:
                final.append((key, v))
        else:
            final.append((key, kept[0]))

    return final

# ML KEY MATCHING - ONLY ML
def normalize_ocr_text(text: str) -> str:
    if not text:
        return ""

    text = text.strip()

    # 🔑 1. Split CamelCase / PascalCase (CreateDate → Create Date)
    text = re.sub(r"([a-z])([A-Z])", r"\1 \2", text)

    text = text.lower()

    # 🔑 2. Split merged "no" tokens (PONo → po no, MemoNo → memo no)
    text = re.sub(r"([a-z]+)no\b", r"\1 no", text)

    # 🔑 3. Split key:value with no space (Email:ABC → Email ABC)
    text = re.sub(r"([a-z])[:\-]+(?=[a-z0-9])", r"\1 ", text)

    # Keep email-safe characters
    text = re.sub(r"[^a-z0-9@.\-/ ]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    # 🔥 CRITICAL FIX FOR PO
    text = re.sub(r'\bpono\b', 'po no', text)
    text = re.sub(r'\bpo\s*no\s*serial\s*number\b', 'po no', text)
    text = re.sub(r'\bserial\s*number\b', 'po no', text)

    return text

def is_valid_key_match(predicted_key: str, ocr_line: str) -> bool:
    if not predicted_key or not ocr_line:
        return False

    key_words = re.findall(r"[a-z0-9]+", predicted_key.lower())
    line_words = set(re.findall(r"[a-z0-9]+", ocr_line.lower()))

    # 1️⃣ Exact full match (best)
    if all(w in line_words for w in key_words):
        return True

    # 2️⃣ Abbreviation keys like "PO No", "AC No"
    if len(key_words) == 2 and key_words[1] == "no":
        if key_words[0] in line_words:
            return True

    # 3️⃣ Single semantic keys (email, fax, tel)
    semantic_keys = {"email", "fax", "tel", "phone"}
    if len(key_words) == 1 and key_words[0] in semantic_keys:
        return any(
            w.startswith(key_words[0]) or key_words[0] in w
            for w in line_words
        )
    # 🔥 FORCE match for PO
    if "po" in predicted_key and "po" in ocr_line:
        return True

    return False

def ml_predict_key(line, min_prob=0.25):
    norm = normalize_ocr_text(line)
    if not norm:
        return None

    probs = rf_model.predict_proba([norm])[0]
    classes = rf_model.classes_

    ranked = sorted(zip(classes, probs), key=lambda x: x[1], reverse=True)

    for key, prob in ranked:
        if prob < min_prob:
            break

        if is_valid_key_match(key, norm):
            return key

    return None




def extract_special_fields(text):
    kv = {}
 
    # ── Company name ──────────────────────────────────────────────────────────
    m = re.search(r'Laws\s*Textile\s*Industrial\s*Limited', text, re.I)
    if m:
        kv["company_name"] = m.group(0)
 
    # ── Document type ─────────────────────────────────────────────────────────
    m = re.search(r'Purchase\s*Order\s*\(Accessory\)', text, re.I)
    if m:
        kv["document_type"] = m.group(0)
 
    # ── Document title (Nike Heattransfer Order Form etc.) ────────────────────
    m = re.search(r'NIKE\s+\w[\w\s]*ORDER\s+FORM', text, re.I)
    if m:
        kv["document_title"] = m.group(0).strip()
 
    # ── Order number / YOUR ORDER NUMBER ─────────────────────────────────────
    # Handles: 25ART05023 - FA25  /  25ART05063 - FD25  /  25ART04786 - HO25
    m = re.search(
        r'YOUR\s+ORDER\s+NUMB(?:ER|E)?\s*[:\s]*([A-Z0-9]+\s*[-–—]\s*[A-Za-z0-9]+)',
        text, re.I
    )
    if not m:
        # fallback: bare order number pattern like 25ART05023
        m = re.search(r'\b(2[0-9]ART\d{5,6}(?:\s*[-–]\s*[A-Za-z0-9]+)?)\b', text, re.I)
    if m:
        kv["your_order_number"] = re.sub(r'\s+', '', m.group(1)).strip()
 
    # ── Order date ────────────────────────────────────────────────────────────
    m = re.search(r'ORDER\s+DATE\s*[:\s]*(\d{4}[/\-]\d{1,2}[/\-]\d{1,2})', text, re.I)
    if not m:
        m = re.search(r'\b(\d{4}[/\-]\d{1,2}[/\-]\d{1,2})\b', text)
    if m:
        kv["order_date"] = m.group(1).strip()
 
    # ── Shipping Address ──────────────────────────────────────────────────────
    m = re.search(
        r'(?:Shipping\s*(?:Address)?|Shipping)\s*[:\s]*(.*?)(?=\nContact|\nPhone|\nFax|\nNike\s*IM|$)',
        text, re.I | re.DOTALL
    )
    if m:
        addr = m.group(1).strip()
        addr = re.sub(r'\s*\n\s*', ', ', addr)
        addr = re.sub(r'\s+', ' ', addr).strip()
        # strip trailing commas / labels
        addr = re.sub(r',?\s*(Contact|Phone|Fax)\s*[:#].*$', '', addr, flags=re.I).strip()
        if addr:
            kv["shipping_address"] = addr
 
    # ── Contract/Billing Address ──────────────────────────────────────────────
    m = re.search(
        r'(?:Contract\s*or\s*Billing\s*Address|Billing\s*Address)\s*[:\s]*(.*?)(?=\nContact|\nPhone|\n\n|$)',
        text, re.I | re.DOTALL
    )
    if m:
        addr = m.group(1).strip()
        addr = re.sub(r'\s*\n\s*', ', ', addr)
        addr = re.sub(r'\s+', ' ', addr).strip()
        if addr:
            kv["billing_address"] = addr
 
    # ── Contact person ────────────────────────────────────────────────────────
    m = re.search(r'Contact\s*[:\s]+([A-Za-z][A-Za-z\s\.]{1,30}?)(?=\s*\n|Phone|$)', text, re.I)
    if m:
        contact = m.group(1).strip()
        if contact.lower() not in ("telephone", "tel", "fax", "email"):
            kv["contact_person"] = contact
 
    # ── Phone ─────────────────────────────────────────────────────────────────
    m = re.search(r'Phone\s*#?\s*[:\s]*([0-9\-\s\(\)]{5,})', text, re.I)
    if m:
        kv["phone"] = m.group(1).strip()
 
    # ── Fax ───────────────────────────────────────────────────────────────────
    m = re.search(r'Fax\s*#?\s*[:\s]*([0-9\-\s\(\)]{5,})', text, re.I)
    if m:
        kv["fax"] = m.group(1).strip()
 
    # ── Ship via  (value is after "Ship via :" — often blank, capture if filled)
    # Must stop before Fax/A/C/Nike lines
    m = re.search(
        r'Ship\s*via\s*[:\s]+([A-Za-z0-9][^\n]*?)(?=\s*(?:Fax|A/C|Nike|$))',
        text, re.I
    )
    if m:
        val = m.group(1).strip()
        # reject blank, phone numbers, or next-field leakage
        if val and not re.fullmatch(r'[\d\-\s\(\)]+', val) and len(val) < 40:
            kv["fax"] = val
 
    # ── A/C No ────────────────────────────────────────────────────────────────
    # Only capture if there is an actual value (not just whitespace/newline)
    m = re.search(
        r'A[/\\]C\s*No\s*[:\s]+([A-Za-z0-9][^\n]{1,30}?)(?=\s*\n|Nike|$)',
        text, re.I
    )
    if m:
        val = m.group(1).strip()
        # Reject if it looks like a Nike IM# line got absorbed
        if val and "Nike" not in val and len(val) < 30:
            kv["ac_no"] = val
 
    # ── Nike IM# ──────────────────────────────────────────────────────────────
    m = re.search(r'Nike\s*IM\s*#?\s*[:\s]*([A-Z0-9]+)', text, re.I)
    if m:
        kv["nike_im"] = m.group(1).strip()
 
    # ── Sizematrix# ───────────────────────────────────────────────────────────
    m = re.search(r'Sizematrix\s*#?\s*[:\s]*([\d\w\s|]+?)(?=\n|$)', text, re.I)
    if m:
        kv["sizematrix"] = m.group(1).strip()
 
    # ── Made in ───────────────────────────────────────────────────────────────
    m = re.search(r'Made\s*in\s*[:\s]*([A-Za-z]+)', text, re.I)
    if m:
        kv["made_in"] = m.group(1).strip()
 
    # ── Order for ─────────────────────────────────────────────────────────────
    m = re.search(r'Order\s*for\s*[:\s]*\n?\s*(BULK|SS\s*or\s*BULK|SAMPLE)', text, re.I)
    if not m:
        m = re.search(r'\b(BULK|SS\s*or\s*BULK)\b', text)
    if m:
        kv["order_for"] = m.group(1).strip()
 
    # ── Season code ───────────────────────────────────────────────────────────
    m = re.search(r'Season\s*code\s*[:\s]*([A-Za-z0-9]+)', text, re.I)
    if m:
        kv["season_code"] = m.group(1).strip()
 
    # ── Style ─────────────────────────────────────────────────────────────────
    m = re.search(r'Style\s*(?:\(if\s*any\))?\s*[:\s]*([A-Za-z0-9]+)', text, re.I)
    if m:
        val = m.group(1).strip()
        if val.upper() not in ("ANY", "IF", "STYLE", "OPTIONAL"):
            kv["style"] = val
 
    # ── Fabric IM# ────────────────────────────────────────────────────────────
    m = re.search(r'Fabric\s*im\s*#?\s*[:\s]*([A-Za-z0-9/\(\)% ]+?)(?=\n|$)', text, re.I)
    if m:
        kv["fabric_im"] = m.group(1).strip()
 
    # ── Colourway ─────────────────────────────────────────────────────────────
    colourway_val = ""
    # Case 1: inline value with 2+ spaces gap (e.g. "Colourway  GCW#2 10A WHITE")
    m = re.search(r'Colou?rway\s{2,}([A-Za-z0-9#/][^\n]{1,60})', text, re.I)
    if m:
        val = m.group(1).strip()
        val = re.sub(r'\(?if\s*required\)?', '', val, flags=re.I).strip()
        val = re.sub(r'(?i)order\s*for.*', '', val).strip()
        if val and not re.match(r'(?:Sizematrix|Made\s*in|Care|Content|Fit)', val, re.I):
            colourway_val = val
    # Case 2: value on next non-instruction line
    if not colourway_val:
        m = re.search(
            r'Colou?rway\s*\n\s*(?:\([^)]*\)\s*\n\s*)?([A-Za-z0-9#][^\n]{1,60})',
            text, re.I
        )
        if m:
            val = m.group(1).strip()
            val = re.sub(r'\(?if\s*required\)?', '', val, flags=re.I).strip()
            val = re.sub(r'(?i)order\s*for.*', '', val).strip()
            if val and not re.match(r'(?:Sizematrix|Made\s*in|Care|Content|Fit)', val, re.I):
                colourway_val = val
    kv["colourway"] = colourway_val
 
    # ── Care Code ─────────────────────────────────────────────────────────────
    # Stop before "Content Code" line
    m = re.search(
        r'Care\s*Code\s*(?:\([^)]*\)\s*)?\n?\s*([A-Za-z0-9][^\n]{0,50}?)(?=\s*\n\s*(?:Content\s*Code|Fit\s*Modifier|$))',
        text, re.I
    )
    if m:
        val = m.group(1).strip()
        val = re.sub(r'\(?if\s*required[^)]*\)?', '', val, flags=re.I).strip()
        if val and len(val.split()) <= 8 and len(val) < 30 and 'fabric' not in val.lower() and 'customer' not in val.lower():
            kv["care_code"] = val
 
    # ── Content Code ──────────────────────────────────────────────────────────
    # Stop before "Fit Modifier" line
    m = re.search(
        r'Content\s*Code\s*\n?\s*([A-Za-z0-9][^\n]{0,60}?)(?=\s*\(?\s*if\s*required|\s*\n\s*(?:Fit\s*Modifier|$))',
        text, re.I
    )
    if m:
        val = m.group(1).strip()
        if val and "(if" not in val.lower() and len(val) < 60:
            kv["content_code"] = val
 
    # ── Fit Modifier (optional) ───────────────────────────────────────────────
    # Stop before TOT. QUANTIT / newline
    m = re.search(
        r'Fit\s*Modifier\s*\(?optional\)?\s*[:\s]*([A-Za-z0-9#\-]{3,30})(?=\s*\n)',
        text, re.I
    )
    if m:
        val = m.group(1).strip()
        if val and not re.fullmatch(r'[\s_\-\.]+', val):
            kv["fit_modifier"] = val
 
    # ── TOT. QUANTITY ────────────────────────────────────────────────────────
    # Handles: "TOT. QUANTIT  2412"  "TOT. QUANTITY | 6496"  "TOT QUANTIT 1606"
    m = re.search(r'TOT\.?\s*QUANTIT[YI]?\s*[|\s]*(\d[\d,\s]*)', text, re.I)
    if m:
        # clean up spaces/commas inside the number
        raw = m.group(1).strip()
        # take only the leading digit sequence (stop at space if two numbers)
        num = re.match(r'[\d,]+', raw.replace(' ', ''))
        if num:
            kv["tot_quantity"] = num.group(0).replace(',', '')
 
    # ── Payment terms ─────────────────────────────────────────────────────────
    m = re.search(r'(\d+)\s*(?:day|days)', text, re.I)
    if not m:
        m = re.search(r'月結\s*(\d+)\s*日', text)
        if m:
            kv["payment_terms"] = f"{m.group(1)} Days"
            m = None
    if m:
        kv["payment_terms"] = f"{m.group(1)} Days"
 
    # ── Currency ──────────────────────────────────────────────────────────────
    if "USD" in text:
        kv["currency"] = "USD"
 
    # ── GCW entries (batch/colorway codes) ───────────────────────────────────
    gcw_entries = re.findall(r'(GCW#\d+\s+[A-Z0-9\s\-/]+?)(?=\nSizematrix|\nGCW|\nMOQ|$)', text, re.I)
    if gcw_entries:
        kv["gcw_entries"] = " | ".join(e.strip() for e in gcw_entries)
 
    # ── MOQ ──────────────────────────────────────────────────────────────────
    m = re.search(r'MOQ\s*[:\s]*(.+?)(?=\n|$)', text, re.I)
    if m:
        kv["moq"] = m.group(1).strip()
 
    # ── Legacy fields (kept from original) ───────────────────────────────────
 
    # Order number (TC666902-V1 style)
    m = re.search(r'T[XC]\d{6}\s*[-–]?\s*V\d', text, re.I)
    if m:
        kv["order_no"] = m.group(0).replace(" ", "")
 
    # Supplier
    m = re.search(r'供應商\s*[:：]\s*(.+?)(?=\s*(?:日期|$))', text, re.I)
    if m:
        supplier = m.group(1).strip()
        if supplier:
            kv["supplier"] = supplier
    if "supplier" not in kv:
        for pat in [
            r'PAXAR\s*\(CHINA\)\s*LIMITED',
            r'Avery\s+Dennison\s+Hong\s+Kong\s+B\.V\.',
        ]:
            sm = re.search(pat, text, re.I)
            if sm:
                kv["supplier"] = sm.group(0)
                break
 
    # Delivery date
    m = re.search(r'(?:交貨日期|Delivery\s*Date)\s*[:：]?\s*(\d{2}/\d{2}/\d{4})', text, re.I)
    if m:
        kv["delivery_date"] = m.group(1)
 
    # CIF arrival date
    m = re.search(r'CIF.*?[:：]?\s*(\d{2}/\d{2}/\d{4})', text)
    if m:
        kv["cif_arrival_date"] = m.group(1)
 
    # Total quantity (Chinese PCS form)
    m = re.search(r'合計\(PCS\)\s*(\d+)', text)
    if m:
        kv["total_quantity_pcs"] = f"{m.group(1)} PCS"
 
    # Style number (Chinese doc form)
    m = re.search(r'(?:款號|Style\s*(?:No\.?|number|#)?)\s*[:：]?\s*([A-Z0-9]{6,})', text, re.I)
    if not m:
        m = re.search(r'(?:Model\s*No\.?)\s*[:：]?\s*([A-Z0-9]{6,})', text, re.I)
    if m:
        val = m.group(1).strip()
        if any(c.isdigit() for c in val) and "style" not in kv:
            kv["style_no"] = val
 
    # Country of origin
    m = re.search(
        r'(?:Country\s*of\s*Origin|產地|Origin)\s*[\(（]?[^:：\n）)]*[\)）]?\s*[:：]?\s*(.*?)(?=\n\s*\d+\.|$)',
        text, re.I | re.DOTALL
    )
    if m:
        val = re.sub(r'\s+', ' ', m.group(1).strip())
        val = re.sub(r'^[\s\-:：]+', '', val).strip()
        if val:
            kv["country_of_origin"] = val
 
    # Last modified / confirmed / approved
    m = re.search(r'最後修改人\s*[:：]\s*([A-Za-z\.]+)', text)
    if m:
        kv["last_modified_by"] = m.group(1)
 
    m = re.search(r'訂購確認人\s*[:：]\s*([A-Za-z\.]+)', text)
    if m:
        kv["order_confirmed_by"] = m.group(1)
 
    m = re.search(r'最終核准\s*[:：]\s*([A-Za-z\.]+)', text)
    if m:
        kv["final_approved_by"] = m.group(1)
 
    return kv



def extract_key_values(text):
    
    kv = {}

    # 🔹 Extract special fields first (company, PO number, etc.)
    special = extract_special_fields(text)
    kv.update(special)

    # 🔥🔥🔥 ADD HERE (VERY IMPORTANT POSITION)
    po_match = re.search(r'(?:po\s*no|pono|serial\s*number)[^\d]*(\d{6,})', text, re.I)

    if po_match:
        kv["po_no"] = po_match.group(1)

    lines = [clean(l) for l in text.split("\n") if clean(l)]

    def normalize_value(v: str):
        v = v.lstrip(":").strip()
        v = re.sub(r'\s*\([^)]*required[^)]*\)\s*$', '', v, flags=re.IGNORECASE)
        return v

    def validate_value_for_key(key, value):
        """Basic validation without hardcoded key names"""
        if not value or not value.strip():
            return False

        value = value.strip()

        if len(value) == 1 and not value.isdigit():
            return False

        if re.fullmatch(r'[^A-Za-z0-9]+', value):
            return False

        # Generic validation based on value content
        # Let the model determine what the key means
        if len(value) > 100:
            return False

        return True
    
    def is_likely_value(text):
        if not text:
            return False
        if re.match(r'^[\s:#\-_().]+$', text):
            return False
        return True
    
    def is_likely_key_line(line):
        if len(line) > 50 and ':' not in line:
            return False
        
        words = line.split()
        if len(words) > 10:
            return False
            
        return True
    
    def add_to_kv(key, value):
        if not value:
            return
        
        value = normalize_value(value)
        if not value:
            return
        
        if not validate_value_for_key(key, value):
            return
            
        if key in kv:
            if not isinstance(kv[key], list):
                kv[key] = [kv[key]]
            kv[key].append(value)
        else:
            kv[key] = value

    i = 0
    while i < len(lines):
        original_line = lines[i].strip()
        line = original_line.lower()

        # 🔥 Skip numbered remark lines like "5. PO# MUST be shown..."
        # These are instructions/remarks, not key-value pairs
        if re.match(r'^\d+[\.\)]\s+', original_line):
            i += 1
            continue

        # 1️⃣ INLINE KEY : VALUE
        if ":" in original_line:
            parts = original_line.split(":", 1)
            left = parts[0].strip()
            right = parts[1].strip() if len(parts) > 1 else ""

            key = ml_predict_key(left)
            
            if key:
                if right and is_likely_value(right):
                    add_to_kv(key, right)
                    i += 1
                    continue
                else:
                    value = ""
                    for j in range(1, 3):
                        if i + j >= len(lines):
                            break
                        nxt = lines[i + j].strip()
                        if ml_predict_key(nxt.lower()):
                            break
                        if ":" in nxt:
                            break
                        if nxt and is_likely_value(nxt):
                            value = nxt
                            break
                    
                    add_to_kv(key, value)
                    i += 1
                    continue

        # 2️⃣ MERGED KEY + VALUE
        if is_likely_key_line(original_line):
            matched_key = ml_predict_key(line)
            # print("matched key from ml predict :",matched_key)
            
            if matched_key:
                # Extract words from the matched key
                key_words = re.findall(r'\w+', matched_key.lower())
                
                line_lower = original_line.lower()
                last_word_end = 0
                
                for word in key_words:
                    idx = line_lower.rfind(word)
                    if idx != -1:
                        word_end = idx + len(word)
                        if word_end > last_word_end:
                            last_word_end = word_end
                
                remainder = original_line[last_word_end:].strip() if last_word_end > 0 else ""
                remainder = re.sub(r'^[\s:#\.]+', '', remainder)
                
                if remainder and is_likely_value(remainder):
                    add_to_kv(matched_key, remainder)
                    i += 1
                    continue
                else:
                    value = ""
                    for j in range(1, 3):
                        if i + j >= len(lines):
                            break
                        nxt = lines[i + j].strip()
                        
                        nxt_clean = nxt.lstrip(':').strip()
                        
                        if nxt_clean and not nxt.startswith(':'):
                            if ml_predict_key(nxt_clean.lower()):
                                break
                        
                        if nxt.startswith(':') and nxt_clean:
                            value = nxt_clean
                            break
                        
                        if ":" in nxt and not nxt.startswith(':'):
                            break
                            
                        if nxt_clean and is_likely_value(nxt_clean):
                            value = nxt_clean
                            break
                    
                    add_to_kv(matched_key, value)
                    i += 1
                    continue

        # 3️⃣ LOOSE KEY (NO COLON)
        key = ml_predict_key(line)
        if key:
            value = ""
            parts = re.split(r"[:\-]+", original_line, maxsplit=1)
            if len(parts) == 2 and is_likely_value(parts[1].strip()):
                value = parts[1].strip()
            else:
                for j in range(1, 3):
                    if i + j >= len(lines):
                        break
                    nxt = lines[i + j].strip()
                    if ml_predict_key(nxt):
                        break
                    if ":" in nxt:
                        break
                    if nxt and is_likely_value(nxt):
                        value = nxt
                        break

            if value:
                add_to_kv(key, value)

        i += 1

    return kv


# Bounding box helpers
def bbox_center(box):
    pts = np.array(box)
    cx = np.mean(pts[:,0])
    cy = np.mean(pts[:,1])
    return np.array([cx, cy])

def bbox_distance(box1, box2):
    c1 = bbox_center(box1)
    c2 = bbox_center(box2)
    dist = np.linalg.norm(c1 - c2)
    return dist, c1, c2

def split_ocr_by_vertical_line(ocr_result, split_x):
    left, right = [], []

    for bbox, text, conf in ocr_result:
        cx = np.mean([p[0] for p in bbox])

        if cx < split_x:
            left.append((bbox, text, conf))
        else:
            right.append((bbox, text, conf))

    return left, right


def ocr_region_to_text(ocr_region):
    return "\n".join([t for (_, t, _) in ocr_region])



def detect_table_type(text):

    text = text.lower()

    # 🔥 PO TABLE (more flexible)
    if (
        ("po" in text or "po#" in text or "po no" in text)
        and ("web order" in text or "fulfillment" in text)
        and ("description" in text or "item" in text or "quantity" in text)
    ):
        return "PO_TABLE"

    # 🔥 QTY TABLE
    if "quantity to order" in text and "price" in text:
        return "QTY_TABLE"

    # 🔥 SIZE TABLE
    if "size" in text and "quantity" in text and "price" in text:
        return "SIZE_TABLE"

    # 🔥 LTIL MATRIX
    if "pre" in text and "nb" in text and "0-3" in text:
        return "MATRIX_TABLE"

    # 🔥 PRODUCT SPEC + UNIT PRICE TABLE (貨品及規格 / 單價)
    # OCR renders header as: "products and specifications unit price"
    if (
        ("product" in text or "specification" in text or "貨品" in text)
        and ("price" in text or "單價" in text)
    ):
        return "PRODUCT_SPEC_TABLE"

    return None
    
def detect_columns_from_header(row_cells, table_type=None):

    import re
    import numpy as np

    # ===============================
    # 🔥 STEP 1: SORT CELLS
    # ===============================
    cells = sorted(row_cells, key=lambda c: np.mean([p[0] for p in c[0]]))



    # ===============================
    # 🔥 STEP 2: SPLIT MERGED HEADERS
    # ===============================
    new_cells = []

    for bbox, text in cells:

        text_lower = text.lower().strip()

        # 🔥 detect merged header block
        if any(k in text_lower for k in [
            "estimatedcost",
            "shippinginstructions",
            "packinginstructions",
            "samplinginstructions"
        ]):

            # normalize first
            # 🔥 FORCE NORMALIZATION FIRST (CRITICAL FIX)
            text_lower = re.sub(r"estimated\s*cost", "estimated cost", text_lower)
            text_lower = re.sub(r"shipping\s*instructions", "shipping instructions", text_lower)
            text_lower = re.sub(r"packing\s*instructions", "packing instructions", text_lower)
            text_lower = re.sub(r"sampling\s*instructions", "sampling instructions", text_lower)

            # 🔥 ALSO HANDLE FULLY MERGED STRING
            text_lower = text_lower.replace(
                "estimatedcostshippinginstructionspackinginstructionssamplinginstructions",
                "estimated cost shipping instructions packing instructions sampling instructions"
            )

            # split into parts
            parts = re.split(
                r"(estimated cost|shipping instructions|packing instructions|sampling instructions)",
                text_lower
            )

            parts = [p.strip() for p in parts if p.strip()]

            # original bbox width
            xs = [p[0] for p in bbox]
            start = min(xs)
            end = max(xs)

            width = (end - start) / max(len(parts), 1)

            # 🔥 create fake split boxes
            for i, part in enumerate(parts):
                fake_bbox = [
                    [start + i * width, 0],
                    [start + (i + 1) * width, 0],
                    [start + (i + 1) * width, 0],
                    [start + i * width, 0]
                ]
                new_cells.append((fake_bbox, part))

        else:
            new_cells.append((bbox, text))

    # re-sort after split
    cells = sorted(new_cells, key=lambda c: np.mean([p[0] for p in c[0]]))

    # ===============================
    # 🔥 STEP 3: NORMAL COLUMN DETECTION
    # ===============================
    x_ranges = []
    for bbox, text in cells:
        xs = [p[0] for p in bbox]
        x_ranges.append((min(xs), max(xs)))

    col_positions = []

    for i in range(len(x_ranges)):
        start, end = x_ranges[i]
        center = (start + end) / 2
        col_positions.append(center)

        # 🔥 FIX: Only insert phantom columns for MATRIX_TABLE
        if table_type == "MATRIX_TABLE" and i < len(x_ranges) - 1:
            next_start, _ = x_ranges[i + 1]
            gap = next_start - end
            if gap > 120:
                extra_cols = int(gap // 120)
                for k in range(extra_cols):
                    fake_center = end + (k + 1) * (gap / (extra_cols + 1))
                    col_positions.append(fake_center)
        # For all other table types: NO phantom columns, trust actual text positions

    col_positions = sorted(col_positions)
    return col_positions

# FIND and REPLACE the entire map_row_to_columns function:

def map_row_to_columns(row_cells, col_positions):
    row_data = [""] * len(col_positions)

    if len(col_positions) > 1:
        gaps = [col_positions[i+1] - col_positions[i] 
                for i in range(len(col_positions) - 1)]
        tolerance = max(min(gaps) / 2, 150)
    else:
        tolerance = 500

    for bbox, text in row_cells:
        cx = np.mean([p[0] for p in bbox])

        idx = min(range(len(col_positions)),
                  key=lambda i: abs(cx - col_positions[i]))

        if abs(cx - col_positions[idx]) > tolerance:
            continue

        # 🔥 CASE 1: "Row N" SUFFIX e.g. "1U817410(ASS|Row 1"
        # → strip suffix, inject Row N into next empty slot RIGHT
        row_n_suffix = re.search(r'\s*\|?\s*(Row\s*\d+)\s*$', text, re.I)
        if row_n_suffix and re.search(r'\S', text[:row_n_suffix.start()]):
            row_n_val = row_n_suffix.group(1)
            text = text[:row_n_suffix.start()].strip()
            for nxt in range(idx + 1, len(row_data)):
                if not row_data[nxt]:
                    row_data[nxt] = row_n_val
                    break

        # 🔥 CASE 2: "Row N" PREFIX e.g. "Row 1 PRE" or "Row 1 155"
        # → strip prefix, inject Row N into nearest empty slot LEFT
        elif re.match(r'^(Row\s*\d+)\s+\S', text, re.I):
            row_n_prefix = re.match(r'^(Row\s*\d+)\s+(.+)$', text, re.I)
            if row_n_prefix:
                row_n_val = row_n_prefix.group(1)
                text = row_n_prefix.group(2).strip()
                for prv in range(idx - 1, -1, -1):
                    if not row_data[prv]:
                        row_data[prv] = row_n_val
                        break

        # 🔥 CASE 3: "Row N" merged directly with value digits — no space
        # e.g. "Row 1309" = OCR merged "Row 1" and "309" without space
        elif re.match(r'^Row\s*([1-9])(\d+)(.*)$', text, re.I):
            m = re.match(r'^Row\s*([1-9])(\d+)(.*)$', text, re.I)
            if m:
                row_n_val = 'Row ' + m.group(1)
                remaining = (m.group(2) + m.group(3)).strip()
                # Row N value stays AT current idx (it's the Row 1 column)
                row_data[idx] = row_n_val
                # Remaining digit goes to next empty slot to the RIGHT (PRE column)
                for nxt in range(idx + 1, len(row_data)):
                    if not row_data[nxt]:
                        row_data[nxt] = remaining
                        break
                continue  # skip normal assignment below

        if row_data[idx]:
            row_data[idx] += " " + text
        else:
            row_data[idx] = text

    return row_data

def build_table_from_ocr(ocr_result, y_tol=12):

    # ===============================
    # STEP 1: GROUP INTO ROWS
    # ===============================
    rows = []

    for bbox, text, conf in ocr_result:
        cy = np.mean([p[1] for p in bbox])

        placed = False
        for r in rows:
            if abs(r["y"] - cy) < y_tol:
                r["cells"].append((bbox, text))
                placed = True
                break

        if not placed:
            rows.append({"y": cy, "cells": [(bbox, text)]})

    rows.sort(key=lambda r: r["y"])

    # print("\n[DEBUG] TOTAL ROWS:", len(rows))


    # ===============================
    # STEP 3: BUILD TABLES
    # ===============================
    tables = []
    sparse_row_count = 0
    SPARSE_CLOSE_THRESHOLD = 3
    current_table = []
    current_table_type = None
    col_positions = None

    for r in rows:

        r["cells"].sort(key=lambda c: np.mean([p[0] for p in c[0]]))

        # 🔥 STEP 1: get raw row text (NO mapping yet)
        raw_text = " ".join([t for _, t in r["cells"]]).lower()

        # 🔥 STOP TERMS & CONDITIONS TABLE
        if current_table_type:
            if (
                "terms and conditions" in raw_text
                or re.match(r"^\(\d+\)", raw_text)   # (1), (2), (3)
            ):
                if current_table:
                    tables.append((pd.DataFrame(current_table), current_table_type))
                current_table = []
                current_table_type = None
                col_positions = None
                sparse_row_count = 0
                continue


        raw_text = re.sub(r"(estimated)(cost)", r"\1 \2", raw_text)

        # 🔥 ADD THIS BLOCK RIGHT HERE
        raw_text = re.sub(r'([a-z])([A-Z])', r'\1 \2', raw_text)
        raw_text = raw_text.replace("estimatedcost", "estimated cost")
        raw_text = raw_text.replace("shippinginstructions", "shipping instructions")
        raw_text = raw_text.replace("packinginstructions", "packing instructions")
        raw_text = raw_text.replace("samplinginstructions", "sampling instructions")

        # print("[DEBUG] RAW:", raw_text)

        # 🔥 skip obvious noise BEFORE processing
        NON_TABLE_WORDS = [
            "ordered by", "ship to", "bill to",
            "shipping method", "account number",
            "requested ship date", "attachment file",
            "customer reference"
            # ❌ REMOVE "order description"
        ]

        # 🔥 Only skip if NOT a table header
        if any(w in raw_text for w in NON_TABLE_WORDS) and not detect_table_type(raw_text):
            continue

        # 🔥 STEP 2: detect header FIRST
        table_type = detect_table_type(raw_text)

        if table_type:

            # print(f"\n[DEBUG] NEW TABLE DETECTED: {table_type}")

            if current_table:
                tables.append((pd.DataFrame(current_table), current_table_type))
                current_table = []
                sparse_row_count = 0


            current_table_type = table_type

            # ✅ CRITICAL: detect columns FROM HEADER ONLY
            col_positions = detect_columns_from_header(r["cells"], table_type=current_table_type)


            # print("[DEBUG] LOCAL COLUMNS:", col_positions)

        # 🔥 STEP 3: map ONLY AFTER columns are known
        if current_table_type and col_positions:

            # 🔥 SECTION STOP — close PRODUCT_SPEC_TABLE at remarks / 備注
            # (MATRIX_TABLE is already closed by new-table-type detection above)
            SECTION_STOP_WORDS = {
                "PRODUCT_SPEC_TABLE": ["remarks", "備注", "remark"],
            }
            stop_words = SECTION_STOP_WORDS.get(current_table_type, [])
            if stop_words and any(w in raw_text for w in stop_words):
                if current_table:
                    tables.append((pd.DataFrame(current_table), current_table_type))
                    current_table = []
                    current_table_type = None
                    col_positions = None
                    sparse_row_count = 0  

                continue

            mapped_row = map_row_to_columns(r["cells"], col_positions)

            # print("[DEBUG] ROW:", mapped_row)

            non_empty = sum(bool(x) for x in mapped_row)

            SPARSE_TABLE_TYPES = {"PRODUCT_SPEC_TABLE"}
            min_cells = 1 if current_table_type in SPARSE_TABLE_TYPES else 3

            first_val = mapped_row[0].strip()
            # Generic: a section-title row has multi-word text with NO digits
            # e.g. "Color/Size Summary", "Remarks" — never a data fragment
            _is_section_title = (
                bool(first_val) and
                ' ' in first_val and
                not any(c.isdigit() for c in first_val)
            )

            # 🔥 "Page N of N" is a page marker, never a data fragment
            _is_page_marker = bool(
                re.search(r'\bpage\s+\d+\s+of\s+\d+\b', first_val.lower())
            )

            # 🔥 Total/summary rows: col 0 empty but numeric values exist (e.g. total(PCS) row)
            _is_mat_total_row = (
                current_table_type == "MATRIX_TABLE" and
                not first_val and
                any(
                    re.fullmatch(r'[\d\.,\|]+\d[\d\.,\|]*', v.strip())
                    for v in mapped_row[1:] if v.strip()
                )
            )
            # 🔥 Known section boundary keywords — never data fragments
            _is_known_section = bool(
                re.search(r'\b(remarks?|summary|color/size|vendor|buyer|authorized|confirmed|remark)\b', first_val.lower())
            )

            is_mat_cont = (
                current_table_type == "MATRIX_TABLE" and
                bool(first_val) and
                not _is_section_title and
                not _is_page_marker and
                not _is_known_section and  
                all(
                    not re.fullmatch(r'\d+\.?\d*', v.strip())
                    for v in mapped_row[1:]
                )
            )

            # 🔥 BREAK TABLE if weak row AFTER data started
            if non_empty < min_cells and not is_mat_cont and not _is_mat_total_row:
                sparse_row_count += 1

                if sparse_row_count >= SPARSE_CLOSE_THRESHOLD and current_table:
                    tables.append((pd.DataFrame(current_table), current_table_type))
                    current_table = []
                    current_table_type = None
                    col_positions = None
                    sparse_row_count = 0
                continue

            sparse_row_count = 0         
            current_table.append(mapped_row)
    # ===============================
    # FINAL FLUSH
    # ===============================
    if current_table:
        tables.append((pd.DataFrame(current_table), current_table_type))

    # ===============================
    # CLEAN TABLES
    # ===============================
    clean_tables = []

    for idx, (df, df_table_type) in enumerate(tables):

        # print(f"\n==============================")
        # print(f"[DEBUG] PROCESSING TABLE {idx}")
        # print(df)
        # print("==============================")

        if df.empty:
            # print("[DEBUG] Skipped: Empty DataFrame")
            continue

        # 🔥 Skip header-only tables (no data rows)
        if len(df) < 2:
            # print("[DEBUG] Skipped: Header-only table (no data rows)")
            continue

        # ===============================
        # 🔥 SAFE HEADER FIX
        # ===============================
        if len(df) > 1:

            header = [str(c).strip() for c in df.iloc[0]]

            # print("[DEBUG] RAW HEADER:", header)

            valid_count = sum(1 for h in header if h)

            # print("[DEBUG] VALID HEADER COUNT:", valid_count)

            # 🔥 PRODUCT_SPEC_TABLE is a 2-column table → only 2 headers filled
            min_valid = 2 if df_table_type == "PRODUCT_SPEC_TABLE" else 3

            if valid_count >= min_valid:

                df.columns = header
                df = df[1:].reset_index(drop=True)

                # print("[DEBUG] ✅ HEADER APPLIED")

                if df_table_type == "MATRIX_TABLE" and len(df) > 1:
                    orig_columns = list(df.columns)

                    # 🔥 FIX: Use integer column positions to avoid pandas crash
                    # when duplicate column names (e.g. three '' cols) are present.
                    # pd.DataFrame(list_of_Series) raises ValueError on duplicate index.
                    df.columns = range(len(df.columns))
                    first_col = 0  # integer position of batch number/color

                    def is_continuation(r):
                        val = str(r[first_col]).strip()
                        if not val:
                            return False
                        # 🔥 Don't absorb section-title rows like "Color/Size Summary"
                        if re.search(r'\b(summary|total|remarks|color/size)\b', val.lower()):
                            return False
                        # A continuation row has NO purely numeric values in any other column
                        other_cols = [c for c in df.columns if c != first_col]
                        return all(
                            not re.fullmatch(r'\d+\.?\d*', str(r[c]).strip())
                            for c in other_cols
                        )

                    merged_rows = []
                    i = 0
                    while i < len(df):
                        row = df.iloc[i].copy()

                        # 🔥 Pre-consolidate: if col 0 is empty on a data row,
                        # move text from adjacent phantom columns into col 0.
                        # Handles OCR placing multi-line cell text in phantom col
                        # instead of the named col (e.g. color table).
                        if not str(row[first_col]).strip():
                            row_has_nums = any(
                                re.fullmatch(r'\d+\.?\d*', str(row[c]).strip())
                                for c in df.columns
                            )
                            if row_has_nums:
                                for c in df.columns:
                                    if c == first_col:
                                        continue
                                    val = str(row[c]).strip()
                                    # Move only non-numeric, non-currency text
                                    if (val and
                                        not re.fullmatch(r'\d+\.?\d*', val) and
                                        not re.fullmatch(r'[A-Z]{2,3}', val)):
                                        row[first_col] = val
                                        row[c] = ''
                                        break

                        j = i + 1

                        while j < len(df) and is_continuation(df.iloc[j]):
                            row[first_col] = str(row[first_col]).strip() + " " + str(df.iloc[j][first_col]).strip()
                            j += 1
                        merged_rows.append(list(row))   # ← store as plain list, NOT Series
                        i = j

                    # Reconstruct with plain lists — zero risk of duplicate-index crash
                    df = pd.DataFrame(merged_rows, columns=orig_columns)
                    # print(f"[DEBUG] Merged multi-line batch/color rows: {len(df)} rows remaining")
                # ===============================
                # 🔥 FIX MERGED HEADER (FINAL FIX)
                # ===============================
                new_cols = []
                split_map = {}

                for col_idx, col in enumerate(df.columns):

                    c = str(col).lower().replace(" ", "")

                    if "estimatedcostshippinginstructionspackinginstructionssamplinginstructions" in c:
                        split_cols = [
                            "Estimated Cost",
                            "Shipping Instructions",
                            "Packing Instructions",
                            "Sampling Instructions"
                        ]
                        new_cols.extend(split_cols)
                        split_map[col_idx] = split_cols
                    else:
                        new_cols.append(col)

                # 🔥 APPLY SPLIT ONLY IF NEEDED
                if split_map:

                    # print("[DEBUG] 🔥 FIXING MERGED HEADER")

                    expanded_df = pd.DataFrame()

                    for i, col in enumerate(df.columns):

                        if i in split_map:
                            for new_col in split_map[i]:
                                expanded_df[new_col] = df.iloc[:, i]
                        else:
                            expanded_df[col] = df.iloc[:, i]

                    df = expanded_df

            else:
                df.columns = [f"col_{i}" for i in range(len(df.columns))]
                # print("[DEBUG] ⚠️ FALLBACK HEADER USED")

        # ===============================
        # 🔥 REMOVE EMPTY COLUMNS
        # ===============================
        # ===============================
        # 🔥 SAFE COLUMN CLEANUP (DO NOT BREAK STRUCTURE)
        # ===============================

        before_cols = df.shape[1]

        # replace empty with NaN (temporary)
        df = df.replace("", np.nan)

        # 🔥 ONLY drop columns that are COMPLETELY empty
        df = df.dropna(axis=1, how='all')

        # restore empty strings
        df = df.fillna("")

        after_cols = df.shape[1]

        # print(f"[DEBUG] Columns before cleanup: {before_cols}, after: {after_cols}")

        # ===============================
        # 🔥 REMOVE INDEX COLUMN
        # ===============================
        if not df.empty and all(str(x).strip().isdigit() for x in df.iloc[:, 0]):
            df = df.iloc[:, 1:]
            # print("[DEBUG] Removed index column")

        # print("\n[DEBUG] FINAL TABLE:")
        # print(df)
        

        clean_tables.append(df)

    final_tables = clean_tables.copy()

    # print("\n[DEBUG] TOTAL TABLES:", len(final_tables))

    return final_tables



NIKE_STOP_KEYS = [
    "order date", "your order number", "your order numbe",
    "shipping address", "contact", "phone", "fax",
    "ship via", "ac no", "nike im#",
    "colourway", "sizematrix#",
    "made in", "fit modifier(optional)", "fit modifier",
    "order for", "season code",
    "style", "fabric im#",
    "tot quantity", "tot. quantity",
    "moq",
    "vendor name", "vendor address", "vendor phone no",
    "vendor fax no", "vendor contact person",
    "delivery loc. address",
    "create date", "version", "amendment date", "page of",
    "payment terms", "currency", "vendor discount", "cash discount",
    "delivery date", "production fty", "purch. group",
    "test requirement", "garment date", "loading date",
    "customer style no", "gmt qty", "total quantity", "total amount",
    "tel", "email", "item remarks",
    "terms and conditions", "surcharge", "net amount",
    "garment wash", "remarks", "prepared by",
    # Keep "care code", "content code" OUT of stop_keys so they are extracted
]


def extract_tables(text, ocr_result=None):

    tables = []   
    layout_tables = []

    # 🔥 ADD FUNCTION HERE
    def is_layout_table_usable(layout_tables):
        if not layout_tables:
            return False

        for df in layout_tables:

            if df is None or df.empty:
                continue

            amount_col = None
            for col in df.columns:
                if "amount" in col.lower():
                    amount_col = col
                    break

            if not amount_col:
                continue

            data_df = df.iloc[:-1] if len(df) > 1 else df

            missing = data_df[amount_col].astype(str).str.strip().eq("").sum()

            if missing >= 3:
                # print(f"[LAYOUT INVALID] Missing Amounts: {missing}")
                return False

            return True

        return False

    # ---- OCR layout table detection ----
    if ocr_result:

        dfs = build_table_from_ocr(ocr_result)

        if dfs:
            for df in dfs:

                # 🔥 CHECK IF BROKEN
                amount_col = None
                for col in df.columns:
                    if "amount" in col.lower():
                        amount_col = col
                        break

                is_broken = False

                if amount_col:
                    data_df = df.iloc[:-1] if len(df) > 1 else df
                    missing = data_df[amount_col].astype(str).str.strip().eq("").sum()

                    if missing >= 6:
                        # print(f"[SKIP LAYOUT TABLE] Broken (missing {missing} Amounts)")
                        is_broken = True

                if not is_broken:
                    # print("\n==============================")
                    # print("[TABLE DETECTED : LAYOUT OCR TABLE]")
                    # print(df)
                    # print("==============================\n")

                    layout_tables.append(df)

 
    ITEM_TABLE_HEADERS = [
        "Color",
        "Amount",
        "Item No.S0",
        "Mat'l Code",
        "Unit Price",
        "Quantity/UM"
    ]

    # -------------------------------------------------
    # 1️⃣ NORMALIZE TEXT
    # -------------------------------------------------

    if "\n" not in text:
        text = re.sub(r'(Customer Item Number)', r'\n\1', text)
        text = re.sub(r'(Version)', r'\n\1', text)
        text = re.sub(r'(Vendor:)', r'\n\1', text)
        text = re.sub(r'(Web Order)', r'\n\1', text)

    lines = [clean(l) for l in text.split("\n")]

    # -------------------------------------------------
    # 2️⃣ CUSTOMER INFO TABLE
    # -------------------------------------------------

    info_rows = []

    m = re.search(r'Customer Item Number[:\.\s]*([A-Z0-9\-]+)', text, re.I)
    if m:
        info_rows.append({
            "Field": "Customer Item Number",
            "Value": m.group(1).strip()
        })

    versions = re.findall(r'Version\s+(English version)', text, re.I)
    for v in versions:
        info_rows.append({
            "Field": "Version",
            "Value": v.strip()
        })

    m = re.search(r'Vendor[:\s]*(.*?)\s*Web Order', text, re.I)
    if m:
        info_rows.append({
            "Field": "Vendor",
            "Value": m.group(1).strip()
        })

    m = re.search(r'Web Order\s*#[:\s]*([A-Z0-9]+)', text, re.I)
    if m:
        info_rows.append({
            "Field": "Web Order #",
            "Value": m.group(1).strip()
        })

    if info_rows:
        df_info = pd.DataFrame(info_rows)

        # print("\n==============================")
        # print("[TABLE DETECTED : CUSTOMER INFO]")
        # print(df_info)
        # print("==============================\n")

        tables.append(df_info)

    # -------------------------------------------------
    # 3️⃣ PAGE-2 REGEX TABLE
    # -------------------------------------------------

    rows = []
    pending_row = None

    pattern = re.compile(
        r'(?:NO\s*(\d+)|(\d+)\s*NO)?\s*'
        r'(?:BBG\s*S271\s*SMS\s*MEN\s*)?'
        r'([A-Z\s]{3,}\d{4,})\s*'
        r'(\d+)',
        re.I
    )

    for m in pattern.finditer(text):

        line_no = m.group(1) or m.group(2)
        style = m.group(3).replace(" ", "")
        qty = int(m.group(4))

        if not re.match(r'^[A-Z]{3,6}\d{5,6}$', style):
            continue

        if line_no:
            line_no = int(line_no)

            if pending_row:
                if rows:
                    pending_row["Line #"] = rows[-1]["Line #"] + 1
                else:
                    pending_row["Line #"] = 1
                rows.append(pending_row)
                pending_row = None

            rows.append({
                "Line #": line_no,
                "CE & UKCA Mark": "NO",
                "Cut": "BBG S271 SMS_MEN",
                "Style": style,
                "Utah Sterilization Permit No.": "",
                "Quantity": qty
            })

        else:
            pending_row = {
                "Line #": None,
                "CE & UKCA Mark": "NO",
                "Cut": "BBG S271 SMS_MEN",
                "Style": style,
                "Utah Sterilization Permit No.": "",
                "Quantity": qty
            }

    if pending_row:
        if rows:
            pending_row["Line #"] = rows[-1]["Line #"] + 1
        else:
            pending_row["Line #"] = 1
        rows.append(pending_row)

    # Avoid false single-row detections
    if len(rows) >= 2:

        df = pd.DataFrame(rows)
        df = df.sort_values("Line #")

        df = df[
            [
                "Line #",
                "CE & UKCA Mark",
                "Cut",
                "Style",
                "Utah Sterilization Permit No.",
                "Quantity",
            ]
        ]

        m = re.search(r"Total\s*Quantity[:\s]*([0-9]+)", text, re.I)

        if m:
            total_qty = int(m.group(1))
        else:
            total_qty = df["Quantity"].sum()

        total_row = {
            "Line #": "TOTAL",
            "CE & UKCA Mark": "",
            "Cut": "",
            "Style": "",
            "Utah Sterilization Permit No.": "",
            "Quantity": total_qty,
        }

        df = pd.concat([df, pd.DataFrame([total_row])], ignore_index=True)

        tables.append(df)

    # -------------------------------------------------
    # Continue with existing logic
    # -------------------------------------------------

    # Table Type 1 state
    sizes, qtys = [], []
    mode = None

    # Table Type 2 state
    item_rows = []
    item_mode = False
    
    # Store OCR bounding boxes and texts for distance analysis
    ocr_boxes = []
    ocr_texts = []
    if ocr_result:
        ocr_boxes = [b for (b, t, c) in ocr_result]
        ocr_texts = [t.strip() for (b, t, c) in ocr_result]

    # ========== TABLE TYPE 1 FUNCTIONS (Size Range Matrix) ==========
    
    def is_size_header(line):
        l = line.lower().replace(" ", "")
        return ("sizerange" in l or "sizeranqe" in l or "sizernge" in l or 
                "slzerange" in l or "sizerenge" in l)

    def is_qty_header(line):
        l = line.lower().replace(" ", "")
        if "tot" in l or "total" in l:
            return False
        return ("qty" in l or "quant" in l or "quantity" in l or 
                "quantty" in l or "quantily" in l)
    
    def extract_sizes(line):
        line = line.replace(" ", "").replace("-", "").upper()
        alpha_sizes = re.findall(
            r"\b(?:XS|S|M|L|XL|XXL|XXXL|XXXXL|XXXXXL|SXL|LXL|XLL)\b", line
        )
        numeric_sizes = re.findall(r"\b\d{1,2}XL(?:-?T)?\b", line)
        return alpha_sizes + numeric_sizes
    
    def is_single_size(line):
        cleaned = line.replace(" ", "").replace("-", "").upper()
        single_size_pattern = r"^(?:XS|SX|S|M|L|XL|XXL|XXXL|XXXXL|XXXXXL|SXL|2XL|3XL|3XI|4X|4XL|5XL|2XLT|XL-)$"
        return bool(re.match(single_size_pattern, cleaned))
    
    def normalize_size(size):
        size = size.upper().replace(" ", "").replace("-", "")
        size_map = {
            "XXL": "2XL", "XXXL": "3XL", "SX": "XS", "3XI": "3XL",
            "XXXXL": "4XL", "4X": "4XL", "XXXXXL": "5XL", "SXL": "5XL",
            "5X": "5XL", "XL-": "2XL-T", "2XLT": "2XL-T", "XXLT": "2XL-T"
        }
        return size_map.get(size, size)
    
    def validate_and_fill_sizes(detected_sizes):
        normalized = [normalize_size(s) for s in detected_sizes]
        detected_has_5XL = "5XL" in normalized
        detected_has_2XL_T = "2XL-T" in normalized
        
        STATIC_BASE = ["XS", "S", "M", "L", "XL", "2XL", "3XL", "4XL"]
        dynamic_static = STATIC_BASE.copy()
        if detected_has_5XL:
            dynamic_static.append("5XL")
        if detected_has_2XL_T:
            dynamic_static.append("2XL-T")
        
        present_indices = []
        for size in normalized:
            if size in dynamic_static:
                present_indices.append(dynamic_static.index(size))
        
        if not present_indices:
            return normalized
        
        min_idx = min(present_indices)
        max_idx = max(present_indices)
        complete_sizes = dynamic_static[min_idx:max_idx + 1]
        return complete_sizes
    
    # ========== TABLE TYPE 2 FUNCTIONS (Item Details List) ==========
    def norm(s):
        return (
            s.lower()
            .replace("'", "")
            .replace(".", "")
            .replace("/", "")
            .replace(" ", "")
            .strip()
        )

    def is_item_table_header(line):
        l = norm(line)
        header_keywords = [
            "itemnos0", "itemno", "matlcode", "color",
            "quantityum", "quantity", "unitprice", "price", "amount"
        ]
        matches = sum(1 for kw in header_keywords if kw in l)
        
        # Chinese docs use build_table_from_ocr so need higher bar
        # English docs need lower bar to catch item tables
        has_chinese = contains_chinese(line)
        threshold = 3 if has_chinese else 2
        
        return matches >= threshold

    def is_valid_item_row_line(text):

        t = text.strip()
        tl = t.lower()

        # Ignore column artifacts
        if t in ["/Size()", "Size()", "/size()"]:
            return False

        # Ignore small numeric noise
        t_clean = t.replace(" ", "")
        if t_clean.isdigit() and len(t_clean) <= 5 and len(t_clean) != 4:
            return False

        # Ignore long descriptive lines
        if len(t.split()) >= 5 and not any(c.isdigit() for c in t[-5:]):
            return False

        # Allow material names like Generic even without digits
        if not any(char.isdigit() for char in t):
            if not any(w in tl for w in ["generic", "gener", "gene"]):
                return False

        return True

    
    def is_item_no_pattern(text):
        text_clean = text.strip()
        return bool(
            re.match(r'^[0-9]{5,}$', text_clean) or
            re.match(r'^[A-Z0-9]{7,}$', text_clean)
        )
    
    # ========== COMMON UTILITY FUNCTIONS ==========
    
    def get_bbox_distances(start_text, values):
        # print("values :", values)
        if not ocr_texts or not values:
            return []
        # print("Calculating bbox distances for values:", values)
        # print("OCR texts:", start_text)
        remaining_values = deque(values)  # preserve order, allow duplicates
        ordered = []
        # print("ocr_texts :", ocr_texts)
        for i, text in enumerate(ocr_texts):
            if remaining_values and text == remaining_values[0]:
                x = i - 1
                # print(f"Found '{text}' in OCR at index {i}, adjusted index: {x}, OCR text at adjusted index: {ocr_texts[x] if 0 <= x < len(ocr_texts) else 'OUT'}")
                ordered.append((x, text))
                #print(f"OCR index: {i}, adjusted index: {x}, matched text: {text}")
                remaining_values.popleft()



        # Need at least 2
        if len(ordered) < 2:
            #print(f"Not enough ordered values ({len(ordered)}), need at least 2")
            return []

        distances = []
        for i in range(len(ordered) -1):  # pairwise distances
            # print("re",ordered)
            idx1, text1 = ordered[i]
            idx2, text2 = ordered[i + 1]
            # print(f"Calculating distance between '{text1}' (idx {idx1}) and '{text2}' (idx {idx2})")
            
            # Bounds check
            if idx1 < 0 or idx1 >= len(ocr_boxes) or idx2 < 0 or idx2 >= len(ocr_boxes):
                #print(f"Index out of bounds: idx1={idx1}, idx2={idx2}, len={len(ocr_boxes)}")
                continue

            box_last = ocr_boxes[idx1]
            box_next = ocr_boxes[idx2]

            x_coords_prev = [pt[0] for pt in box_last]
            x_coords_next = [pt[0] for pt in box_next]

            right_edge_prev = max(x_coords_prev)
            left_edge_next = min(x_coords_next)

            final_dist = abs(left_edge_next - right_edge_prev)

            distances.append(final_dist)

            #print(f"Distance between '{text1}' and '{text2}': {dist:.1f}px")

        # Compute last distance also
        last_idx, last_text = ordered[-1]
        # print(f"Calculating final distance for last value '{last_text}' at index {last_idx}")

       # the final distance: last value → its immediate next OCR box
        if last_idx + 1 < len(ocr_boxes):
            c_last = bbox_center(ocr_boxes[last_idx])
            c_next = bbox_center(ocr_boxes[last_idx + 1])
            final_dist = np.linalg.norm(c_last - c_next)
            distances.append(final_dist)
           # print(f"Final distance from '{last_text}' to next box: {final_dist:.1f}px")
        

        #print(f"Total distances calculated: {len(distances)}")
        #print(f"Distance values: {[f'{d:.1f}' for d in distances]}")
        return distances
    


    def map_values_to_headers(headers, values, distances):
        # print("headers :", headers)
        # print("values :", values)
        # print("distances :", distances)

        result = {h: "" for h in headers}
        header_index = 0
        value_index = 0
    
        if not distances or not values:
            return result
    
        # Detect base column width
        small_gaps = [d for d in distances if d < 120]
        base_width = statistics.median(small_gaps) if small_gaps else 70
    
        # -------------------------
        # 🟢 START GAP (FINAL FIX)
        # -------------------------
        first_gap = distances[0]
        start_skip = max(0, int(first_gap / base_width + 0.1) - 3)
    
        header_index += start_skip
    
        # Assign first value
        if header_index < len(headers):
            result[headers[header_index]] = values[value_index]
            value_index += 1
            header_index += 1
    
        # -------------------------
        # 🟡 MIDDLE + END
        # -------------------------
        for gap in distances[1:]:
        
            if value_index >= len(values):
                break
            
            skip_count = max(0, int(gap // base_width) - 1)
    
            header_index += skip_count
    
            if header_index >= len(headers):
                break
            
            result[headers[header_index]] = values[value_index]
            # print(f"Assigning value '{values[value_index]}' to header '{headers[header_index]}' with gap {gap:.1f}px (skip {skip_count})")
    
            value_index += 1
            header_index += 1
    
        return result
    


    # def extract_size_numbers(line):

    #     nums = re.findall(r"\d+(?:\.\d+)?", line)

    #     return nums



    stop_keys = [k.lower() for k in NIKE_STOP_KEYS]

    def is_stop(line):
        l = line.lower().replace(" ", "")
        return any(k.replace(" ", "") in l for k in stop_keys)

    # 🔥 ADD HERE
    def is_table_header(line):
        l = line.lower()

        return (
            "batch number" in l and "row" in l and "total" in l
        ) or (
            "pre" in l and "nb" in l and "0-3m" in l
        )
    
    def flush_size_table():
        """Flush Table Type 1 (Size Range Matrix)"""
        if not sizes or not qtys:
            return
        
        complete_sizes = validate_and_fill_sizes(sizes)
        distances = get_bbox_distances("quantity", qtys) if ocr_boxes else []
        value_map = map_values_to_headers(complete_sizes, qtys, distances)
        
        clean_rows = []
        for size in complete_sizes:
            qty = value_map.get(size, "")
            clean_rows.append((size, qty))
        
        if clean_rows:
            df = pd.DataFrame(clean_rows, columns=["Size range", "Quantity"])
            tables.append(df)
        
        sizes.clear()
        qtys.clear()
    
    def flush_item_table():
        """Flush Table Type 2 (Item Details List)"""
        if not item_rows:
            return
        
        # 🔥 FIXED CONDITION (SAFE)
        if is_layout_table_usable(layout_tables):
            # print("[REGEX ITEM TABLE] Skipped — layout table is valid.")
            item_rows.clear()
            return
        
        # print("[REGEX ITEM TABLE] Using regex fallback (layout broken).")
        
        df = pd.DataFrame(item_rows)
        
        for col in ITEM_TABLE_HEADERS:
            if col not in df.columns:
                df[col] = ""
        
        df = df[ITEM_TABLE_HEADERS]
        
        if not df.empty:
            # print("\n==============================")
            # print("[TABLE DETECTED : REGEX ITEM TABLE]")
            # print(df)
            # print("==============================\n")

            tables.append(df)
        
        item_rows.clear()
    
#main
    last_unit_price = None

    current_item_values = []
    remarks_rows = []
    remarks_mode = False

    for line in lines:
        cleaned = clean(line)

        # ----------------------------
        # REMARKS TABLE DETECTION
        # ----------------------------
        if re.search(r'(remarks|備注)', cleaned.lower()):
            # print("🔥 REMARKS MODE TRIGGERED:", cleaned)
            remarks_mode = True
            current_key = None
            continue

        
        if remarks_mode:

            line = cleaned.strip()

            # ----------------------------
            # STOP CONDITION (safe)
            # ----------------------------
            # EXIT only if it's clearly a TABLE HEADER (not sentence)
            # STOP CONDITION
            if is_table_header(line):
                # print("🛑 EXITING REMARKS MODE at:", line)
                remarks_mode = False

                if remarks_rows:
                    from collections import OrderedDict
                    merged_remarks = OrderedDict()
                    for field, value in remarks_rows:
                        if field in merged_remarks:
                            merged_remarks[field] = merged_remarks[field] + " | " + value
                        else:
                            merged_remarks[field] = value

                    df = pd.DataFrame(
                        [[k, v] for k, v in merged_remarks.items()],
                        columns=["Field", "Value"]
                    )

                    # print("\n==============================")
                    # print("[TABLE DETECTED : REMARKS TABLE]")
                    # print(df)
                    # print("==============================\n")

                    tables.append(df)
                    remarks_rows = []

                continue   # ← must be here, inside is_table_header block

            # ----------------------------
            # EMPTY LINE = END KEY
            # ----------------------------
            if not line:
                current_key = None
                continue

            # ----------------------------
            # FORCE SAMPLE ADDRESS
            # ----------------------------
            if "sample please help send" in line.lower():
                current_key = "Sample Address"
                remarks_rows.append([current_key, line])
                continue

            if current_key == "Sample Address":
                remarks_rows.append([current_key, line])
                continue

            # ----------------------------
            # KEY ONLY (Description:)
            # ----------------------------
            if re.match(r'.+[:：]\s*$', line):
                current_key = re.sub(r'[:：]', '', line).strip()
                continue

            # ----------------------------
            # KEY : VALUE
            # ----------------------------
            if ":" in line:

                k, v = line.split(":", 1)
                k = k.strip()
                v = v.strip()

                current_key = k

                if v == "-" or not v:
                    continue

                # 🔥 PO FIX
                if k.lower() == "po":

                    num = re.search(r'\d+', v)
                    if num:
                        remarks_rows.append(["PO", num.group()])

                    if "for" in v.lower():
                        val = re.sub(r'(?i)for', '', v).strip()
                        remarks_rows.append(["FOR", val])

                    continue

                # 🔥 CRD FIX
                if "crd" in k.lower():

                    parts = re.findall(r'(\d+-\d+)[^\d]*Q(\d)', v)

                    if parts:
                        for m, q in parts:
                            remarks_rows.append(["CRD", f"{m}moon: Q{q}"])
                    else:
                        remarks_rows.append(["CRD", v])

                    continue

                remarks_rows.append([current_key, v])
                continue

            # ----------------------------
            # MULTILINE VALUE
            # ----------------------------
            if current_key:

                # FTY ID fix
                if "fty id" in line.lower():
                    val = re.sub(r'FTY ID\s*(is)?', '', line, flags=re.I).strip()
                    remarks_rows.append(["FTY ID", val])
                    continue

                # CRD separate
                if "crd" in line.lower():

                    parts = re.findall(r'(\d+-\d+)[^\d]*Q(\d)', line)

                    if parts:
                        for m, q in parts:
                            remarks_rows.append(["CRD", f"{m}moon: Q{q}"])
                    else:
                        remarks_rows.append(["CR", line])

                    continue

                # numbered lines
                if re.match(r'^\d+\.', line):
                    val = re.sub(r'^\d+\.\s*', '', line)
                    remarks_rows.append(["Remarks", val])
                    current_key = "Remarks"
                    continue

                # please select
                if "please select" in line.lower():
                    remarks_rows.append(["Remarks", line])
                    current_key = "Remarks"
                    continue

                remarks_rows.append([current_key, line])
                continue

            # ----------------------------
            # FALLBACK
            # ----------------------------
            if re.match(r'^\d+\.', line):
                val = re.sub(r'^\d+\.\s*', '', line)
                remarks_rows.append(["Remarks", val])
                current_key = "Remarks"
                continue

            if "please select" in line.lower():
                remarks_rows.append(["Remarks", line])
                current_key = "Remarks"
                continue

            remarks_rows.append(["Text", line])
            continue

        # ---- FIX: Merge split OCR tokens like "Gener" + "ic"
        if cleaned.lower() in ["gener", "gene", "gen"]:
            last_split_token = cleaned.lower()
            continue

        if cleaned.lower() == "ic" and 'last_split_token' in locals():
            cleaned = last_split_token + cleaned.lower()  # -> generic
            del last_split_token
        # print("cleaned ocr text :", cleaned)

        if is_stop(cleaned):
            flush_size_table()
            item_mode = False
            mode = None
            continue


        # ==========================================================
        # TABLE TYPE 2 : ITEM DETAILS (HEADER DETECTION)
        # ==========================================================
        if is_item_table_header(cleaned):
            # ENTER item table ONLY ONCE
            if not item_mode:
                flush_size_table()
                flush_item_table()
                item_mode = True
                mode = None
                # print("DEBUG: ENTERED ITEM TABLE MODE")
            # If already inside item table, just ignore extra header lines
            continue

        if item_mode:

            # ✅ FIRST handle split (before validation)
            if cleaned.endswith("/") and current_item_values:
                # print(f"[SPLIT PART1] {cleaned}")
                pending_qty = cleaned
                continue

            if cleaned.strip().upper() in ["PC", "P C"]:
                # print(f"[SPLIT PART2] {cleaned}")

                if 'pending_qty' in locals():
                    cleaned = pending_qty + " " + cleaned.strip()
                    # print(f"[MERGED QTY] {cleaned}")
                    del pending_qty
                else:
                    continue  # ignore stray PC

            # ✅ THEN validate
            if not is_valid_item_row_line(cleaned):
                # print(f"[FILTERED] {cleaned}")
                continue

            # -------------------------------
            # Detect START of a new item row
            # -------------------------------
            item_value = None

            # 1️⃣ Original behaviour (KEEP THIS)
            if is_item_no_pattern(cleaned):
                item_value = cleaned
                # print(f"[ITEM DETECTED direct] {item_value}")

            # 2️⃣ Detect item number inside long OCR line
            else:
                item_match = re.search(r"\b[A-Z0-9]{7,}\b", cleaned)
                if item_match:
                    item_value = item_match.group()
                    # print(f"[ITEM DETECTED fallback] {item_value} | {cleaned}")

            # ------------------------------------------------
            # If item number found
            # ------------------------------------------------
            if item_value:

                # print(f"[START ROW] Item detected → {item_value}")
                # print(f"[CURRENT ROW STACK BEFORE] {current_item_values}")

                if current_item_values and (
                    "Quantity/UM" in current_item_values[-1] 
                    or "Amount" in current_item_values[-1]
                ):

                    # print("[FLUSHING PREVIOUS ROW] Quantity detected in previous row")

                    row = current_item_values.pop()

                    # print(f"[ROW BEFORE PROCESSING] {row}")

                    short_codes = row.pop("SHORT_CODES", [])

                    # print(f"[SHORT_CODES FOUND] {short_codes}")

                    if len(short_codes) >= 1 and not row.get("Mat'l Code"):
                        row["Mat'l Code"] = short_codes[0]
                        # print(f"[SET Mat'l Code FROM SHORT_CODES] {short_codes[0]}")

                    if len(short_codes) >= 2:
                        row["Color"] = short_codes[1]
                        # print(f"[SET Color FROM SHORT_CODES] {short_codes[1]}")

                    if "Unit Price" not in row and last_unit_price:
                        row["Unit Price"] = last_unit_price
                        # print(f"[FALLBACK UNIT PRICE] {last_unit_price}")

                    for h in ITEM_TABLE_HEADERS:
                        row.setdefault(h, "")

                    # print(f"[FINAL ROW APPENDED] {row}")

                    item_rows.append(row)

                # 🔹 Create new row
                row = {"Item No.S0": item_value}

                # print(f"[NEW ROW CREATED] {row}")

                # 🔹 Detect Generic in same line
                if "generic" in cleaned.lower():
                    row["Mat'l Code"] = "Generic"
                    # print("[GENERIC DETECTED IN LINE] Mat'l Code set to Generic")

                current_item_values.append(row)

                # print(f"[ROW STACK AFTER APPEND] {current_item_values}")

                continue
            # -------------------------------
            # Collect row values via REGEX
            # -------------------------------
            row_parts = {}

            # Quantity
            # Quantity
            # -----------------------
            # QUANTITY detection
            # -----------------------

            row_parts = {}

            # -------------------------
            # Amount (ex: 115.67)
            # -------------------------
            if re.fullmatch(r"\d+\.\d{2}", cleaned):
                row_parts["Amount"] = cleaned


            # -------------------------
            # Quantity (robust)
            # -------------------------
            qty_match = re.search(
                r"\d+(?:,\d{3})*\.\d{2}\s*/?\s*P\s*C",
                cleaned,
                re.I
            )

            if qty_match:
                # print(f"[QTY MATCHED] '{cleaned}'")
                row_parts["Quantity/UM"] = re.sub(r"\s+", " ", qty_match.group()).replace("P C", "PC")



            # -------------------------
            # Unit Price (ex: 75.60 / 1,000 PC)
            # -------------------------
            # elif re.search(r"\d+\.\d{2}\s*/\s*[1t][,\.]?000\s*PC", cleaned, re.I):
            #     row_parts["Unit Price"] = cleaned
            #     last_unit_price = cleaned
            # Unit Price
            # Unit Price (combined form)
            price_match = re.search(
                r'(\d+\.\d{2})\s*(?:/)?\s*[1t][,\.]?000\s*PC',
                cleaned,
                re.I
            )

            # Split OCR form
            price_part1 = re.fullmatch(r'\d+\.\d{2}', cleaned)
            price_part2 = re.search(r'[1t][,\.]?000\s*PC', cleaned, re.I)

            if price_match:
                unit_price = f"{price_match.group(1)} / 1,000 PC"
                row_parts["Unit Price"] = unit_price
                last_unit_price = unit_price

            elif price_part1:
                pending_price = cleaned

            elif price_part2 and 'pending_price' in locals():
                unit_price = f"{pending_price} / 1,000 PC"
                row_parts["Unit Price"] = unit_price
                last_unit_price = unit_price


            # -------------------------
            # Fix merged ItemNo + Generic
            # Example OCR: 6C2603027Generic
            # -------------------------
            merged = re.match(r'^([A-Z0-9]{6,})(generic)$', cleaned, re.I)

            if merged and current_item_values:
                item_no = merged.group(1)

                current_item_values[-1]["Item No.S0"] = item_no
                current_item_values[-1]["Mat'l Code"] = "Generic"

                continue


            # -------------------------
            # Generic material
            # -------------------------
            text_norm = cleaned.lower().replace(" ", "")

            if text_norm == "generic":
                row_parts["Mat'l Code"] = "Generic"

            # -------------------------
            # Mat'l Code
            # -------------------------
            elif (
                re.fullmatch(r"\d{4}", cleaned)
                or re.fullmatch(r"\d{2}\s\d{2}", cleaned)
                or re.fullmatch(r"[A-Z]{1,4}\d{3,}", cleaned)
            ):
                code = cleaned.replace(" ", "")

                if not current_item_values or current_item_values[-1].get("Mat'l Code") != "Generic":
                    row_parts["Mat'l Code"] = code
            # -------------------------
            # Item No (long alphanumeric)
            # Example:
            # 6V2603097
            # 6PS139236S139236MATCH800K
            # -------------------------
            elif re.fullmatch(r"[A-Z0-9]{7,}", cleaned):
                row_parts["Item No.S0"] = cleaned


            # -------------------------
            # Attach detected values
            # -------------------------
            if row_parts and current_item_values:
                current_item_values[-1].update(row_parts)

            # Store last token for split word detection (Generic etc.)
            if current_item_values:
                current_item_values[-1]["LAST_TOKEN"] = cleaned.lower().replace(" ", "")

            # -------------------------------
            # End of item table
            # -------------------------------
            if any(k in cleaned.lower() for k in [
                "total", "remarks", "netamount", "surcharge"
            ]):
                if current_item_values:

                    # print("[FLUSHING PREVIOUS ROW] New item detected")

                    row = current_item_values.pop()

                    short_codes = row.pop("SHORT_CODES", [])

                    if len(short_codes) >= 1 and not row.get("Mat'l Code"):
                        row["Mat'l Code"] = short_codes[0]

                    if len(short_codes) >= 2:
                        row["Color"] = short_codes[1]

                    if "Unit Price" not in row and last_unit_price:
                        row["Unit Price"] = last_unit_price

                    for h in ITEM_TABLE_HEADERS:
                        row.setdefault(h, "")

                    item_rows.append(row)
        # TABLE TYPE 1 : SIZE RANGE MATRIX
        if is_size_header(cleaned):
            flush_size_table()
            mode = "size"
            item_mode = False
            continue

        if is_qty_header(cleaned):
            if sizes and qtys:
                flush_size_table()
            mode = "qty"
            item_mode = False
            continue

        # COLLECT SIZES
        if mode == "size":
            vals = extract_sizes(cleaned)
            if vals:
                sizes.extend(vals)
            elif is_single_size(cleaned):
                normalized = normalize_size(cleaned)
                sizes.append(normalized)
            continue

        # COLLECT QUANTITIES
        if mode == "qty":
            raw_vals = re.findall(r"\b[0-9A-Za-z]{1,6}\b", cleaned)

            for v in raw_vals:
                if not v.isdigit():
                    flush_size_table()
                    mode = None
                    break

                qtys.append(v)
            continue

    # FINAL FLUSH
    if current_item_values:
        row = current_item_values.pop()

        short_codes = row.pop("SHORT_CODES", [])
        if len(short_codes) >= 1 and not row.get("Mat'l Code"):
            row["Mat'l Code"] = short_codes[0]
        if len(short_codes) >= 2:
            row["Color"] = short_codes[1]

        # 🔥 FALLBACK UNIT PRICE (ADD HERE)
        if "Unit Price" not in row and last_unit_price:
            row["Unit Price"] = last_unit_price

        for h in ITEM_TABLE_HEADERS:
            row.setdefault(h, "")

        item_rows.append(row)

    flush_size_table()
    flush_item_table()

    # ----------------------------
    # remarks table
    # ----------------------------
    if remarks_rows:
        from collections import OrderedDict

        merged_remarks = OrderedDict()
        for field, value in remarks_rows:
            if field in merged_remarks:
                merged_remarks[field] = merged_remarks[field] + " | " + value
            else:
                merged_remarks[field] = value

        df = pd.DataFrame(
            [[k, v] for k, v in merged_remarks.items()],
            columns=["Field", "Value"]
        )

        # print("\n==============================")
        # print("[TABLE DETECTED : REMARKS TABLE]")
        # print(df)
        # print("==============================\n")

        tables.append(df)
        remarks_rows = []


    # print("\n==============================")
    # print("[TOTAL TABLES DETECTED]:", len(tables))
    # print("==============================")

    return layout_tables + tables

# Draw OCR boxes
import os

def draw_all_ocr_boxes(img, ocr_result, page_idx=0, out_dir=None, conf_threshold=0.50):

    if out_dir is None:
        raise ValueError("out_dir must be provided for OCR box saving")

    os.makedirs(out_dir, exist_ok=True)

    out = img.copy()
    h, w = out.shape[:2]

    for (bbox, txt, conf) in ocr_result:

        cleaned_txt = clean(txt)
        confidence = float(conf)

        pts = np.array(bbox, dtype=np.int32)

        pts[:,0] = np.clip(pts[:,0], 0, w-1)
        pts[:,1] = np.clip(pts[:,1], 0, h-1)

        color = (0,255,0) if confidence >= conf_threshold else (0,0,255)

        cv2.polylines(out, [pts], True, color, 2)

        x = int(pts[0][0])
        y = int(pts[0][1]) - 10

        if y < 10:
            y = int(pts[0][1]) + 20

        label = f"{cleaned_txt} ({round(confidence,2)})"

        label_w = min(w - x - 1, max(100, len(label)*9))

        cv2.rectangle(out, (x, y-15), (x + label_w, y + 5), color, -1)

        cv2.putText(
            out,
            label,
            (x, y),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.45,
            (0,0,0),
            1
        )

    # Save image
    save_path = os.path.join(out_dir, f"page_{page_idx}_ocr_boxes.jpg")
    cv2.imwrite(save_path, out)

    # print(f"OCR debug image saved: {save_path}")

    return out, save_path


def ocr_debug(ocr_engine, img):
    
    result = ocr_engine.ocr(img, cls=True)

    if not result:
        return [], "", "english"
    
    ocr_filtered = []
    raw_chinese_count = 0
    raw_total_count = 0

    def process_item(text, bbox, conf):
        nonlocal raw_chinese_count, raw_total_count

        try:
            if hasattr(bbox, 'tolist'):
                bbox = bbox.tolist()
            bbox = [[float(x), float(y)] for x, y in bbox]
        except (ValueError, TypeError):
            return

        if conf < 0.3:
            return

        # ── language detection on RAW text (before translation) ──
        raw_total_count += 1
        if contains_chinese(text):
            raw_chinese_count += 1

        # ── translate / filter ────────────────────────────────────
        keep, cleaned_text = should_keep_ocr_box(text)

        if keep and cleaned_text:
            ocr_filtered.append((bbox, cleaned_text, conf))

    # Format 1: Dictionary
    if isinstance(result, dict):
        rec_texts = result.get('rec_texts', [])
        rec_scores = result.get('rec_scores', [])
        rec_polys = result.get('rec_polys', [])

        if not rec_texts:
            return [], "", "english"

        for text, bbox, conf in zip(rec_texts, rec_polys, rec_scores):
            process_item(text, bbox, conf)

    # Format 2: List
    elif isinstance(result, list):
        if not result:
            return [], "", "english"

        first_result = result[0]

        # Format 2a: list of dicts
        if isinstance(first_result, dict):
            rec_texts = first_result.get('rec_texts', [])
            rec_scores = first_result.get('rec_scores', [])
            rec_polys = first_result.get('rec_polys', [])

            for text, bbox, conf in zip(rec_texts, rec_polys, rec_scores):
                process_item(text, bbox, conf)

        # Format 2b: old format [[bbox, (text, conf)], ...]
        elif isinstance(first_result, list):
            for item in first_result:
                if not isinstance(item, (list, tuple)) or len(item) < 2:
                    continue

                bbox = item[0]

                if isinstance(item[1], tuple) and len(item[1]) >= 2:
                    text = item[1][0]
                    conf = item[1][1]
                elif isinstance(item[1], str):
                    text = item[1]
                    conf = 1.0
                else:
                    continue

                process_item(text, bbox, conf)

    else:
        return [], "", "english"

    # ── determine language from raw counts (before any translation) ──
    if raw_total_count > 0 and (raw_chinese_count / raw_total_count) > 0.15:
        doc_lang = "chinese"
    else:
        doc_lang = "english"

    # print(f"[OCR] Raw Chinese boxes: {raw_chinese_count}/{raw_total_count} → lang={doc_lang}")

    raw_text = "\n".join([t for (_, t, _) in ocr_filtered])

    return ocr_filtered, raw_text, doc_lang



def detect_horizontal_gap(rotated_img, min_gap_height=100, text_threshold=3):
    """
    Detect the largest horizontal whitespace gap in a rotated image.
    Returns y-coordinate of the gap center or None.
    """
    gray = cv2.cvtColor(rotated_img, cv2.COLOR_BGR2GRAY)

    _, binary = cv2.threshold(
        gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU
    )

    h, w = binary.shape

    # Count text pixels per ROW
    row_text_count = np.sum(binary > 0, axis=1)

    empty_rows = row_text_count < text_threshold

    gaps = []
    start = None

    for y in range(h):
        if empty_rows[y]:
            if start is None:
                start = y
        else:
            if start is not None:
                gap_height = y - start
                if gap_height >= min_gap_height:
                    gaps.append((start, y))
                start = None

    # Handle gap till end
    if start is not None:
        gap_height = h - start
        if gap_height >= min_gap_height:
            gaps.append((start, h))

    if not gaps:
        return None

    # Pick largest gap
    best_gap = max(gaps, key=lambda g: g[1] - g[0])
    return (best_gap[0] + best_gap[1]) // 2


def detect_document_language(ocr_result):
    """
    Detect if document is primarily Chinese or English
    based on OCR results
    """
    chinese_count = 0
    total_count = 0
    
    for _, text, _ in ocr_result:
        total_count += 1
        if contains_chinese(text):
            chinese_count += 1
    
    if total_count == 0:
        return "english"
    
    ratio = chinese_count / total_count
    return "chinese" if ratio > 0.15 else "english"

def save_split_images(img, split_x, page_idx, out_dir="splits"):
    os.makedirs(out_dir, exist_ok=True)

    h, w = img.shape[:2]

    # Guard split_x
    split_x = max(1, min(split_x, w - 1))

    left_img = img[:, :split_x]
    right_img = img[:, split_x:]

    left_path = os.path.join(out_dir, f"page_{page_idx}_left.jpg")
    right_path = os.path.join(out_dir, f"page_{page_idx}_right.jpg")

    cv2.imwrite(left_path, left_img)
    cv2.imwrite(right_path, right_img)

    return left_path, right_path


def process_split_and_ocr(
    img,    
    ocr_result,
    doc_lang=None,        
    clockwise=True,
    draw_line=True,
    line_color=(0, 255, 0),
    thickness=3,
    min_gap_ratio=0.08
):
    # ── detect document type ──────────────────────────
    if doc_lang is None:
        # fallback: detect from raw result (will be wrong for Carter-type docs, but safe default)
        doc_lang = detect_document_language(ocr_result)
    
    # print(f"[SPLIT] Document language: {doc_lang}")

    rotated = cv2.rotate(
        img,
        cv2.ROTATE_90_CLOCKWISE if clockwise else cv2.ROTATE_90_COUNTERCLOCKWISE
    )

    if doc_lang == "english":
        # ✅ CODE 1 LOGIC — smart gap detection for English files
        def detect_gap_english(img):
            gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
            _, binary = cv2.threshold(gray, 200, 255, cv2.THRESH_BINARY)
            white_ratio = np.sum(binary == 255, axis=1) / binary.shape[1]
            whitespace_rows = white_ratio > 0.98
            gaps = []
            start = None
            for i, is_white in enumerate(whitespace_rows):
                if is_white and start is None:
                    start = i
                elif not is_white and start is not None:
                    gaps.append((start, i - 1))
                    start = None
            if start is not None:
                gaps.append((start, len(whitespace_rows) - 1))
            if not gaps:
                return None
            largest_gap = max(gaps, key=lambda x: x[1] - x[0])
            gap_height = largest_gap[1] - largest_gap[0]
            if gap_height > img.shape[0] * min_gap_ratio:
                return (largest_gap[0] + largest_gap[1]) // 2
            return None

        split_y = detect_gap_english(rotated)

    else:
        # ✅ CODE 2 LOGIC — binary approach for Chinese files
        def detect_gap_chinese(img):
            gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
            _, binary = cv2.threshold(
                gray, 0, 255,
                cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU
            )
            row_sum = np.sum(binary, axis=1)
            whitespace = row_sum < 10
            gaps = []
            start = None
            for i, val in enumerate(whitespace):
                if val and start is None:
                    start = i
                elif not val and start is not None:
                    gaps.append((start, i))
                    start = None
            if not gaps:
                return None
            best_gap = max(gaps, key=lambda x: x[1] - x[0])
            return (best_gap[0] + best_gap[1]) // 2

        split_y = detect_gap_chinese(rotated)

    # ── common fallback ───────────────────────────────
    if split_y is None:
        # print("⚠ No split detected. Using center fallback.")
        split_y = rotated.shape[0] // 2

    restored = cv2.rotate(
        rotated,
        cv2.ROTATE_90_COUNTERCLOCKWISE if clockwise else cv2.ROTATE_90_CLOCKWISE
    )

    split_x = split_y
    split_x = max(1, min(split_x, restored.shape[1] - 1))

    processed_img = restored.copy()
    if draw_line:
        cv2.line(processed_img, (split_x, 0),
                 (split_x, processed_img.shape[0]),
                 line_color, thickness)

    left_ocr, right_ocr = [], []
    for bbox, text, conf in ocr_result:
        xs = [p[0] for p in bbox]
        min_x, max_x = min(xs), max(xs)
        if max_x <= split_x:
            left_ocr.append((bbox, text, conf))
        elif min_x >= split_x:
            right_ocr.append((bbox, text, conf))
        else:
            cx = np.mean(xs)
            if cx < split_x:
                left_ocr.append((bbox, text, conf))
            else:
                right_ocr.append((bbox, text, conf))

    return processed_img, split_x, left_ocr, right_ocr

def extract_item_code_from_text(text):
    """
    Extract item code starting with S + digits with max 4 letters at the end.
    Fix OCR error where $ becomes S.
    """

    if not text:
        return None

    # fix OCR error
    text = text.replace("$", "S")

    matches = re.findall(r'S\d+[A-Z]*', text)

    for m in matches:

        # ignore short codes like S0 or S7
        if len(m) <= 3:
            continue

        digit_part = re.match(r'S\d+', m)
        code = digit_part.group()

        # get letters after digits
        letters = m[len(code):]

        # remove duplicated trailing S like S136138S
        if letters == "S":
            letters = ""

        # only keep first 4 letters
        if letters:
            letters = letters[:4]

        return code + letters

    return None

import os

# Process PDF pages
def extract_pages(pdf_path, ocr_engine, dpi=300, save_splits=True, splits_dir="splits"):

    # 🔹 Create a unique folder for this PDF
    pdf_name = os.path.splitext(os.path.basename(pdf_path))[0]
    pdf_split_dir = os.path.join(splits_dir, pdf_name)

    os.makedirs(pdf_split_dir, exist_ok=True)

    results = []

    for page_idx, img in enumerate(pdf_to_images(pdf_path, dpi=dpi)):


        # OCR
        ocr, _, doc_lang = ocr_debug(ocr_engine, img)  # ← unpack lang

        img, split_x, left_ocr, right_ocr = process_split_and_ocr(img, ocr, doc_lang=doc_lang)

        # Region text
        left_text = ocr_region_to_text(left_ocr)
        right_text = ocr_region_to_text(right_ocr)

        # Extract KV
        left_kv = extract_key_values(left_text)
        right_kv = extract_key_values(right_text)

        # Item codes
        left_item_code = extract_item_code_from_text(left_text)
        right_item_code = extract_item_code_from_text(right_text)

        if left_item_code:
            left_kv["Item code"] = left_item_code

        if right_item_code:
            right_kv["Item code"] = right_item_code

        # Tables
        left_tables = extract_tables(left_text, ocr_result=left_ocr)
        right_tables = extract_tables(right_text, ocr_result=right_ocr)

        # Draw OCR boxes
        ocr_boxes_dir = os.path.join("ocr_boxes", pdf_name)

        draw_all_ocr_boxes(          # no longer storing return value
            img, ocr, page_idx=page_idx + 1,
            out_dir=ocr_boxes_dir, conf_threshold=0.5
        )

        # 🔹 Save split images in PDF specific folder
        if save_splits and split_x is not None:
            left_path, right_path = save_split_images(
                img,
                split_x,
                page_idx,
                out_dir=pdf_split_dir
            )
        else:
            left_path = None
            right_path = None

        results.append({
            "left": {
                "text": left_text,
                "kv": left_kv,
                "tables": left_tables,
                "ocr": left_ocr,
                "image_path": left_path
            },
            "right": {
                "text": right_text,
                "kv": right_kv,
                "tables": right_tables,
                "ocr": right_ocr,
                "image_path": right_path
            },
            "split_x": split_x
        })

        # Free large arrays after each page
        del img, ocr, left_ocr, right_ocr
        gc.collect()

    return results

_ocr_engine = None
_ocr_lock = __import__('threading').Lock()

def get_ocr_engine():
    global _ocr_engine
    if _ocr_engine is None:
        with _ocr_lock:
            if _ocr_engine is None:
                _ocr_engine = PaddleOCR(
                    lang='ch',
                    use_angle_cls=True,
                    det_db_score_mode='slow',
                    det_db_thresh=0.25,
                    det_db_box_thresh=0.5,
                    det_db_unclip_ratio=1.2,
                    rec_algorithm='CRNN',
                    text_orientation='horizontal',
                    det_limit_side_len=1600,
                    use_gpu=False,
                    enable_mkldnn=False,
                    ir_optim=False,
                    cpu_threads=1,
                    show_log=False
                )
    return _ocr_engine

# MAIN RUNNER FUNCTION
def run_pdf_extraction(pdf_path, dpi=300, save_splits=True):
    """
    Run OCR + extraction pipeline without Streamlit.
    Returns structured extraction result.
    """

    print("Loading PaddleOCR engine...")

    ocr_engine = get_ocr_engine()

    print("Running OCR...")

    pages = extract_pages(
        pdf_path,
        ocr_engine,
        dpi=dpi,
        save_splits=save_splits
    )

    output = []

    for i, res in enumerate(pages):

        merged_kv = final_clean_kv(
            merge_and_filter_kv(
                res["left"]["kv"],
                res["right"]["kv"]
            )
        )

        page_data = {
            "page": i + 1,
            "raw_text_left": res["left"]["text"],
            "raw_text_right": res["right"]["text"],
            "key_values": merged_kv,
            "tables": res["left"]["tables"] + res["right"]["tables"]
        }

        output.append(page_data)

    return output

def extract_invoice_key_values_from_pdf(pdf_path, rf_model_path=None):
    """
    Adapter function so Django code stays unchanged.
    Returns page-aware KV pairs and tables.
    """

    results = run_pdf_extraction(pdf_path)

    kv_by_page = {}
    tables_by_page = {}
    full_text = {}

    for page in results:
        page_id = f"page_{page['page']}"

        # Key Values (page-wise)
        # Key Values (page-wise) — merge repeated keys into one row
        from collections import OrderedDict

        kv_merged: dict = OrderedDict()
        for k, v in page.get("key_values", []):
            if k in kv_merged:
                kv_merged[k] = kv_merged[k] + " | " + v
            else:
                kv_merged[k] = v

        kv_by_page[page_id] = [{"key": k, "value": v} for k, v in kv_merged.items()]

        # Tables (page-wise)
        tables_by_page[page_id] = []
        for df in page.get("tables", []):
            if isinstance(df, pd.DataFrame):
                tables_by_page[page_id].append(
                    df.to_dict(orient="records")
                )

        # Raw text (already page-aware)
        full_text[page_id] = {
            "left": page.get("raw_text_left", ""),
            "right": page.get("raw_text_right", "")
        }

    return {
        "key_value_pairs": kv_by_page,
        "tables": tables_by_page,
        "full_text": full_text
    }