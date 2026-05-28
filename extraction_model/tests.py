import unittest
from unittest.mock import patch

from openpyxl import Workbook

from extraction_model.comparison import compare_extractions, _compare_split_plugin_order_table
from extraction_model.comparison.comparator import _compare_kv, _tables_for_size_compare
from extraction_model.comparison.page_builder import _build_pages, _merge_continuation_pages
from extraction_model.comparison.page_mapper import _map_pages
from extraction_model.file_conversion import _expand_nike_line_label_merges
from extraction_model.invoice_extraction import (
    _ad_smart_design_split,
    _is_dbdr_garment_parts_header,
    _semantic_dbdr_garment_parts_row,
    extract_ad_report_tables,
)
from extraction_model.views import _normalize_pdf_kv_payload, _qc_collect_records


def _row(size, line_no, qty, color_code, part_number, size_category="Women TOPS"):
    return {
        "Size": size,
        "Line #": str(line_no),
        "Quantity": str(qty),
        "Color code": color_code,
        "Part Number": part_number,
        "Size category": size_category,
    }


def _summary_row(size, qty):
    return {
        "Seq": "1",
        "Size": f"SIZE : {size}",
        "Entered Qty": str(qty),
        "Ordered Qty": str(qty),
    }


def _build_multi_order_container():
    return {
        "pdf_kv_pairs": {
            "page_1": {
                "Customer PO No": "ERJFB03491KVJ0TM5",
                "Order Number": "137321153",
                "Line Number": "1.1",
                "Ordered Qty": "328",
            },
            "page_2": {
                "Line Number": "1.1",
            },
            "page_3": {
                "Line Number": "1.1",
            },
            "page_4": {
                "Customer PO No": "ERJFT05136TM5",
                "Order Number": "137321153",
                "Line Number": "2.1",
                "Ordered Qty": "536",
            },
            "page_5": {
                "Line Number": "2.1",
            },
            "page_6": {
                "Line Number": "2.1",
            },
        },
        "pdf_tables": {
            "page_1": [[
                _row("S - P - CH - 27 - 160/64A", 1, 75, "KVJ0", "CB558914A", "Women ADJUSTABLE AND ELASTIC BOTTOMS"),
                _row("XS - TP - ECH - 25 - 155/60A", 2, 15, "KVJ0", "CB558914A", "Women ADJUSTABLE AND ELASTIC BOTTOMS"),
                _row("L - G - 31 - 170/72A", 3, 97, "KVJ0", "CB558914A", "Women ADJUSTABLE AND ELASTIC BOTTOMS"),
            ]],
            "page_2": [[
                _summary_row("M", 84),
                _summary_row("XXL", 12),
            ]],
            "page_3": [[
                _summary_row("XL", 45),
            ]],
            "page_4": [[
                _row("L - G - 170/88A", 1, 75, "PEZ0", "CB558914A"),
                _row("M - 165/84A", 2, 147, "PEZ0", "CB558914A"),
                _row("XXL - TTG - EEG - 175/96A", 3, 6, "PEZ0", "CB558914A"),
                _row("XL - TG - EG - 175/92A", 4, 48, "PEZ0", "CB558914A"),
            ]],
            "page_5": [[
                _summary_row("S", 165),
            ]],
            "page_6": [[
                _summary_row("XS", 95),
            ]],
        },
    }


def _build_split_order_849():
    return {
        "pdf_tables": {
            "page_1": [[
                _row("S - P - CH - 27 - 160/64A", 1, 75, "KVJ0", "CB558914A", "Women ADJUSTABLE AND ELASTIC BOTTOMS"),
                _row("XS - TP - ECH - 25 - 155/60A", 2, 15, "KVJ0", "CB558914A", "Women ADJUSTABLE AND ELASTIC BOTTOMS"),
                _row("L - G - 31 - 170/72A", 3, 97, "KVJ0", "CB558914A", "Women ADJUSTABLE AND ELASTIC BOTTOMS"),
            ]],
            "page_2": [[
                _row("M - 29 - 165/68A", 4, 84, "KVJ0", "CB558914A", "Women ADJUSTABLE AND ELASTIC BOTTOMS"),
                _row("XXL - TTG - EEG", 5, 12, "KVJ0", "CB558914A", "Women ADJUSTABLE AND ELASTIC BOTTOMS"),
                _row("XL - TG - EG - 33 - 175/76A", 6, 45, "KVJ0", "CB558914A", "Women ADJUSTABLE AND ELASTIC BOTTOMS"),
                {"Size": "", "Line #": "Total Quantity", "Quantity": "328"},
            ]],
        }
    }


def _build_split_order_850():
    return {
        "pdf_tables": {
            "page_1": [[
                _row("L-G-170/88A", 1, 75, "PEZ0", "CB558914A", ""),
                _row("M-165/84A", 2, 147, "PEZ0", "CB558914A", ""),
                _row("XXL-TTG-EEG-175/96A", 3, 6, "PEZ0", "CB558914A", ""),
                _row("XL-TG-EG-175/92A", 4, 48, "PEZ0", "CB558914A", ""),
            ]],
            "page_2": [[
                _row("S-P-CH-160/80A", 5, 165, "PEZ0", "CB558914A", ""),
                _row("XS-TP-ECH-155/76A", 6, 95, "PEZ0", "CB558914A", ""),
                {"Size": "", "Line #": "Total Quantity", "Quantity": "536"},
            ]],
        }
    }


def _build_simple_single_order(customer_po, total_qty):
    return {
        "pdf_kv_pairs": {
            "page_1": {
                "Customer PO No": customer_po,
                "Order Number": "10001",
                "Line Number": "1.1",
                "Ordered Qty": str(total_qty),
            }
        },
        "pdf_tables": {
            "page_1": [[
                _row("M", 1, total_qty, "BLK1", "PN123456"),
            ]]
        },
    }


def _build_nike_heel_drop_pdf():
    return {
        "pdf_kv_pairs": {
            "page_1": {
                "Customer PO No": "PO-HEEL-1",
                "Ordered Item": "NIKEINDIAHEELD",
                "Item Number": "CB756519A",
                "Line Number": "1.1",
                "Ordered Qty": "1000",
                "Heel Drop Type": "D10+",
            },
            "page_2": {
                "Customer PO No": "PO-HEEL-1",
                "Ordered Item": "NIKEINDIAHEELD",
                "Item Number": "CB756519A",
                "Line Number": "2.1",
                "Ordered Qty": "128",
                "Heel Drop Type": "D10+",
            },
        },
        "pdf_tables": {
            "page_1": [[{"Heel Drop Type": "D10+"}]],
            "page_2": [[{"Heel Drop Type": "D10+"}]],
        },
    }


def _build_nike_heel_drop_excel():
    return {
        "pdf_kv_pairs": {
            "page_1": {},
        },
        "excel_tables": {
            "page_1": [
                {"COL_0": "Item code:Nike India Heel Drop_CB756519A"},
                {"COL_0": "Heel Drop type", "COL_1": "QUANTITY ORDERED (PCS)"},
                {"COL_0": "D 10+", "COL_1": "1000"},
                {"COL_0": "D 10+", "COL_1": "128"},
            ]
        },
    }


def _build_nike_bis_pdf():
    return {
        "pdf_kv_pairs": {
            "page_1": {
                "Customer PO No": "PO-BIS-1",
                "Ordered Item": "NIKEINDIABISLA",
                "Item Number": "CB719408A",
                "Line Number": "1.1",
                "Ordered Qty": "132",
                "FACTORY CODE": "4100245574",
                "IS NO": "IS 15844 - Part1",
                "TYPE OPTIONAL": "Type 0",
            },
            "page_2": {
                "Customer PO No": "PO-BIS-1",
                "Ordered Item": "NIKEINDIABISLA",
                "Item Number": "CB719408A",
                "Line Number": "2.1",
                "Ordered Qty": "360",
                "FACTORY CODE": "4100245574",
                "IS NO": "IS 15844 - Part1",
                "TYPE OPTIONAL": "Type 1",
            },
        },
        "pdf_tables": {
            "page_1": [[
                {"Field Name": "FACTORY CODE", "Default Value": "4100245574"},
                {"Field Name": "IS NO", "Default Value": "IS 15844 - Part1"},
                {"Field Name": "TYPE OPTIONAL", "Default Value": "Type 0"},
            ]],
            "page_2": [[
                {"Field Name": "FACTORY CODE", "Default Value": "4100245574"},
                {"Field Name": "IS NO", "Default Value": "IS 15844 - Part1"},
                {"Field Name": "TYPE OPTIONAL", "Default Value": "Type 1"},
            ]],
        },
    }


def _build_nike_bis_excel():
    return {
        "pdf_kv_pairs": {
            "page_1": {},
        },
        "excel_tables": {
            "page_1": [
                {"COL_0": "Item code: Nike India BIS label _CB719408A"},
                {
                    "COL_0": "IS#",
                    "COL_1": "Type (Optional)",
                    "COL_2": "Factory code (10 digits)",
                    "COL_3": "QUANTITY ORDERED (PCS)",
                },
                {
                    "COL_0": "IS 15844 - Part1",
                    "COL_1": "Type 0",
                    "COL_2": "4100245574",
                    "COL_3": "132",
                },
                {
                    "COL_0": "IS 15844 - Part1",
                    "COL_1": "Type 1",
                    "COL_2": "4100245574",
                    "COL_3": "360",
                },
            ]
        },
    }


def _nike_line_table_row(no_value, code, size, qty, line_label=""):
    return {
        "COL_0": str(no_value) if no_value != "" else "",
        "COL_1": "LABEL" if no_value != "" else "",
        "COL_2": code,
        "COL_3": "",
        "COL_4": size,
        "COL_5": f"{qty}.00" if qty != "" else "",
        "COL_6": "",
        "COL_7": "PIECE" if no_value != "" else "",
        "COL_8": "0.05000" if no_value != "" else "",
        "COL_9": "",
        "COL_10": "05/01/2026" if no_value != "" else "",
        "COL_11": line_label,
    }


