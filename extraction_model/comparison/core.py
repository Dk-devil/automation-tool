from .utils import _empty_summary, _merge_summary, _collapse_spaces
from .page_builder import _build_pages, _merge_continuation_pages
from .page_mapper import _map_pages, _build_pair_signal
from .comparator import _compare_kv, _compare_tables, _collect_mapped_kv
from .field_rules import _normalize_field_value
from .split_plugin import _maybe_run_split_table_plugin
from .nike_line_blocks import _maybe_expand_nike_line_block_excel_pages
from .compare_pdf_excel_pair import (
    compare_cnc_label_order_form,
    is_cnc_label_order_form,
)

def compare_extractions(data_a, data_b, source_type_a=None, source_type_b=None):
    if is_cnc_label_order_form(data_a, data_b):
        return compare_cnc_label_order_form(
            data_a,
            data_b,
            source_type_a=source_type_a,
            source_type_b=source_type_b,
        )
    pages_a = _merge_continuation_pages(_build_pages(data_a or {}, source_type=source_type_a))
    pages_b = _merge_continuation_pages(_build_pages(data_b or {}, source_type=source_type_b))

    pages_b = _maybe_expand_nike_line_block_excel_pages(pages_a, pages_b)
    pages_a = _maybe_expand_nike_line_block_excel_pages(pages_b, pages_a)

    split_plugin_result = _maybe_run_split_table_plugin(pages_a, pages_b)
    if split_plugin_result is not None:
        return split_plugin_result

    mappings, unmapped_a, unmapped_b = _map_pages(pages_a, pages_b)

    page_comparisons = []
    global_kv_summary = _empty_summary()
    global_table_summary = _empty_summary()
    flat_kv_rows = []
    flat_table_rows = []

    for mapping in mappings:
        page_a = pages_a[mapping["idx_a"]]
        page_b = pages_b[mapping["idx_b"]]

        # ── SIBLING PAGE FALLBACK ──
        # If ordered_item is missing on either side, try to borrow it
        # from another page in the same file that shares the same
        # customer_po_no anchor. This handles Excel sheets where some
        # order tables have *SeasonField* placeholder instead of real item code.
        # ── SIBLING PAGE FALLBACK ──
        for field in ("ordered_item", "item_number"):  
            if not _collapse_spaces(page_a["kv_display"].get(field, "")):
                val = _collect_mapped_kv(page_a, pages_a, field)
                if val:
                    page_a["kv_display"][field] = val
                    page_a["kv_normalized"][field] = _normalize_field_value(field, val)

            if not _collapse_spaces(page_b["kv_display"].get(field, "")):
                val = _collect_mapped_kv(page_b, pages_b, field)
                if val:
                    page_b["kv_display"][field] = val
                    page_b["kv_normalized"][field] = _normalize_field_value(field, val)

        kv_rows, kv_summary = _compare_kv(page_a, page_b)
        matched_kv_rows = [
            row for row in kv_rows
            if row.get("status") in {"matched", "different", "missing", "cross_key_matched"}
        ]
        table_rows, table_summary = _compare_tables(
            page_a=page_a,
            page_b=page_b,
            pages_a=pages_a,
            idx_a=mapping["idx_a"],
            pages_b=pages_b,
            idx_b=mapping["idx_b"],
        )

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
        "mode": "anchor_page_mapping_v2",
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
