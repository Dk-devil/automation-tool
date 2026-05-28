from .field_rules import ANCHOR_WEIGHTS, FIELD_LABELS, PROMINENT_PAIR_SIGNAL_FIELDS
from .utils import _collapse_spaces, _page_sort_key
from .field_rules import _normalize_key_text
import re

def _score_page_pair(page_a, page_b):
    score = 0
    total_possible = 0
    matched = {}

    a_po_vals = page_a["anchor_values"].get("customer_po_no", set())
    b_po_vals = page_b["anchor_values"].get("customer_po_no", set())
    if a_po_vals and b_po_vals and not (a_po_vals & b_po_vals):
        return 0, 0, {}

    # ── FIX: reject pairs where web_order_number explicitly conflicts ──
    # ── FIX: reject if DBDR confirmation numbers explicitly conflict ──
    a_web = (
        page_a["anchor_values"].get("web_order_number", set()) |
        page_a["anchor_values"].get("web_confirmation_no", set())
    )
    b_web = (
        page_b["anchor_values"].get("web_order_number", set()) |
        page_b["anchor_values"].get("web_confirmation_no", set())
    )
    if a_web and b_web and not (a_web & b_web):
        return 0, 0, {}
    # ── END FIX ──
    # ── END FIX ──

    for field, weight in ANCHOR_WEIGHTS.items():
        a_vals = page_a["anchor_values"].get(field, set())
        b_vals = page_b["anchor_values"].get(field, set())
        if not a_vals and not b_vals:
            continue

        total_possible += weight

        common = sorted(a_vals & b_vals)
        if common:
            score += weight
            matched[field] = common[0]
            continue

        if field in {"ordered_item", "item_number"}:
            MIN_PREFIX_LEN = 6
            best = None
            for a_val in a_vals:
                for b_val in b_vals:
                    shorter, longer = (
                        (a_val, b_val) if len(a_val) <= len(b_val) else (b_val, a_val)
                    )
                    if (
                        len(shorter) >= MIN_PREFIX_LEN
                        and longer.startswith(shorter)
                    ):
                        best = shorter
                        break
                if best:
                    break
            if best:
                score += weight // 2
                matched[field] = best

    confidence = int(round((score / total_possible) * 100)) if total_possible else 0
    return score, confidence, matched


def _extract_pair_signal_value(page):
    kv_display = page.get("kv_display", {}) if isinstance(page, dict) else {}
    if not isinstance(kv_display, dict):
        return "", ""

    for field in PROMINENT_PAIR_SIGNAL_FIELDS:
        value = _collapse_spaces(kv_display.get(field, ""))
        if value:
            return "Line / Order", value

    for field, raw_value in kv_display.items():
        field_norm = _normalize_key_text(str(field).replace("_", " "))
        value = _collapse_spaces(raw_value)
        if not field_norm or not value:
            continue
        if "line" in field_norm and ("number" in field_norm or "order" in field_norm):
            return "Line / Order", value

    return "", ""


def _build_pair_signal(page_a, page_b):
    label_a, value_a = _extract_pair_signal_value(page_a)
    label_b, value_b = _extract_pair_signal_value(page_b)

    if not value_a and not value_b:
        return {}

    label = label_a or label_b or "Line / Order"
    if value_a and value_b:
        if _collapse_spaces(value_a).lower() == _collapse_spaces(value_b).lower():
            return {
                "label": label,
                "value": value_a,
                "a_value": value_a,
                "b_value": value_b,
                "status": "matched",
            }
        return {
            "label": label,
            "value": f"A: {value_a} | B: {value_b}",
            "a_value": value_a,
            "b_value": value_b,
            "status": "different",
        }

    return {
        "label": label,
        "value": value_a or value_b,
        "a_value": value_a,
        "b_value": value_b,
        "status": "missing",
    }


def _is_virtual_derivative(page_name):
    return bool(re.search(r"_(table|row|entry)_\d+$|_line_l\d+$", page_name or ""))


def _has_line_number_anchor(page):
    line_values = page.get("anchor_values", {}).get("line_number", set())
    return any("." in _collapse_spaces(value) for value in line_values)


def _block_same_po_base_pages(pages, matched_page, used_indexes):
    if _is_virtual_derivative(matched_page.get("page", "")):
        return
    if _has_line_number_anchor(matched_page):
        return

    matched_po_vals = matched_page["anchor_values"].get("customer_po_no", set())
    if not matched_po_vals:
        return

    for other_idx, other_page in enumerate(pages):
        if other_idx in used_indexes:
            continue
        if _is_virtual_derivative(other_page.get("page", "")):
            continue
        if _has_line_number_anchor(other_page):
            continue

        other_po_vals = other_page["anchor_values"].get("customer_po_no", set())
        if matched_po_vals & other_po_vals:
            used_indexes.add(other_idx)


def _map_pages(pages_a, pages_b):
    candidates = []

    for idx_a, page_a in enumerate(pages_a):
        for idx_b, page_b in enumerate(pages_b):
            score, confidence, matched = _score_page_pair(page_a, page_b)

            print("\nMATCH TRY:")
            print("A:", page_a["page"], page_a["anchor_values"])
            print("B:", page_b["page"], page_b["anchor_values"])
            print("SCORE:", score, "MATCHED:", matched)

            if score > 0:
                candidates.append({
                    "idx_a": idx_a,
                    "idx_b": idx_b,
                    "score": score,
                    "confidence": confidence,
                    "matched": matched,
                })

    candidates.sort(
        key=lambda item: (
            -item["score"],
            -len(item["matched"]),
            abs(item["idx_a"] - item["idx_b"]),
        )
    )

    used_a = set()
    used_b = set()
    mappings = []

    for cand in candidates: 
        if cand["idx_a"] in used_a or cand["idx_b"] in used_b:
            continue

        used_a.add(cand["idx_a"])
        used_b.add(cand["idx_b"])

        page_a = pages_a[cand["idx_a"]]
        page_b = pages_b[cand["idx_b"]]

        # ── FIX: block B-pages sharing the same customer_po_no ONLY when the
        # matched B-page is a plain base page (not a virtual derivative).
        # Virtual derivatives (_table_N, _row_N, _entry_N) are intentional
        # separate candidates from the same source sheet — siblings must
        # remain available to match other PDF pages.
        # Base pages that get split into virtuals leave behind a ghost base
        # page that must be blocked to prevent wrong sub-line matches.
        # ── FIX: block ghost base pages symmetrically on BOTH sides ──
        _block_same_po_base_pages(pages_a, page_a, used_a)
        _block_same_po_base_pages(pages_b, page_b, used_b)

        # ── END FIX ──
        
        print("\n FINAL MATCH:")
        print(page_a["page"], "", page_b["page"])

        mappings.append({
            "page_a": page_a["page"],
            "page_b": page_b["page"],
            "score": cand["score"],
            "confidence": cand["confidence"],
            "matched_anchors": [
                {
                    "field": field,
                    "label": FIELD_LABELS.get(field, field),
                    "a_value": page_a["kv_display"].get(field, ""),
                    "b_value": page_b["kv_display"].get(field, ""),
                }
                for field in cand["matched"]
            ],
            "idx_a": cand["idx_a"],
            "idx_b": cand["idx_b"],
        })

    mappings.sort(key=lambda m: _page_sort_key(m["page_a"]))

    unmapped_a = [p["page"] for i, p in enumerate(pages_a) if i not in used_a]
    unmapped_b = [p["page"] for i, p in enumerate(pages_b) if i not in used_b]

    return mappings, unmapped_a, unmapped_b