def _build_nike_line_block_pdf():
    def make_page(line_number, total_qty, sizes, size_matrix="9687", inseam_style="REGULAR"):
        return {
            "Customer PO No": "25ATW22760-TW2514890(KULAI JAYA)",
            "Ordered Item": "1062369",
            "Line Number": line_number,
            "Ordered Qty": str(total_qty),
            "Garment Style": "NEW FIT",
            "Country Of Origin": "MADE IN MALAYSIA",
            "Size Matrix": size_matrix,
            "Inseam Style": inseam_style,
            "Fit Modifier": "IM#710384 - OVERSIZED FIT",
        }, [[
            {"Size": size, "Ordered Qty": str(qty)}
            for size, qty in sizes
        ]]

    page_1_kv, page_1_tables = make_page("1.1", 366, [("XS", 22), ("S", 66), ("S", 5), ("M", 111), ("L", 82), ("XL", 44), ("XXL", 36)])
    page_2_kv, page_2_tables = make_page("2.1", 73, [("L", 73)])
    page_3_kv, page_3_tables = make_page("3.1", 99, [("MTT", 99)], size_matrix="173253")
    page_4_kv, page_4_tables = make_page("4.1", 12, [("XS", 2), ("S", 2), ("M", 2), ("L", 2), ("XL", 2), ("XXL", 2)])
    page_5_kv, page_5_tables = make_page("5.1", 2, [("L", 2)], inseam_style="TALL")
    page_6_kv, page_6_tables = make_page("6.1", 2, [("MTT", 2)], size_matrix="173253")

    return {
        "pdf_kv_pairs": {
            "page_1": page_1_kv,
            "page_2": page_2_kv,
            "page_3": page_3_kv,
            "page_4": page_4_kv,
            "page_5": page_5_kv,
            "page_6": page_6_kv,
        },
        "pdf_tables": {
            "page_1": page_1_tables,
            "page_2": page_2_tables,
            "page_3": page_3_tables,
            "page_4": page_4_tables,
            "page_5": page_5_tables,
            "page_6": page_6_tables,
        },
    }


def _build_nike_line_block_excel():
    return {
        "pdf_kv_pairs": {
            "page_1": {
                "Style No": "IR0858",
                "Factory No": "TW2514890",
                "* COO": "MADE IN MALAYSIA",
            },
        },
        "excel_tables": {
            "page_1": [[
                {
                    "COL_0": "No.",
                    "COL_1": "Category",
                    "COL_2": "Code",
                    "COL_3": "Colour",
                    "COL_4": "Size",
                    "COL_5": "",
                    "COL_6": "QUANTITY",
                    "COL_7": "",
                    "COL_8": "U/P(USD)",
                    "COL_9": "Total (USD)",
                    "COL_10": "Delivery",
                    "COL_11": "",
                },
                {
                    "COL_0": "Factory No :",
                    "COL_1": "",
                    "COL_2": "2514890",
                    "COL_3": "STYLE NO :",
                    "COL_4": "I",
                    "COL_5": "R0858",
                    "COL_6": "",
                    "COL_7": "",
                    "COL_8": "",
                    "COL_9": "",
                    "COL_10": "",
                    "COL_11": "",
                },
                _nike_line_table_row(1, "IM#1062369/710384/", "XS", 22),
                _nike_line_table_row("", "9687 REGULAR", "", ""),
                {"COL_0": "", "COL_1": "USA", "COL_2": "", "COL_3": "", "COL_4": "", "COL_5": "", "COL_6": "", "COL_7": "", "COL_8": "", "COL_9": "", "COL_10": "", "COL_11": ""},
                _nike_line_table_row(2, "IM#1062369/710384/", "S", 66),
                _nike_line_table_row("", "9687 REGULAR", "", ""),
                _nike_line_table_row(3, "IM#1062369/710384/", "S", 5),
                _nike_line_table_row("", "9687 REGULAR", "", ""),
                {"COL_0": "", "COL_1": "QRS", "COL_2": "", "COL_3": "", "COL_4": "", "COL_5": "", "COL_6": "", "COL_7": "", "COL_8": "", "COL_9": "", "COL_10": "", "COL_11": ""},
                _nike_line_table_row(4, "IM#1062369/710384/", "M", 111, "L1"),
                _nike_line_table_row("", "9687 REGULAR", "", ""),
                _nike_line_table_row(5, "IM#1062369/710384/", "L", 82),
                _nike_line_table_row("", "9687 REGULAR", "", ""),
                _nike_line_table_row(6, "IM#1062369/710384/", "XL", 44),
                _nike_line_table_row("", "9687 REGULAR", "", ""),
                _nike_line_table_row(7, "IM#1062369/710384/", "XXL", 36),
                _nike_line_table_row("", "9687 REGULAR", "", ""),
                _nike_line_table_row(8, "IM#1062369/710384/", "L", 73, "L2"),
                _nike_line_table_row("", "9687 TALL", "", ""),
                _nike_line_table_row(9, "IM#1062369/710384/", "MTT", 99, "L3"),
                _nike_line_table_row("", "173253", "", ""),
                _nike_line_table_row(10, "IM#1062369/710384/", "XS", 2),
                _nike_line_table_row("", "9687 REGULAR", "", ""),
                {"COL_0": "", "COL_1": "USA - TRIAL RUN", "COL_2": "", "COL_3": "", "COL_4": "", "COL_5": "", "COL_6": "", "COL_7": "", "COL_8": "", "COL_9": "", "COL_10": "", "COL_11": ""},
                _nike_line_table_row(11, "IM#1062369/710384/", "S", 2),
                _nike_line_table_row("", "9687 REGULAR", "", ""),
                _nike_line_table_row(12, "IM#1062369/710384/", "M", 2),
                _nike_line_table_row("", "9687 REGULAR", "", ""),
                {"COL_0": "", "COL_1": "", "COL_2": "", "COL_3": "", "COL_4": "", "COL_5": "", "COL_6": "", "COL_7": "", "COL_8": "", "COL_9": "", "COL_10": "", "COL_11": "L4"},
                _nike_line_table_row(13, "IM#1062369/710384/", "L", 2),
                _nike_line_table_row("", "9687 REGULAR", "", ""),
                _nike_line_table_row(14, "IM#1062369/710384/", "XL", 2),
                _nike_line_table_row("", "9687 REGULAR", "", ""),
                _nike_line_table_row(15, "IM#1062369/710384/", "XXL", 2),
                _nike_line_table_row("", "9687 REGULAR", "", ""),
                _nike_line_table_row(16, "IM#1062369/710384/", "L", 2, "L5"),
                _nike_line_table_row("", "9687 TALL", "", ""),
                _nike_line_table_row(17, "IM#1062369/710384/", "MTT", 2, "L6"),
                _nike_line_table_row("", "173253", "", ""),
                {"COL_0": "", "COL_1": "", "COL_2": "", "COL_3": "", "COL_4": "Sub Total :", "COL_5": "554.00", "COL_6": "", "COL_7": "PIECE", "COL_8": "", "COL_9": "27.70", "COL_10": "", "COL_11": ""},
                {"COL_0": "", "COL_1": "", "COL_2": "", "COL_3": "", "COL_4": "Grand Total :", "COL_5": "554.00", "COL_6": "", "COL_7": "PIECE", "COL_8": "", "COL_9": "27.70", "COL_10": "USD", "COL_11": ""},
            ]]
        },
    }


def _nike_line_pdf_row(no_value, code_a, code_b, size, qty, line_label="", note=""):
    if no_value == "":
        return {
            "COL_0": "",
            "COL_1": note,
            "COL_2": code_a,
            "COL_3": code_b,
            "COL_4": "",
            "COL_5": "",
            "COL_6": "",
            "COL_7": "",
            "COL_8": "",
            "COL_9": "",
            "COL_10": line_label,
        }
    return {
        "COL_0": str(no_value),
        "COL_1": "LABEL",
        "COL_2": code_a,
        "COL_3": code_b,
        "COL_4": size,
        "COL_5": f"{qty}.00",
        "COL_6": "PIECE",
        "COL_7": "0.05000",
        "COL_8": "",
        "COL_9": "05/01/2026",
        "COL_10": line_label,
    }


def _build_nike_line_block_excel_lost_header():
    page_1_lines = [
        _nike_line_pdf_row("", "IM#106", "2369/710384/", "", ""),
        _nike_line_pdf_row("TRUE", "", "", "XS", 22, "L1"),
        _nike_line_pdf_row("", "968", "7 REGULAR", "", ""),
        _nike_line_pdf_row("", "IM#106", "2369/710384/", "", ""),
        _nike_line_pdf_row(2, "", "", "S", 66, "L1"),
        _nike_line_pdf_row("", "968", "7 REGULAR", "", ""),
        _nike_line_pdf_row("", "IM#106", "2369/710384/", "", ""),
        _nike_line_pdf_row(3, "", "", "S", 5, "L1"),
        _nike_line_pdf_row("", "968", "7 REGULAR", "", ""),
        _nike_line_pdf_row("", "IM#106", "2369/710384/", "", ""),
        _nike_line_pdf_row(4, "", "", "M", 111, "L1"),
        _nike_line_pdf_row("", "968", "7 REGULAR", "", ""),
        _nike_line_pdf_row("", "IM#106", "2369/710384/", "", ""),
        _nike_line_pdf_row(5, "", "", "L", 82, "L1"),
        _nike_line_pdf_row("", "968", "7 REGULAR", "", ""),
        _nike_line_pdf_row("", "IM#106", "2369/710384/", "", ""),
        _nike_line_pdf_row(6, "", "", "XL", 44, "L1"),
        _nike_line_pdf_row("", "968", "7 REGULAR", "", ""),
        _nike_line_pdf_row("", "IM#106", "2369/710384/", "", ""),
        _nike_line_pdf_row(7, "", "", "XXL", 36, "L1"),
        _nike_line_pdf_row("", "968", "7 REGULAR", "", ""),
    ]
    page_2_lines = [
        _nike_line_pdf_row("", "IM#1062369/710384/", "", "", ""),
        _nike_line_pdf_row(8, "", "", "L", 73, "L2"),
        _nike_line_pdf_row("", "9687 TALL", "", "", ""),
        _nike_line_pdf_row("", "IM#1062369/710384/", "", "", ""),
        _nike_line_pdf_row(9, "", "", "MTT", 99, "L3"),
        _nike_line_pdf_row("", "173253", "", "", ""),
        _nike_line_pdf_row("", "IM#1062369/710384/", "", "", ""),
        _nike_line_pdf_row(10, "", "", "XS", 2, "L4"),
        _nike_line_pdf_row("", "9687 REGULAR", "", "", ""),
        _nike_line_pdf_row("", "IM#1062369/710384/", "", "", ""),
        _nike_line_pdf_row(11, "", "", "S", 2, "L4"),
        _nike_line_pdf_row("", "9687 REGULAR", "", "", ""),
        _nike_line_pdf_row("", "IM#1062369/710384/", "", "", ""),
        _nike_line_pdf_row(12, "", "", "M", 2, "L4"),
        _nike_line_pdf_row("", "9687 REGULAR", "", "", ""),
        _nike_line_pdf_row("", "", "", "", "", "L4"),
        _nike_line_pdf_row("", "IM#1062369/710384/", "", "", ""),
        _nike_line_pdf_row(13, "", "", "L", 2, ""),
        _nike_line_pdf_row("", "9687 REGULAR", "", "", ""),
        _nike_line_pdf_row("", "IM#1062369/710384/", "", "", ""),
        _nike_line_pdf_row(14, "", "", "XL", 2, ""),
        _nike_line_pdf_row("", "9687 REGULAR", "", "", ""),
        _nike_line_pdf_row("", "IM#1062369/710384/", "", "", ""),
        _nike_line_pdf_row(15, "", "", "XXL", 2, ""),
        _nike_line_pdf_row("", "9687 REGULAR", "", "", ""),
        _nike_line_pdf_row("", "IM#1062369/710384/", "", "", ""),
        _nike_line_pdf_row(16, "", "", "L", 2, "L5"),
        _nike_line_pdf_row("", "9687 TALL", "", "", ""),
        _nike_line_pdf_row("", "IM#1062369/710384/", "", "", ""),
        _nike_line_pdf_row(17, "", "", "MTT", 2, "L6"),
        _nike_line_pdf_row("", "173253", "", "", ""),
    ]
    return {
        "pdf_kv_pairs": {
            "page_1": {
                "Style No": "IR0858",
                "Factory No": "TW2514890",
                "* COO": "MADE IN MALAYSIA",
                "Customer PO#": "25ATW22760-TW2514890(KULAI JAYA)",
            },
            "page_2": {
                "Style No": "IR0858",
                "Factory No": "TW2514890",
                "* COO": "MADE IN MALAYSIA",
                "Customer PO#": "25ATW22760-TW2514890(KULAI JAYA)",
            },
        },
        "pdf_tables": {
            "page_1": [page_1_lines],
            "page_2": [page_2_lines],
        },
    }


def _build_dbdr_display_payload():
    return {
        "pdf_full_text": {
            "page_2": {
                "line_1": "Avery Dennison Rotary Part Number: CB558912A",
            }
        },
        "pdf_tables": {
            "page_2": [[
                {
                    "Line #": "1",
                    "CE & UKCA_Mark": "NO",
                    "Cut": "BBG S271 SMS_MEN",
                    "Style": "ABYW400129",
                    "Utah Sterilization Permit No.": "",
                    "Quantity": "6",
                },
                {
                    "Line #": "Total Quantity",
                    "CE & UKCA_Mark": "",
                    "Cut": "",
                    "Style": "",
                    "Utah Sterilization Permit No.": "",
                    "Quantity": "95",
                },
            ]]
        },
    }


def _build_legacy_total_only_table():
    return [[{
        "Line #": "Total Quantity",
        "Part Number": "",
        "CE & UKCA_Mark": "",
        "Style/material#": "",
        "Season and Date": "",
        "Utah Sterilization Permit No.": "",
        "Color code": "",
        "UPC-A/EAN-13": "",
        "Size category": "",
        "Size": "",
        "Quantity": "95",
    }]]


class ComparisonStrategyTests(unittest.TestCase):
    def test_table_only_po_rows_split_into_entry_pages_with_anchors(self):
        data = {
            "tables_json": {
                "page_1": [[
                    {
                        "COO": "PAKISTAN",
                        "PO#": "906034",
                        "Size": "3XL",
                        "SEASON": "HO26",
                        "Item(IM#)": "IM#1054289",
                        "Size Matrix": "9687",
                        "Inseam Style": "REGULAR",
                        "Garment Style": "New Fit",
                        "Sum of Qty(pcs)": "100",
                    },
                    {
                        "COO": "PAKISTAN",
                        "PO#": "",
                        "Size": "L",
                        "SEASON": "HO26",
                        "Item(IM#)": "",
                        "Size Matrix": "",
                        "Inseam Style": "",
                        "Garment Style": "New Fit",
                        "Sum of Qty(pcs)": "100",
                    },
                    {
                        "COO": "PAKISTAN",
                        "PO#": "906052",
                        "Size": "3XL",
                        "SEASON": "HO26",
                        "Item(IM#)": "IM#1054285",
                        "Size Matrix": "9687",
                        "Inseam Style": "REGULAR",
                        "Garment Style": "New Fit",
                        "Sum of Qty(pcs)": "100",
                    },
                ]]
            }
        }

        pages = _build_pages(data)

        self.assertEqual([page["page"] for page in pages], ["page_1_entry_1", "page_1_entry_2"])
        self.assertEqual(pages[0]["anchor_values"]["customer_po_no"], {"906034"})
        self.assertEqual(pages[0]["anchor_values"]["ordered_item"], {"1054289"})
        self.assertEqual(pages[0]["anchor_values"]["ordered_quantity"], {"200"})
        self.assertEqual(pages[1]["anchor_values"]["customer_po_no"], {"906052"})
        self.assertEqual(pages[1]["anchor_values"]["ordered_item"], {"1054285"})

    def test_size_compare_filters_repeated_seq_blocks_by_ordered_quantity(self):
        pages = [{
            "page": "page_5, page_6, page_6_table_1",
            "kv_display": {"ordered_quantity": "200"},
            "kv_normalized": {"ordered_quantity": "200"},
            "anchor_values": {"ordered_quantity": {"200"}},
            "tables": [[
                {"Seq": "1", "Entered Qty": "100", "Ordered Qty": "100", "Size": "M"},
                {"Seq": "2", "Entered Qty": "100", "Ordered Qty": "100", "Size": "S"},
                {"Seq": "1", "Entered Qty": "100", "Ordered Qty": "100", "Size": "3XL"},
                {"Seq": "2", "Entered Qty": "100", "Ordered Qty": "100", "Size": "L"},
                {"Seq": "3", "Entered Qty": "100", "Ordered Qty": "100", "Size": "M"},
                {"Seq": "4", "Entered Qty": "100", "Ordered Qty": "100", "Size": "S"},
                {"Seq": "5", "Entered Qty": "100", "Ordered Qty": "100", "Size": "XL"},
                {"Seq": "6", "Entered Qty": "100", "Ordered Qty": "100", "Size": "XS"},
                {"Seq": "7", "Entered Qty": "100", "Ordered Qty": "100", "Size": "XXL"},
            ]],
        }]

        _, size_map, _ = _tables_for_size_compare(pages, 0)

        self.assertEqual(size_map, {"M": 100, "S": 100})

    def test_kv_compare_keeps_header_qty_when_table_has_repeated_size_blocks(self):
        page_a = {
            "page": "page_5, page_6",
            "kv_display": {"ordered_quantity": "200"},
            "kv_normalized": {"ordered_quantity": "200"},
            "tables": [[
                {"Seq": "1", "Entered Qty": "100", "Ordered Qty": "100", "Size": "M"},
                {"Seq": "2", "Entered Qty": "100", "Ordered Qty": "100", "Size": "S"},
                {"Seq": "1", "Entered Qty": "100", "Ordered Qty": "100", "Size": "3XL"},
                {"Seq": "2", "Entered Qty": "100", "Ordered Qty": "100", "Size": "L"},
                {"Seq": "3", "Entered Qty": "100", "Ordered Qty": "100", "Size": "M"},
                {"Seq": "4", "Entered Qty": "100", "Ordered Qty": "100", "Size": "S"},
                {"Seq": "5", "Entered Qty": "100", "Ordered Qty": "100", "Size": "XL"},
                {"Seq": "6", "Entered Qty": "100", "Ordered Qty": "100", "Size": "XS"},
                {"Seq": "7", "Entered Qty": "100", "Ordered Qty": "100", "Size": "XXL"},
            ]],
        }
        page_b = {
            "page": "page_1_po_3",
            "kv_display": {"ordered_quantity": "200"},
            "kv_normalized": {"ordered_quantity": "200"},
            "tables": [[
                {"Size": "M", "Sum of Qty(pcs)": "100"},
                {"Size": "S", "Sum of Qty(pcs)": "100"},
            ]],
        }

        rows, _summary = _compare_kv(page_a, page_b)
        qty_row = next(row for row in rows if row["field"] == "ordered_quantity")

        self.assertEqual(qty_row["a_value"], "200")
        self.assertEqual(qty_row["b_value"], "200")
        self.assertEqual(qty_row["status"], "matched")

    def test_size_compare_reads_stacked_seq_qty_size_rows(self):
        pages = [{
            "page": "page_1, page_2",
            "kv_display": {"ordered_quantity": "600"},
            "kv_normalized": {"ordered_quantity": "600"},
            "anchor_values": {"ordered_quantity": {"600"}},
            "tables": [[
                {"COL_0": "Seq", "COL_1": "Entered Qty", "COL_2": "Ordered Qty"},
                {"COL_0": "1", "COL_1": "100", "COL_2": "100"},
                {"COL_0": "", "COL_1": "SIZE :", "COL_2": "3XL"},
                {"COL_0": "2", "COL_1": "100", "COL_2": "100"},
                {"COL_0": "", "COL_1": "SIZE :", "COL_2": "L"},
                {"COL_0": "3", "COL_1": "100", "COL_2": "100"},
                {"COL_0": "", "COL_1": "SIZE :", "COL_2": "M"},
                {"COL_0": "4", "COL_1": "100", "COL_2": "100"},
                {"COL_0": "", "COL_1": "SIZE :", "COL_2": "S"},
                {"COL_0": "5", "COL_1": "100", "COL_2": "100"},
                {"COL_0": "", "COL_1": "SIZE :", "COL_2": "XL"},
                {"COL_0": "6", "COL_1": "100", "COL_2": "100"},
                {"COL_0": "", "COL_1": "SIZE :", "COL_2": "XXL"},
            ]],
        }]

        _, size_map, _ = _tables_for_size_compare(pages, 0)

        self.assertEqual(size_map, {
            "3XL": 100,
            "L": 100,
            "M": 100,
            "S": 100,
            "XL": 100,
            "XXL": 100,
        })

    def test_page_mapping_rejects_different_po_even_when_other_anchors_match(self):
        pages_a = _build_pages({
            "pdf_kv_pairs": {
                "page_13": {
                    "Customer PO No": "906213",
                    "Ordered Item": "IM#724889",
                    "Size Matrix": "9687",
                    "Season": "HO26",
                    "Ordered Qty": "200",
                }
            }
        })
        pages_b = _build_pages({
            "tables_json": {
                "page_1": [[
                    {
                        "PO#": "906196",
                        "Item(IM#)": "IM#724862",
                        "Size Matrix": "9687",
                        "SEASON": "HO26",
                        "Size": "L",
                        "Sum of Qty(pcs)": "100",
                    },
                    {
                        "PO#": "",
                        "Item(IM#)": "",
                        "Size Matrix": "",
                        "SEASON": "HO26",
                        "Size": "M",
                        "Sum of Qty(pcs)": "100",
                    },
                    {
                        "PO#": "906213",
                        "Item(IM#)": "IM#724889",
                        "Size Matrix": "9687",
                        "SEASON": "HO26",
                        "Size": "L",
                        "Sum of Qty(pcs)": "100",
                    },
                    {
                        "PO#": "",
                        "Item(IM#)": "",
                        "Size Matrix": "",
                        "SEASON": "HO26",
                        "Size": "M",
                        "Sum of Qty(pcs)": "100",
                    },
                ]]
            }
        })

        mappings, _unmapped_a, _unmapped_b = _map_pages(pages_a, pages_b)

        self.assertEqual(len(mappings), 1)
        self.assertEqual(mappings[0]["page_b"], "page_1_entry_2")

    def test_pdf_build_pages_uses_excel_tables_as_size_table_fallback(self):
        pages = _merge_continuation_pages(_build_pages({
            "pdf_kv_pairs": {
                "page_1": {
                    "Customer PO No": "906034",
                    "Ordered Item": "IM#1054289",
                    "Line Number": "1.1",
                    "Ordered Qty": "600",
                },
                "page_2": {
                    "Customer PO No": "906034",
                    "Line Number": "1.1",
                },
            },
            "pdf_tables": {
                "page_1": [[{"Field Name": "SEASON CODE", "Default Value": "HO26"}]],
                "page_2": [],
            },
            "excel_tables": {
                "page_2": [[
                    {"COL_0": "Seq", "COL_1": "Entered Qty", "COL_2": "Ordered Qty"},
                    {"COL_0": "1", "COL_1": "100", "COL_2": "100"},
                    {"COL_0": "", "COL_1": "SIZE :", "COL_2": "3XL"},
                    {"COL_0": "2", "COL_1": "100", "COL_2": "100"},
                    {"COL_0": "", "COL_1": "SIZE :", "COL_2": "L"},
                    {"COL_0": "3", "COL_1": "100", "COL_2": "100"},
                    {"COL_0": "", "COL_1": "SIZE :", "COL_2": "M"},
                    {"COL_0": "4", "COL_1": "100", "COL_2": "100"},
                    {"COL_0": "", "COL_1": "SIZE :", "COL_2": "S"},
                    {"COL_0": "5", "COL_1": "100", "COL_2": "100"},
                    {"COL_0": "", "COL_1": "SIZE :", "COL_2": "XL"},
                    {"COL_0": "6", "COL_1": "100", "COL_2": "100"},
                    {"COL_0": "", "COL_1": "SIZE :", "COL_2": "XXL"},
                ]],
            },
        }, source_type="pdf"))

        tables, size_map, _ = _tables_for_size_compare(pages, 0)

        self.assertTrue(tables)
        self.assertEqual(size_map, {
            "3XL": 100,
            "L": 100,
            "M": 100,
            "S": 100,
            "XL": 100,
            "XXL": 100,
        })

    def test_size_compare_finds_expected_qty_segment_from_nearby_page(self):
        pages = [
            {
                "page": "page_5, page_6",
                "kv_display": {"ordered_quantity": "200"},
                "kv_normalized": {"ordered_quantity": "200"},
                "anchor_values": {"ordered_quantity": {"200"}},
                "tables": [[
                    {"Seq": "1", "Entered Qty": "100", "Ordered Qty": "100", "Size": "M"},
                    {"Seq": "2", "Entered Qty": "100", "Ordered Qty": "100", "Size": "S"},
                    {"Seq": "1", "Entered Qty": "100", "Ordered Qty": "100", "Size": "3XL"},
                    {"Seq": "2", "Entered Qty": "100", "Ordered Qty": "100", "Size": "L"},
                    {"Seq": "3", "Entered Qty": "100", "Ordered Qty": "100", "Size": "M"},
                    {"Seq": "4", "Entered Qty": "100", "Ordered Qty": "100", "Size": "S"},
                    {"Seq": "5", "Entered Qty": "100", "Ordered Qty": "100", "Size": "XL"},
                    {"Seq": "6", "Entered Qty": "100", "Ordered Qty": "100", "Size": "XS"},
                    {"Seq": "7", "Entered Qty": "100", "Ordered Qty": "100", "Size": "XXL"},
                    {"Seq": "1", "Entered Qty": "100", "Ordered Qty": "100", "Size": "M"},
                    {"Seq": "2", "Entered Qty": "100", "Ordered Qty": "100", "Size": "S"},
                    {"Seq": "3", "Entered Qty": "100", "Ordered Qty": "100", "Size": "XS"},
                    {"Seq": "1", "Entered Qty": "100", "Ordered Qty": "100", "Size": "M"},
                ]],
            },
            {
                "page": "page_9, page_10",
                "kv_display": {"ordered_quantity": "300"},
                "kv_normalized": {"ordered_quantity": "300"},
                "anchor_values": {"ordered_quantity": {"300"}},
                "tables": [],
            },
        ]

        tables, size_map, used_pages = _tables_for_size_compare(pages, 1)

        self.assertTrue(tables)
        self.assertEqual(used_pages, ["page_5, page_6"])
        self.assertEqual(size_map, {"M": 100, "S": 100, "XS": 100})

    def test_excel_heel_drop_template_splits_rows_and_maps_to_pdf_pages(self):
        result = compare_extractions(
            _build_nike_heel_drop_pdf(),
            _build_nike_heel_drop_excel(),
            source_type_a="pdf",
            source_type_b="excel",
        )

        self.assertEqual(result["summary"]["page_mapping"]["mapped_pairs"], 2)
        self.assertEqual(result["summary"]["page_mapping"]["unmapped_in_b"], 0)
        self.assertEqual(result["page_mappings"][0]["page_b"], "page_1_row_1")
        self.assertEqual(result["page_mappings"][1]["page_b"], "page_1_row_2")

        first_table = result["page_comparisons"][0]["table_rows"][0]
        meta_by_field = {row["field"]: row for row in first_table["metadata_rows"]}
        self.assertEqual(meta_by_field["heel_drop_type"]["status"], "matched")
        self.assertEqual(meta_by_field["ordered_quantity"]["status"], "matched")
        self.assertEqual(first_table["metadata_status"], "matched")

    def test_excel_bis_template_splits_rows_and_compares_line_metadata(self):
        result = compare_extractions(
            _build_nike_bis_pdf(),
            _build_nike_bis_excel(),
            source_type_a="pdf",
            source_type_b="excel",
        )

        self.assertEqual(result["summary"]["page_mapping"]["mapped_pairs"], 2)
        self.assertEqual(result["summary"]["page_mapping"]["unmapped_in_b"], 0)
        self.assertEqual(result["page_mappings"][0]["page_b"], "page_1_row_1")
        self.assertEqual(result["page_mappings"][1]["page_b"], "page_1_row_2")

        first_table = result["page_comparisons"][0]["table_rows"][0]
        meta_by_field = {row["field"]: row for row in first_table["metadata_rows"]}
        self.assertEqual(meta_by_field["factory_code"]["status"], "matched")
        self.assertEqual(meta_by_field["is_no"]["status"], "matched")
        self.assertEqual(meta_by_field["type_optional"]["status"], "matched")
        self.assertEqual(first_table["metadata_status"], "matched")

    def test_nike_line_block_excel_maps_pdf_lines_to_l_blocks(self):
        result = compare_extractions(
            _build_nike_line_block_pdf(),
            _build_nike_line_block_excel(),
            source_type_a="pdf",
            source_type_b="excel",
        )

        self.assertEqual(result["summary"]["page_mapping"]["mapped_pairs"], 6)
        self.assertEqual(result["summary"]["page_mapping"]["unmapped_in_b"], 0)
        self.assertEqual(result["page_mappings"][0]["page_b"], "page_1_line_l1")
        self.assertEqual(result["page_mappings"][3]["page_b"], "page_1_line_l4")

        first_table = result["page_comparisons"][0]["table_rows"][0]
        self.assertEqual(first_table["status"], "matched")
        self.assertEqual(len(first_table["size_rows"]), 6)
        self.assertTrue(all(row["status"] == "matched" for row in first_table["size_rows"]))

        meta_by_field = {row["field"]: row for row in first_table["metadata_rows"]}
        self.assertEqual(meta_by_field["ordered_item"]["status"], "matched")
        self.assertEqual(meta_by_field["country_of_origin"]["status"], "matched")
        self.assertEqual(meta_by_field["size_matrix"]["status"], "matched")
        self.assertEqual(meta_by_field["inseam_style"]["status"], "matched")
        self.assertEqual(meta_by_field["fit_modifier"]["status"], "matched")
        self.assertEqual(meta_by_field["ordered_quantity"]["status"], "matched")
        self.assertNotIn("garment_style", meta_by_field)
        self.assertEqual(first_table["metadata_status"], "matched")

        kv_by_field = {row["field"]: row for row in result["page_comparisons"][0]["kv_rows"]}
        self.assertEqual(kv_by_field["fit_modifier"]["status"], "matched")

        fourth_table = result["page_comparisons"][3]["table_rows"][0]
        self.assertEqual(fourth_table["status"], "matched")
        self.assertEqual(len(fourth_table["size_rows"]), 6)

        third_table = result["page_comparisons"][2]["table_rows"][0]
        self.assertEqual(third_table["size_rows"][0]["size"], "MTT")
        self.assertEqual(third_table["size_rows"][0]["status"], "matched")

    def test_nike_line_block_excel_maps_lost_header_across_pages(self):
        result = compare_extractions(
            _build_nike_line_block_pdf(),
            _build_nike_line_block_excel_lost_header(),
            source_type_a="pdf",
            source_type_b="excel",
        )

        self.assertEqual(result["summary"]["page_mapping"]["mapped_pairs"], 6)
        self.assertEqual(result["summary"]["page_mapping"]["unmapped_in_b"], 0)
        self.assertEqual(result["page_mappings"][0]["page_b"], "page_1_line_l1")
        self.assertEqual(result["page_mappings"][1]["page_b"], "page_2_line_l2")
        self.assertEqual(result["page_mappings"][3]["page_b"], "page_2_line_l4")

        first_table = result["page_comparisons"][0]["table_rows"][0]
        self.assertEqual(first_table["status"], "matched")
        self.assertTrue(all(row["status"] == "matched" for row in first_table["size_rows"]))

        meta_by_field = {row["field"]: row for row in first_table["metadata_rows"]}
        self.assertEqual(meta_by_field["ordered_item"]["status"], "matched")
        self.assertEqual(meta_by_field["size_matrix"]["status"], "matched")
        self.assertEqual(meta_by_field["inseam_style"]["status"], "matched")
        self.assertEqual(meta_by_field["fit_modifier"]["status"], "matched")
        self.assertEqual(meta_by_field["ordered_quantity"]["status"], "matched")

    def test_multi_order_container_maps_first_bundle_to_849(self):
        result = compare_extractions(
            _build_multi_order_container(),
            _build_split_order_849(),
            source_type_a="pdf",
            source_type_b="pdf",
        )

        self.assertEqual(result["mode"], "split_table_plugin_v1")
        self.assertEqual(result["page_mappings"][0]["page_a"], "page_1, page_2, page_3")
        self.assertEqual(result["page_mappings"][0]["page_b"], "page_1, page_2")
        self.assertEqual(result["page_comparisons"][0]["table_rows"][0]["comparison_type"], "semantic_order_table")
        self.assertEqual(len(result["page_comparisons"][0]["table_rows"][0]["order_rows"]), 6)
        self.assertEqual(result["summary"]["tables"]["matched"], 1)
        self.assertEqual(result["summary"]["tables"]["different"], 0)
        self.assertEqual(result["summary"]["page_mapping"]["unmapped_in_a"], 1)
        self.assertEqual(result["summary"]["page_mapping"]["unmapped_in_b"], 0)

    def test_multi_order_container_maps_second_bundle_to_850(self):
        result = compare_extractions(
            _build_multi_order_container(),
            _build_split_order_850(),
            source_type_a="pdf",
            source_type_b="pdf",
        )

        self.assertEqual(result["mode"], "split_table_plugin_v1")
        self.assertEqual(result["page_mappings"][0]["page_a"], "page_4, page_5, page_6")
        self.assertEqual(result["page_mappings"][0]["page_b"], "page_1, page_2")
        self.assertEqual(result["page_comparisons"][0]["table_rows"][0]["comparison_type"], "semantic_order_table")
        self.assertEqual(len(result["page_comparisons"][0]["table_rows"][0]["order_rows"]), 6)
        self.assertEqual(result["summary"]["tables"]["matched"], 0)
        self.assertEqual(result["summary"]["tables"]["different"], 1)
        self.assertEqual(result["summary"]["page_mapping"]["unmapped_in_a"], 1)
        self.assertEqual(result["summary"]["page_mapping"]["unmapped_in_b"], 0)

        line_1 = result["page_comparisons"][0]["table_rows"][0]["order_rows"][0]
        size_category = next(cell for cell in line_1["cells"] if cell["header"] == "Size category")
        self.assertEqual(size_category["status"], "missing")
        self.assertEqual(line_1["status"], "missing")

    def test_default_compare_path_stays_active_for_regular_pdfs(self):
        result = compare_extractions(
            _build_simple_single_order("PO-ONE", 12),
            _build_simple_single_order("PO-ONE", 12),
            source_type_a="pdf",
            source_type_b="pdf",
        )

        self.assertEqual(result["mode"], "anchor_page_mapping_v2")

    def test_total_quantity_ignores_minimum_order_quantity_noise(self):
        data_a = {
            "pdf_kv_pairs": {
                "page_1": {
                    "Customer PO No": "PO12345",
                    "Ordered Quantity": "1024",
                }
            }
        }
        data_b = {
            "pdf_kv_pairs": {
                "page_1": {
                    "Customer PO No": "PO12345",
                    "1) Mimimum Order Quantity": "300piecesperSKU2)Production",
                    "Total": "1024",
                }
            }
        }

        result = compare_extractions(
            data_a,
            data_b,
            source_type_a="pdf",
            source_type_b="pdf",
        )

        quantity_row = next(row for row in result["kv_rows"] if row["field"] == "ordered_quantity")
        self.assertEqual(quantity_row["status"], "matched")
        self.assertEqual(quantity_row["a_value"], "1024")
        self.assertEqual(quantity_row["b_value"], "1024")

    def test_invalid_ordered_item_skips_when_only_present_on_one_side(self):
        long_item = "THIS-ORDERED-ITEM-CODE-IS-WAY-TOO-LONG-BUT-SHOULD-STILL-SHOW-1234567890"
        data_a = {
            "pdf_kv_pairs": {
                "page_1": {
                    "Customer PO No": "PO12345",
                    "Ordered Item": long_item,
                }
            }
        }
        data_b = {
            "pdf_kv_pairs": {
                "page_1": {
                    "Customer PO No": "PO12345",
                }
            }
        }

        result = compare_extractions(
            data_a,
            data_b,
            source_type_a="pdf",
            source_type_b="pdf",
        )

        self.assertFalse(any(row["field"] == "ordered_item" for row in result["kv_rows"]))

    def test_item_number_skips_when_only_present_on_one_side(self):
        data_a = {
            "pdf_kv_pairs": {
                "page_1": {
                    "Customer PO No": "PO12345",
                }
            }
        }
        data_b = {
            "pdf_kv_pairs": {
                "page_1": {
                    "Customer PO No": "PO12345",
                }
            },
            "pdf_tables": {
                "page_1": [[
                    {
                        "Item Number": "WA113791A",
                    }
                ]]
            }
        }

        result = compare_extractions(
            data_a,
            data_b,
            source_type_a="pdf",
            source_type_b="pdf",
        )

        self.assertFalse(any(row["field"] == "item_number" for row in result["kv_rows"]))

    def test_total_placeholder_does_not_surface_as_ordered_item(self):
        data_a = {
            "pdf_kv_pairs": {
                "page_1": {
                    "Customer PO No": "PO12345",
                    "Ordered Item": "IM#1058525",
                }
            }
        }
        data_b = {
            "pdf_kv_pairs": {
                "page_1": {
                    "Customer PO No": "PO12345",
                }
            },
            "pdf_tables": {
                "page_1": [[
                    {
                        "ITEM CODE": "Total:",
                    }
                ]]
            }
        }

        result = compare_extractions(
            data_a,
            data_b,
            source_type_a="pdf",
            source_type_b="pdf",
        )

        self.assertFalse(any(row["field"] == "ordered_item" for row in result["kv_rows"]))

    def test_nike_template_size_matrix_anchor_maps_truncated_order_number(self):
        data_a = {
            "pdf_kv_pairs": {
                "page_1": {
                    "Customer PO No": "DDV−2026−0273−T",
                    "Ordered Item": "IM1023170",
                    "Ordered Qty": "8215",
                    "Line Number": "2.1",
                }
            },
            "pdf_tables": {
                "page_1": [[
                    {"Seq": "1", "Entered Qty": "8215", "Ordered Qty": "8215", "Size": "1SIZE"},
                    {"Seq": "1", "Field Name": "SIZE PALLETS", "Default Value": "476192 1SIZE"},
                ]]
            },
        }
        data_b = {
            "pdf_kv_pairs": {
                "page_1": {
                    "Your Order Number": "DDV-2026-0",
                    "Nike IM#": "IM1023170",
                    "Sizematrix #": "476192",
                    "Season Code": "SP26",
                }
            }
        }

        result = compare_extractions(
            data_a,
            data_b,
            source_type_a="pdf",
            source_type_b="excel",
        )

        self.assertEqual(result["summary"]["page_mapping"]["mapped_pairs"], 1)
        self.assertEqual(result["page_mappings"][0]["page_a"], "page_1")
        self.assertEqual(result["page_mappings"][0]["page_b"], "page_1")

    def test_nike_template_promotes_logo_and_silhouette_fields_from_tables(self):
        data_a = {
            "pdf_kv_pairs": {
                "page_1": {
                    "Customer PO No": "DDV−2026−0272−T",
                    "Ordered Item": "IM1023170",
                    "Ordered Qty": "300",
                    "Line Number": "1.1",
                }
            },
            "pdf_tables": {
                "page_1": [[
                    {"Seq": "1", "Field Name": "CATEGORY LOGOS", "Code Value": "IM1022957"},
                    {"Seq": "2", "Field Name": "FIT SYSTEM LOGOS OPTIONAL", "Code Value": "IM727760"},
                    {"Seq": "3", "Field Name": "FRANCHISE", "Code Value": "IM1017147"},
                    {"Seq": "1", "Field Name": "SIZE PALLETS", "Default Value": "95245 S/M"},
                ]]
            },
        }
        data_b = {
            "pdf_kv_pairs": {
                "page_1": {
                    "Your Order Number": "DDV-2026-0272-T",
                    "Nike IM#": "IM1023170",
                    "Sizematrix #": "95245",
                    "Season Code": "FA26",
                    "Category Logo": "IM1022957",
                    "Fit System Logo": "IM727760",
                    "Silhouette (optional)": "IM1017147",
                }
            }
        }

        result = compare_extractions(
            data_a,
            data_b,
            source_type_a="pdf",
            source_type_b="excel",
        )

        rows_by_field = {row["field"]: row for row in result["kv_rows"]}
        self.assertEqual(rows_by_field["category_logo"]["status"], "matched")
        self.assertEqual(rows_by_field["fit_system_logo"]["status"], "matched")
        self.assertEqual(rows_by_field["silhouette_optional"]["status"], "matched")
        self.assertEqual(rows_by_field["ordered_item"]["status"], "matched")

    def test_nike_template_size_range_matrix_matches_line_level_summary(self):
        data_a = {
            "pdf_kv_pairs": {
                "page_1": {
                    "Customer PO No": "DDV−2026−0272−T",
                    "Ordered Item": "IM1023170",
                    "Ordered Qty": "300",
                    "Line Number": "1.1",
                }
            },
            "pdf_tables": {
                "page_1": [
                    [{"Seq": "1", "Entered Qty": "300", "Ordered Qty": "300", "Size": ""}],
                    [{"Seq": "1", "Field Name": "SIZE PALLETS", "Default Value": "95245 S/M"}],
                ]
            },
        }
        data_b = {
            "pdf_kv_pairs": {
                "page_1": {
                    "Your Order Number": "DDV-2026-0272-T",
                    "Nike IM#": "IM1023170",
                    "Sizematrix #": "95245",
                    "Season Code": "FA26",
                }
            },
            "pdf_tables": {
                "page_1": [[
                    {"COL_0": "Size range:", "COL_1": "S/M", "COL_2": "M/L", "COL_3": "L/XL"},
                    {"COL_0": "Quantity:", "COL_1": "300", "COL_2": "", "COL_3": ""},
                ]]
            },
        }

        result = compare_extractions(
            data_a,
            data_b,
            source_type_a="pdf",
            source_type_b="excel",
        )

        table_row = result["table_rows"][0]
        self.assertEqual(table_row["size_status"], "matched")
        self.assertEqual(table_row["size_map_a"], {"S/M": 300})
        self.assertEqual(table_row["size_map_b"], {"S/M": 300})

    def test_ordered_quantity_uses_size_table_total_when_excel_total_blank(self):
        data_a = {
            "pdf_kv_pairs": {
                "page_1": {
                    "Customer PO No": "DDV-2026-0272-T",
                    "Ordered Item": "IM1023170",
                    "Ordered Quantity": "300",
                    "Sizematrix #": "95245",
                },
                "page_2": {
                    "Customer PO No": "DDV-2026-0273-T",
                    "Ordered Item": "IM1023170",
                    "Ordered Quantity": "8215",
                    "Sizematrix #": "476192",
                },
                "page_3": {
                    "Customer PO No": "DDV-2026-0274-T",
                    "Ordered Item": "IM1023170",
                    "Ordered Quantity": "3200",
                    "Sizematrix #": "9687",
                },
            },
            "pdf_tables": {
                "page_3": [[
                    {"Seq": "1", "Entered Qty": "465", "Ordered Qty": "465", "Size": "S"},
                    {"Seq": "2", "Entered Qty": "1085", "Ordered Qty": "1085", "Size": "M"},
                    {"Seq": "3", "Entered Qty": "1155", "Ordered Qty": "1155", "Size": "L"},
                    {"Seq": "4", "Entered Qty": "495", "Ordered Qty": "495", "Size": "XL"},
                ]]
            },
        }
        data_b = {
            "pdf_kv_pairs": {
                "page_1": {
                    "Your Order Number": "DDV-2026-0272-T",
                    "Nike IM#": "IM1023170",
                    "quantity_pcs": "300",
                    "Sizematrix #": "95245",
                },
                "page_2": {
                    "Your Order Number": "DDV-2026-0273-T",
                    "Nike IM#": "IM1023170",
                    "quantity_pcs": "8215",
                    "Sizematrix #": "476192",
                },
                "page_3": {
                    "Your Order Number": "DDV-2026-0274-T",
                    "Nike IM#": "IM1023170",
                    "Sizematrix #": "9687",
                    "Season Code": "SP26",
                },
            },
            "pdf_tables": {
                "page_3": [[
                    {"COL_0": "Size range:", "COL_1": "S", "COL_2": "M", "COL_3": "L", "COL_4": "XL"},
                    {"COL_0": "Quantity:", "COL_1": "465", "COL_2": "1085", "COL_3": "1155", "COL_4": "495"},
                ]]
            },
        }

        result = compare_extractions(
            data_a,
            data_b,
            source_type_a="pdf",
            source_type_b="excel",
        )

        page_3 = next(row for row in result["page_comparisons"] if row["page_b"] == "page_3")
        kv_by_field = {row["field"]: row for row in page_3["kv_rows"]}
        self.assertEqual(kv_by_field["ordered_quantity"]["status"], "matched")
        self.assertEqual(kv_by_field["ordered_quantity"]["a_value"], "3200")
        self.assertEqual(kv_by_field["ordered_quantity"]["b_value"], "3200")

        metadata_by_field = {
            row["field"]: row
            for row in page_3["table_rows"][0]["metadata_rows"]
        }
        self.assertEqual(metadata_by_field["ordered_quantity"]["status"], "matched")
        self.assertEqual(metadata_by_field["ordered_quantity"]["b_value"], "3200")

    def test_season_key_maps_to_season_code_and_rejects_header_noise(self):
        data_a = {
            "pdf_kv_pairs": {
                "page_1": {
                    "Customer PO No": "PO12345",
                    "Season": "S263",
                }
            }
        }
        data_b = {
            "pdf_kv_pairs": {
                "page_1": {
                    "Customer PO No": "PO12345",
                    "Season": "UPC-A/EAN-",
                }
            }
        }

        result = compare_extractions(
            data_a,
            data_b,
            source_type_a="pdf",
            source_type_b="pdf",
        )

        self.assertFalse(any(row["field"] == "season" for row in result["kv_rows"]))
        self.assertFalse(any(row["field"] == "season_code" for row in result["kv_rows"]))

    def test_native_excel_business_fields_are_reported_when_missing_from_pdf(self):
        data_a = {
            "pdf_kv_pairs": {
                "page_1": {
                    "Customer PO No": "26041453TBS-31",
                    "Ordered Item": "IM#1057983",
                    "Ordered Quantity": "615",
                    "Season Code": "SP27",
                    "Performance Size Matrix": "9687",
                    "Country of Origin": "MADE IN VIETNAM",
                },
            },
            "pdf_tables": {
                "page_1": [[
                    {"Seq": "1", "Entered Qty": "100", "Ordered Qty": "100", "Size": "XS"},
                    {"Seq": "2", "Entered Qty": "100", "Ordered Qty": "100", "Size": "S"},
                    {"Seq": "3", "Entered Qty": "100", "Ordered Qty": "100", "Size": "M"},
                    {"Seq": "4", "Entered Qty": "115", "Ordered Qty": "115", "Size": "L"},
                    {"Seq": "5", "Entered Qty": "100", "Ordered Qty": "100", "Size": "XL"},
                    {"Seq": "6", "Entered Qty": "100", "Ordered Qty": "100", "Size": "XXL"},
                ]]
            },
        }
        data_b = {
            "tables_json": {
                "page_1": [[
                    {
                        "Customer PO#": "26041453TBS-31",
                        "Item code Pls add IM# before the code": "1057983",
                        "Color": "00A BLACK/10A WHITE",
                        "Size": "XS",
                        "Special": "Made in: VIETNAM\nSize Matrix: 9687\nGarment Style Field: New Fit",
                        "PO_Remark": "LOOP LABEL",
                        "Qty": "100",
                        "Season": "SP27",
                        "Factory": "SNP",
                        "Order Company": "Sports City International Inc.",
                    },
                    {
                        "Customer PO#": "26041453TBS-31",
                        "Item code Pls add IM# before the code": "1057983",
                        "Color": "00A BLACK/10A WHITE",
                        "Size": "S",
                        "Special": "Made in: VIETNAM\nSize Matrix: 9687\nGarment Style Field: New Fit",
                        "PO_Remark": "LOOP LABEL",
                        "Qty": "100",
                        "Season": "SP27",
                        "Factory": "SNP",
                        "Order Company": "Sports City International Inc.",
                    },
                    {
                        "Customer PO#": "26041453TBS-31",
                        "Item code Pls add IM# before the code": "1057983",
                        "Color": "00A BLACK/10A WHITE",
                        "Size": "M",
                        "Special": "Made in: VIETNAM\nSize Matrix: 9687\nGarment Style Field: New Fit",
                        "PO_Remark": "LOOP LABEL",
                        "Qty": "100",
                        "Season": "SP27",
                        "Factory": "SNP",
                        "Order Company": "Sports City International Inc.",
                    },
                    {
                        "Customer PO#": "26041453TBS-31",
                        "Item code Pls add IM# before the code": "1057983",
                        "Color": "00A BLACK/10A WHITE",
                        "Size": "L",
                        "Special": "Made in: VIETNAM\nSize Matrix: 9687\nGarment Style Field: New Fit",
                        "PO_Remark": "LOOP LABEL",
                        "Qty": "115",
                        "Season": "SP27",
                        "Factory": "SNP",
                        "Order Company": "Sports City International Inc.",
                    },
                    {
                        "Customer PO#": "26041453TBS-31",
                        "Item code Pls add IM# before the code": "1057983",
                        "Color": "00A BLACK/10A WHITE",
                        "Size": "XL",
                        "Special": "Made in: VIETNAM\nSize Matrix: 9687\nGarment Style Field: New Fit",
                        "PO_Remark": "LOOP LABEL",
                        "Qty": "100",
                        "Season": "SP27",
                        "Factory": "SNP",
                        "Order Company": "Sports City International Inc.",
                    },
                    {
                        "Customer PO#": "26041453TBS-31",
                        "Item code Pls add IM# before the code": "1057983",
                        "Color": "00A BLACK/10A WHITE",
                        "Size": "2XL",
                        "Special": "Made in: VIETNAM\nSize Matrix: 9687\nGarment Style Field: New Fit",
                        "PO_Remark": "LOOP LABEL",
                        "Qty": "100",
                        "Season": "SP27",
                        "Factory": "SNP",
                        "Order Company": "Sports City International Inc.",
                    },
                ]]
            }
        }

        result = compare_extractions(data_a, data_b, source_type_a="pdf", source_type_b="excel")

        kv_by_field = {row["field"]: row for row in result["kv_rows"]}
        self.assertEqual(kv_by_field["color"]["status"], "missing")
        self.assertEqual(kv_by_field["po_remark"]["status"], "missing")
        self.assertEqual(kv_by_field["order_company"]["status"], "missing")

        table_row = result["table_rows"][0]
        self.assertEqual(table_row["size_status"], "matched")
        self.assertEqual(table_row["size_map_a"]["XXL"], 100)
        self.assertEqual(table_row["size_map_b"]["XXL"], 100)

    def test_size_aliases_2xs_and_2xl_match_xxs_and_xxl(self):
        data_a = {
            "pdf_kv_pairs": {
                "page_1": {
                    "Customer PO No": "26041459TBS-23",
                    "Ordered Item": "IM#1054293",
                    "Ordered Quantity": "200",
                },
            },
            "pdf_tables": {
                "page_1": [[
                    {"Seq": "1", "Entered Qty": "100", "Ordered Qty": "100", "Size": "XXS"},
                    {"Seq": "2", "Entered Qty": "100", "Ordered Qty": "100", "Size": "XXL"},
                ]]
            },
        }
        data_b = {
            "tables_json": {
                "page_1": [[
                    {
                        "Customer PO#": "26041459TBS-23",
                        "Item code Pls add IM# before the code": "1054293",
                        "Size": "2XS",
                        "Qty": "100",
                    },
                    {
                        "Customer PO#": "26041459TBS-23",
                        "Item code Pls add IM# before the code": "1054293",
                        "Size": "2XL",
                        "Qty": "100",
                    },
                ]]
            }
        }

        result = compare_extractions(data_a, data_b, source_type_a="pdf", source_type_b="excel")
        table_row = result["table_rows"][0]
        self.assertEqual(table_row["size_status"], "matched")
        self.assertEqual(table_row["size_map_a"], {"XXS": 100, "XXL": 100})
        self.assertEqual(table_row["size_map_b"], {"XXS": 100, "XXL": 100})

    def test_excel_only_item_group_is_reported_missing_from_pdf(self):
        data_a = {
            "pdf_kv_pairs": {
                "page_1": {
                    "Customer PO No": "26041462TBS-23",
                    "Ordered Item": "IM#1054283",
                    "Ordered Quantity": "100",
                },
            },
            "pdf_tables": {
                "page_1": [[
                    {"Seq": "1", "Entered Qty": "100", "Ordered Qty": "100", "Size": "XS"},
                ]]
            },
        }
        data_b = {
            "tables_json": {
                "page_1": [[
                    {
                        "Customer PO#": "26041462TBS-23",
                        "Item code Pls add IM# before the code": "1054283",
                        "Size": "XS",
                        "Qty": "100",
                        "Season": "SP27",
                    },
                    {
                        "Customer PO#": "26041462TBS-23",
                        "Item code Pls add IM# before the code": "906196",
                        "Color": "BLACK",
                        "Size": "S",
                        "Qty": "50",
                        "Season": "SP27",
                        "Order Company": "Sports City International Inc.",
                    },
                ]]
            }
        }

        result = compare_extractions(data_a, data_b, source_type_a="pdf", source_type_b="excel")

        missing_pairs = [
            page for page in result["page_comparisons"]
            if page["page_a"] == "__missing_in_pdf__"
        ]
        self.assertEqual(len(missing_pairs), 1)
        self.assertEqual(missing_pairs[0]["page_b"], "page_1_po_2")

        kv_by_field = {row["field"]: row for row in missing_pairs[0]["kv_rows"]}
        self.assertEqual(kv_by_field["customer_po_no"]["b_value"], "26041462TBS-23")
        self.assertEqual(kv_by_field["ordered_item"]["b_value"], "906196")
        self.assertEqual(kv_by_field["ordered_item"]["status"], "missing")
        self.assertEqual(kv_by_field["color"]["status"], "missing")
        self.assertEqual(kv_by_field["order_company"]["status"], "missing")

    def test_dbdr_garment_parts_rows_use_d_template_parser(self):
        header = [
            "Line #",
            "Part Number",
            "COO",
            None,
            "Garment Parts/Fiber Content",
            None,
            "Care Code",
            "Quantity",
        ]
        row = [
            "1",
            "CB844428A, CB844460A,\nCB844462A",
            "MADE IN MOROCCO",
            None,
            "66% ACRYLIC, 12%\nPOLYAMIDE, 11% WOOL,\n6% SILK, 5% OTHER FIBRES",
            None,
            "C09, EW17",
            "5310",
        ]

        self.assertTrue(_is_dbdr_garment_parts_header(header))
        self.assertEqual(
            _semantic_dbdr_garment_parts_row(row),
            {
                "Line #": "1",
                "Part Number": "CB844428A, CB844460A, CB844462A",
                "COO": "MADE IN MOROCCO",
                "Garment Parts/Fiber Content": "66% ACRYLIC, 12% POLYAMIDE, 11% WOOL, 6% SILK, 5% OTHER FIBRES",
                "Care Code": "C09, EW17",
                "Quantity": "5310",
            },
        )

    def test_split_order_both_blank_values_stay_matched(self):
        page_a = {
            "page": "page_1",
            "tables": [],
            "split_plugin_profile": {
                "order_rows": [{
                    "Line #": "1",
                    "Part Number": "CB558914A",
                    "CE & UKCA_Mark": "NO",
                    "Style/material#": "ERJFB03491",
                    "Season and Date": "S263",
                    "Utah Sterilization Permit No.": "",
                    "Color code": "KVJ0",
                    "UPC-A/EAN-13": "3616751367001",
                    "Size category": "",
                    "Size": "S - P - CH - 27 - 160/64A",
                    "Quantity": "75",
                }]
            },
        }
        page_b = {
            "page": "page_1",
            "tables": [],
            "split_plugin_profile": {
                "order_rows": [{
                    "Line #": "1",
                    "Part Number": "CB558914A",
                    "CE & UKCA_Mark": "NO",
                    "Style/material#": "ERJFB03491",
                    "Season and Date": "S263",
                    "Utah Sterilization Permit No.": "",
                    "Color code": "KVJ0",
                    "UPC-A/EAN-13": "3616751367001",
                    "Size category": "",
                    "Size": "S - P - CH - 27 - 160/64A",
                    "Quantity": "75",
                }]
            },
        }

        rows, _summary = _compare_split_plugin_order_table(page_a, page_b)
        line_1 = rows[0]["order_rows"][0]
        size_category = next(cell for cell in line_1["cells"] if cell["header"] == "Size category")
        permit_no = next(cell for cell in line_1["cells"] if cell["header"] == "Utah Sterilization Permit No.")

        self.assertEqual(size_category["status"], "matched")
        self.assertEqual(permit_no["status"], "matched")
        self.assertEqual(line_1["status"], "matched")

    def test_mapped_pairs_expose_line_order_signal(self):
        result = compare_extractions(
            _build_multi_order_container(),
            _build_split_order_849(),
            source_type_a="pdf",
            source_type_b="pdf",
        )

        signal = result["page_comparisons"][0]["prominent_signal"]
        self.assertEqual(signal["label"], "Line / Order")
        self.assertEqual(signal["value"], "1.1")
        self.assertEqual(signal["status"], "missing")

    @patch("extraction_model.views._pdf_repair_paths", return_value=["dummy.pdf"])
    @patch("extraction_model.views._extract_dbdr_order_tables")
    @patch("extraction_model.views._extract_boardriders_order_tables")
    def test_normalize_pdf_payload_keeps_dbdr_cut_style_table(
        self,
        mock_boardriders,
        mock_dbdr,
        _mock_paths,
    ):
        payload = _build_dbdr_display_payload()
        dbdr_tables = payload["pdf_tables"]

        mock_boardriders.return_value = {"page_2": _build_legacy_total_only_table()}
        mock_dbdr.return_value = dbdr_tables

        normalized = _normalize_pdf_kv_payload(payload, pdf_path="dummy.pdf")
        page_tables = normalized["pdf_tables"]["page_2"]

        self.assertEqual(len(page_tables), 1)
        self.assertIn("Cut", page_tables[0][0])
        self.assertNotIn("Part Number", page_tables[0][0])
        self.assertEqual(page_tables[0][0]["Line #"], "1")
        self.assertEqual(page_tables[0][-1]["Line #"], "Total Quantity")


class AdVariableCaptureTests(unittest.TestCase):
    def test_ad_design_split_keeps_full_field_names(self):
        self.assertEqual(
            _ad_smart_design_split("QUALITY Agility®"),
            ("QUALITY", "Agility®"),
        )
        self.assertEqual(
            _ad_smart_design_split("MATERIAL QUALITY C4049CH−WHT"),
            ("MATERIAL QUALITY", "C4049CH-WHT"),
        )
        self.assertEqual(
            _ad_smart_design_split("PRINT COLOUR − FACE 1 BLACK"),
            ("PRINT COLOUR - FACE 1", "BLACK"),
        )
        self.assertEqual(
            _ad_smart_design_split("FINISHING INSTRUSTIONS 2 CUT SINGLE"),
            ("FINISHING INSTRUSTIONS 2", "CUT SINGLE"),
        )

    def test_extract_ad_tables_keeps_line_level_detail_rows(self):
        lines = [
            "AD Variable Data Capture Report",
            "DESIGN DETAILS",
            "Field Name Default Value",
            "LABEL WIDTH 17",
            "LABEL LENGTH 21",
            "MATERIAL QUALITY C4049CH−WHT",
            "MATERIAL COLOUR WHITE",
            "PRINT COLOUR − FACE 1 BLACK",
            "PRINT COLOUR − REVERSE 1 NA",
            "FINISHING INSTRUSTIONS 1 COLD CUT",
            "FINISHING INSTRUSTIONS 2 CUT SINGLE",
            "LAYOUT DETAILS : Label Reference NIKEINDIABISLA",
            "Field Name Default Value Code Description Level",
            "FACTORY CODE 60 FACTORY CODE LINE",
            "IS NO 184 DESCRIPTION LINE 1 LINE",
            "TYPE OPTIONAL 185 DESCRIPTION LINE 2 LINE",
            "ORDER LEVEL SUMMARY",
            "Seq Code Field Name Code Description",
            "LINE LEVEL SUMMARY",
            "Seq Entered Qty Ordered Qty",
            "1 132 132",
            "FACTORY CODE : 4100245574",
            "IS NO : IS 15844 − Part1",
            "TYPE OPTIONAL : Type 0",
        ]
        full_text = {"page_1": {str(i): line for i, line in enumerate(lines)}}

        tables = extract_ad_report_tables(full_text)
        page_tables = tables["page_1"]

        design_table = next(
            table for table in page_tables
            if table and isinstance(table[0], dict) and table[0].get("Field Name") == "LABEL WIDTH"
        )
        self.assertIn(
            {"Field Name": "PRINT COLOUR - FACE 1", "Default Value": "BLACK"},
            design_table,
        )
        self.assertIn(
            {"Field Name": "PRINT COLOUR - REVERSE 1", "Default Value": "NA"},
            design_table,
        )

        qty_table = next(
            table for table in page_tables
            if table and isinstance(table[0], dict) and "Entered Qty" in table[0]
        )
        self.assertEqual(
            qty_table,
            [{"Seq": "1", "Entered Qty": "132", "Ordered Qty": "132", "Size": ""}],
        )

        line_detail_table = next(
            table for table in page_tables
            if table and isinstance(table[0], dict) and set(table[0].keys()) == {"Seq", "Field Name", "Default Value"}
        )
        self.assertEqual(
            line_detail_table,
            [
                {"Seq": "1", "Field Name": "FACTORY CODE", "Default Value": "4100245574"},
                {"Seq": "1", "Field Name": "IS NO", "Default Value": "IS 15844 - Part1"},
                {"Seq": "1", "Field Name": "TYPE OPTIONAL", "Default Value": "Type 0"},
            ],
        )

    def test_ad_line_level_continuation_stays_with_matching_line_number(self):
        page_6_lines = [
            "AD Variable Data Capture Report",
            "Order Number 137504634",
            "Line Number 3.1",
            "Customer PO No 906100",
            "LINE LEVEL SUMMARY",
            "Seq Entered Qty Ordered Qty",
            "1 100 100",
            "SIZE : M",
            "2 100 100",
            "SIZE : S",
        ]
        page_7_lines = [
            "AD Variable Data Capture Report",
            "Order Number 137504634",
            "Line Number 4.1",
            "Customer PO No 906109",
            "DESIGN DETAILS",
            "LINE LEVEL SUMMARY",
        ]
        page_8_lines = [
            "AD Variable Data Capture Report",
            "Order Number 137504634",
            "Line Number 4.1",
            "Customer PO No 906109",
            "Seq Entered Qty Ordered Qty",
            "1 100 100",
            "SIZE : 3XL",
            "2 100 100",
            "SIZE : L",
            "3 100 100",
            "SIZE : M",
        ]
        full_text = {
            "page_6": {str(i): line for i, line in enumerate(page_6_lines)},
            "page_7": {str(i): line for i, line in enumerate(page_7_lines)},
            "page_8": {str(i): line for i, line in enumerate(page_8_lines)},
        }

        tables = extract_ad_report_tables(full_text)
        page_6_qty_table = next(
            table for table in tables["page_6"]
            if table and isinstance(table[0], dict) and "Entered Qty" in table[0]
        )
        page_8_qty_table = next(
            table for table in tables["page_8"]
            if table and isinstance(table[0], dict) and "Entered Qty" in table[0]
        )

        self.assertEqual(
            page_6_qty_table,
            [
                {"Seq": "1", "Entered Qty": "100", "Ordered Qty": "100", "Size": "M"},
                {"Seq": "2", "Entered Qty": "100", "Ordered Qty": "100", "Size": "S"},
            ],
        )
        self.assertEqual(
            page_8_qty_table,
            [
                {"Seq": "1", "Entered Qty": "100", "Ordered Qty": "100", "Size": "3XL"},
                {"Seq": "2", "Entered Qty": "100", "Ordered Qty": "100", "Size": "L"},
                {"Seq": "3", "Entered Qty": "100", "Ordered Qty": "100", "Size": "M"},
            ],
        )

    def test_qc_download_maps_ad_variable_capture_rows(self):
        data = {
            "pdf_kv_pairs": {
                "page_1": {
                    "Engineering Number": "3517915",
                    "Order Number": "138046199",
                    "Line Number": "1.1",
                    "Item Number": "CB726230A",
                    "Ordered Quantity": "3992",
                    "Customer PO No": "Interloop260505",
                    "Format Number": "F3517915-1",
                    "Ordered Item": "NBBMG24",
                },
            },
            "pdf_tables": {
                "page_1": [
                    [
                        {"Seq": "17", "Code": "187", "Field Name": "Size Category S126", "Code Value": "", "Description": ""},
                        {"Seq": "18", "Code": "188", "Field Name": "JAPAN MARKET FIBRE SUMMARY", "Code Value": "yes", "Description": ""},
                    ],
                    [
                        {"Seq": "1", "Field Name": "SKU CODE", "Default Value": "IS62V7FB_NNY 012"},
                        {"Seq": "1", "Field Name": "COLOR NAME", "Default Value": "NB NAVY"},
                        {"Seq": "1", "Field Name": "COLOR CODE", "Default Value": "NNY"},
                    ],
                    [
                        {"Seq": "1", "Entered Qty": "210", "Ordered Qty": "210", "Size": "12M"},
                    ],
                ],
            },
        }

        records, order_columns = _qc_collect_records(data)

        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertEqual(record["order_fields"]["Size Category"], "S126")
        self.assertEqual(record["order_fields"]["JAPAN MARKET"], "yes")
        self.assertIn("Size Category", order_columns)
        self.assertEqual(record["line_rows"][0]["SKU CODE"], "IS62V7FB_NNY 012")
        self.assertEqual(record["line_rows"][0]["COLOR NAME"], "NB NAVY")
        self.assertEqual(record["line_rows"][0]["COLOR CODE"], "NNY")


class FileConversionMergeTests(unittest.TestCase):
    def test_expand_nike_line_label_merges_fills_item_rows_only(self):
        wb = Workbook()
        ws = wb.active

        item_rows = [37, 39, 41, 43, 45, 47, 49]
        for idx, row_idx in enumerate(item_rows, start=1):
            ws.cell(row_idx, 1).value = idx
            ws.cell(row_idx, 2).value = "LABEL"
            ws.cell(row_idx, 4).value = "IM#1062369/710384/"

        ws.cell(51, 1).value = 8
        ws.cell(51, 2).value = "LABEL"
        ws.cell(51, 4).value = "IM#1062369/710384/"
        ws.cell(51, 12).value = "L2"

        ws.merge_cells("L37:L49")
        ws["L37"] = "L1"

        changed = _expand_nike_line_label_merges(wb)

        self.assertEqual(changed, 1)
        self.assertFalse(any(str(m) == "L37:L49" for m in ws.merged_cells.ranges))
        for row_idx in item_rows:
            self.assertEqual(ws.cell(row_idx, 12).value, "L1")
        for row_idx in [38, 40, 42, 44, 46, 48]:
            self.assertIn(ws.cell(row_idx, 12).value, (None, ""))
        self.assertEqual(ws.cell(51, 12).value, "L2")

    def test_expand_nike_line_label_merges_skips_non_nike_sheets(self):
        wb = Workbook()
        ws = wb.active

        ws.merge_cells("D5:D10")
        ws["D5"] = "L1"

        changed = _expand_nike_line_label_merges(wb)

        self.assertEqual(changed, 0)
        self.assertTrue(any(str(m) == "D5:D10" for m in ws.merged_cells.ranges))
        self.assertEqual(ws["D5"].value, "L1")


if __name__ == "__main__":
    unittest.main()
