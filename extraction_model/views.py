# D - new

from asyncio import run

from django.shortcuts import render, redirect, get_object_or_404
from django.contrib import messages
from django.contrib.auth import authenticate, login as auth_login, logout as auth_logout
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.tokens import default_token_generator
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.mail import EmailMultiAlternatives
from django.http import JsonResponse, HttpResponse
from django.views.decorators.http import require_POST
from django.contrib.auth.models import User
from django.conf import settings
from django.template.loader import render_to_string
from django.utils.encoding import force_bytes, force_str
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode
from django.db.models import F
import os
import json
import copy
import re
from io import BytesIO

from .forms import SignUpForm
from .models import (
    UploadJob,
    UploadedFile,
    ExtractionPage,
    UserProfile,
    ComparisonRun,
    ComparisonPagePair,
)
from .comparison import compare_extractions
from .compare_logging import build_compare_log_path, capture_compare_logs
from xl import process_uploaded_inputs
from django.views.decorators.cache import never_cache

from django.core.paginator import Paginator
from django.contrib.auth.decorators import login_required
from django.views.decorators.cache import never_cache
import time as pytime

from extraction_model.invoice_extraction import (
    _postprocess_flat_kv_pairs,
    _sync_page_wise_from_flat_kv,
    _sync_page_wise_tables,
    _augment_kv_from_full_text,
    _augment_pdf_tables_from_full_text,
    # _dedupe_repeated_line_level_tables,
    _repair_ad_order_summary_tables,
    _drop_empty_compulsory_col_tables,
    _normalize_zoom_form_layout_tables,
    _drop_ad_consumed_line_level_continuation_pages,
    _extract_boardriders_order_tables,
    _extract_dbdr_order_tables,
    _is_dbdr_cut_style_pdf,
    _prefer_dbdr_order_tables,
    _prefer_semantic_order_tables,
    priority,
)
from .models import CarterRun
from .carter_mapping import run_carter_mapping

from django.db.models import Q
from django.db.models import Q as DQ
from django.db.models import Count
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
COMPARISON_DATA_VERSION = 9

def _build_payload_from_pages(file_obj):
    """
    Reconstruct the full extracted-data dict from ExtractionPage rows so the
    rest of the pipeline (normalization, comparison) sees the same shape it
    always expected.

    - Image files: kv_pairs is a flat dict  → return it directly + table_data
    - PDF / Excel: kv_pairs is a list of rows → rebuild page-keyed dicts
    """
    pages = list(ExtractionPage.objects.filter(file=file_obj).order_by("page_number"))
    if not pages:
        return {}

    first_kv = pages[0].kv_pairs

    if isinstance(first_kv, dict):
        # Image: single page with a flat KV dict
        result = dict(first_kv)
        result["table_data"] = pages[0].cleaned_tables
        return result

    # PDF / Excel: rebuild page-keyed dicts
    pdf_kv_pairs = {}
    pdf_full_text = {}
    pdf_tables = {}
    page_wise = {}
    excel_tables = {}
    grouped_sections = []

    for page in pages:
        key = f"page_{page.page_number}"
        pdf_kv_pairs[key] = page.kv_pairs
        pdf_full_text[key] = page.full_text
        pdf_tables[key] = page.cleaned_tables
        page_wise[key] = {
            "header_information": [],
            "other_information": {},
            "tables": page.cleaned_tables,
        }
        if page.excel_tables:
            excel_tables[key] = page.excel_tables
        if not grouped_sections and page.grouped_sections:
            grouped_sections = page.grouped_sections

    return {
        "pdf_kv_pairs": pdf_kv_pairs,
        "pdf_full_text": pdf_full_text,
        "full_text": pdf_full_text,
        "pdf_tables": pdf_tables,
        "tables_json": pdf_tables,
        "page_wise": page_wise,
        "excel_tables": excel_tables,
        "grouped_sections": grouped_sections,
    }


def _pdf_repair_paths(pdf_path):
    paths = []

    if pdf_path:
        paths.append(pdf_path)

        base = os.path.basename(pdf_path)
        stem, ext = os.path.splitext(base)
        if ext.lower() == ".pdf":
            paths.append(os.path.join(settings.MEDIA_ROOT, "processing", f"{stem}_normalized.pdf"))

    seen = set()
    out = []
    for path in paths:
        if not path:
            continue
        norm = os.path.abspath(path)
        if norm in seen or not os.path.exists(norm):
            continue
        seen.add(norm)
        out.append(norm)

    return out


def _normalize_pdf_kv_payload(data, pdf_path=None):
    """
    Universal display/compare-time KV repair.
    Keeps extraction logic unchanged and fixes old stored rows as well.
    """
    if not isinstance(data, dict):
        return data

    payload = copy.deepcopy(data)
    pdf_kv_pairs = payload.get("pdf_kv_pairs")
    pdf_full_text = payload.get("pdf_full_text") or payload.get("full_text") or {}
    pdf_tables = payload.get("pdf_tables") or payload.get("tables_json")

    try:
        if isinstance(pdf_kv_pairs, dict):
            fixed_kv = _postprocess_flat_kv_pairs(pdf_kv_pairs)
            fixed_kv = _augment_kv_from_full_text(fixed_kv, pdf_full_text)
            payload["pdf_kv_pairs"] = fixed_kv

            page_wise = payload.get("page_wise")
            if isinstance(page_wise, dict):
                payload["page_wise"] = _sync_page_wise_from_flat_kv(page_wise, fixed_kv, priority)

        if isinstance(pdf_tables, dict):
            order_tables = {}
            for candidate_pdf in _pdf_repair_paths(pdf_path):
                order_tables = _extract_boardriders_order_tables(candidate_pdf)
                if order_tables:
                    break

            # fixed_tables = _augment_pdf_tables_from_full_text(pdf_tables, pdf_full_text)
            # fixed_tables = _dedupe_repeated_line_level_tables(fixed_tables)
            # fixed_tables = _prefer_semantic_order_tables(fixed_tables, order_tables)
            # fixed_tables = _drop_empty_compulsory_col_tables(fixed_tables)

            fixed_tables = _augment_pdf_tables_from_full_text(pdf_tables, pdf_full_text)
            fixed_tables = _repair_ad_order_summary_tables(fixed_tables)
            # The extractor already emits the final page-wise table set.
            # Re-running line-level dedupe here can hide legitimate repeated
            # size tables from the rendered output even though they are present
            # in the terminal/debug output and stored payload.
            fixed_tables = _prefer_semantic_order_tables(fixed_tables, order_tables)
            fixed_tables = _drop_empty_compulsory_col_tables(fixed_tables)
            fixed_tables = _normalize_zoom_form_layout_tables(fixed_tables)
            fixed_tables = _drop_ad_consumed_line_level_continuation_pages(
                fixed_tables,
                pdf_full_text,
            )

            if _is_dbdr_cut_style_pdf(pdf_full_text):
                dbdr_tables = {}
                for candidate_pdf in _pdf_repair_paths(pdf_path):
                    dbdr_tables = _extract_dbdr_order_tables(candidate_pdf)
                    if dbdr_tables:
                        break
                fixed_tables = _prefer_dbdr_order_tables(fixed_tables, dbdr_tables)

            payload["pdf_tables"] = fixed_tables
            payload["tables_json"] = fixed_tables

            page_wise = payload.get("page_wise")
            if isinstance(page_wise, dict):
                payload["page_wise"] = _sync_page_wise_tables(page_wise, fixed_tables)
    except Exception:
        return payload

    return payload


@login_required
@never_cache
def dashboard(request):
    return render(request, "dashboard.html")


import time as pytime

from django.http import JsonResponse
from django.core.paginator import Paginator
from django.contrib.auth.decorators import login_required

from .models import UploadJob


from django.core.paginator import Paginator
from django.http import JsonResponse
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.core.paginator import Paginator
from django.http import JsonResponse
from django.contrib.auth.decorators import login_required

@login_required
def api_dashboard_jobs(request):
    page = int(request.GET.get("page", 1))
    page_size = int(request.GET.get("page_size", 5))
    q = request.GET.get("q", "").strip()

    qs = UploadJob.objects.filter(user=request.user)

    if q:
        qs = qs.filter(
            Q(title__icontains=q)
        )

    qs = qs.order_by("-created_at")

    paginator = Paginator(qs, page_size)
    page_obj = paginator.get_page(page)

    start_index = (page - 1) * page_size
    total = paginator.count

    return JsonResponse({
        "page": page,
        "page_size": page_size,
        "total_jobs": total,
        "total_pages": paginator.num_pages,
        "jobs": [
            {
                "display_id": total - (start_index + idx),
                "job_id": job.id,
                "title": job.title or "Unnamed Record",
                "created_at": job.created_at.strftime("%b %d, %Y %I:%M %p"),
            }
            for idx, job in enumerate(page_obj)
        ]
    })


@login_required
@require_POST
def process_upload(request):
    uploaded_files = request.FILES.getlist("files")
    if not uploaded_files:
        return JsonResponse({"error": "No files uploaded. Use form-data key: files"}, status=400)

    job_title = request.POST.get("title", "").strip()

    result = process_uploaded_inputs(
        user=request.user,
        uploaded_files=uploaded_files,
        job_title=job_title or None
    )

    job_id = result.get("job_id")

    if request.accepts("text/html"):
        return redirect("job_detail", job_id=job_id)

    return JsonResponse(result, safe=False)


@login_required
@never_cache
def job_detail(request, job_id: int):
    job_filter = {"id": job_id}
    if not request.user.is_superuser:
        job_filter["user"] = request.user
    job = get_object_or_404(UploadJob, **job_filter)

    qs = (
        UploadJob.objects
        .order_by("-created_at")
        .values_list("id", flat=True)
    )
    if not request.user.is_superuser:
        qs = qs.filter(user=request.user)

    total = qs.count()

    try:
        index = list(qs).index(job.id)
        display_id = total - index
    except ValueError:
        display_id = None

    files = (
        UploadedFile.objects
        .filter(job=job)
        .select_related("derived_from")
        .order_by("-uploaded_at")
    )

    all_data = []
    for f in files:
        if f.file_type == "excel" and f.derived_files.exists():
            continue

        ext = os.path.splitext(f.original_name or "")[1].lower().replace(".", "")

        source_name = f.original_name
        if f.file_type == "pdf" and f.derived_from and f.derived_from.file_type == "excel":
            source_name = f.derived_from.original_name

        all_data.append({
            "file_id": f.id,
            "file_name": f.original_name,
            "display_name": source_name,
            "file_type": f.file_type,
            "extension": ext,
            "data": {},
            "is_converted_pdf": bool(f.file_type == "pdf" and f.derived_from_id),
            "derived_pdf_name": f.original_name if (f.file_type == "pdf" and f.derived_from_id) else None,
        })

    return render(request, "jsondata.html", {
        "job": job,
        "display_id": display_id,
        "files": all_data,
        "lazy_detail": True,
    })


@login_required
def api_job_file_extraction(request, job_id: int, file_id: int):
    job_filter = {"id": job_id}
    if not request.user.is_superuser:
        job_filter["user"] = request.user
    job = get_object_or_404(UploadJob, **job_filter)

    file_obj = get_object_or_404(
        UploadedFile.objects.select_related("derived_from", "job"),
        id=file_id,
        job=job,
    )

    if file_obj.file_type == "excel" and file_obj.derived_files.exists():
        return JsonResponse({"error": "This Excel file is represented by a derived PDF."}, status=404)

    data = _build_payload_from_pages(file_obj)
    data = _normalize_pdf_kv_payload(data, getattr(file_obj, "file_path", None))

    source_name = file_obj.original_name
    if file_obj.file_type == "pdf" and file_obj.derived_from and file_obj.derived_from.file_type == "excel":
        source_name = file_obj.derived_from.original_name

    return JsonResponse({
        "file_id": file_obj.id,
        "file_name": file_obj.original_name,
        "display_name": source_name,
        "file_type": file_obj.file_type,
        "extension": os.path.splitext(file_obj.original_name or "")[1].lower().replace(".", ""),
        "is_converted_pdf": bool(file_obj.file_type == "pdf" and file_obj.derived_from_id),
        "derived_pdf_name": file_obj.original_name if (file_obj.file_type == "pdf" and file_obj.derived_from_id) else None,
        "data": data,
    })


QC_HEADER_COLUMNS = [
    ("Engineering Number", ("eng", "eng#", "engine", "engineering number", "engineering no", "engineering")),
    ("Order Number",       ("order number", "order#", "order no", "your order number", "goes order number")),
    ("Line Number",        ("line number", "line#", "goes order line", "line no", "line #")),
    ("Item Number",        ("item number", "item#", "customer item number", "item no", "item #", "nike item code")),
    ("Ordered Quantity",   ("order quantity", "ordered quantity", "ordered qty", "ord qty", "order qty", "quantity", "quantity pcs")),
    ("Customer PO No",     ("customer po no", "customer po number", "customer po", "po no", "po no.", "customer po no.")),
    ("Format Number",      ("format", "format#", "format no", "format number", "gcw", "gcw# or color code")),
    ("Ordered Item",       ("order item", "ordered item", "nike im#", "nike im no", "ordered item number", "item code colorway")),
    ("Size",               ("size",)),
    ("Style Number",       ("style number", "style no", "style#", "style no.")),
    ("Artwork Hold",       ("artwork hold",)),
    ("DoubleKey Required", ("doublekey required", "double key required")),
]

QC_ORDER_FIELD_COLUMNS = [
    "CARE INSTRUCTION",
    "CARE CODE",
    "STYLE NUMBER OPTIONAL",
    "CARE INSTRUCTION1",
    "CARE INSTRUCTION2",
    "CARE INSTRUCTION3",
    "CARE INSTRUCTION4",
    "FACTORY CODE OPTIONAL",
    "SEASON OPTIONAL",
    "COO",
    "CARE SYMBOL",
    "ASTM SYMBOL",
    "ISO SYMBOLS",
    "EOD OPTIONAL",
    "EOT OPTIONAL",
    "RN OPTIONAL",
    "CA OPTIONAL",
    "SA RN OPTIONAL",
    "PAIR SET OPTIONAL",
    "Size Category",
    "JAPAN MARKET",
    "MEN'S UNDERWEAR OPTIONAL",
    "BRAS1 COMPONENT1 OPTIONAL",
    "WOMEN'S PANTIES 1 OPTIONAL",
    "WOMEN'S PANTIES 2 OPTIONAL",
    "SLEEPWEAR/ SWIMWEAR 1 OPTIONAL",
    "FID",
    "PRODUCTION MONTH/YEAR",
    "GARMENT TYPE OPTIONAL (For Ref. Only)",
    "PRODUCT INFO",
    "SEWING ORDER SEQUENCE",
    "FID NUMBER",
    "US/UTAH LEGAL",
    "SIZE 7 (Down weight chart)",
    "Down weight 1",
    "LEATHER TRIM DISCLOSURE1 OPT",
    "SYNTHETIC LEATHER TRIM1 OPT",
    "DATE STAMP MM/YY",
    "PAGE NUMBER OPTIONAL",
    "SEASON CODE",
    "SEASON YEAR",
    "SBU",
    "VIN NUMBER OPTIONAL",
    "QUARTER OPTIONAL",
    "RN NO OPTIONAL",
    "CA NO OPTIONAL",
    "VID OPTIONAL",
    "GPU OPTIONAL",
    "NUM OF PIECES OPTIONAL",
    "ELASTIC FABRIC CONTENT1",
    "WL LAYOUT NO FOR TYPESET REF O",
    "CONTENT OF STATEMENT OPTIONAL",
    "PERCENTAGE OF STATEMENT OPT",
    "SIZE CHART",
    "SUPPLIER NUMBER",
    "RN NO",
    "PROGRAM",
    "SS_CODE_OPTIONAL",
    "FACTORY CODE",
    "NFHS/NCAA OR MAGNETIC SYMBOL",
    "LEFT_OR_RIGHT_OPTIONAL",
    "LEATHER_STATEMENT_OPTIONAL",
    "CARE INSTRUCTION SET1 OPT",
    "CARE SYMBOL SET1 OPTIONAL",
    "CARE INSTRUCTION SET2 OPT",
    "CARE SYMBOL SET2 OPTIONAL",
    "CARE INSTRUCTION SET3 OPT",
    "CARE SYMBOL SET3 OPTIONAL",
    "ORDER TYPE OPTIONAL",
    "RUBBER OPTIONAL",
    "POLYURETHANE (PU) OPTIONAL",
    "COW LEATHER OPTIONAL",
    "GOAT LEATHER OPTIONAL",
    "PIG LEATHER OPTIONAL",
    "SHEEP LEATHER OPTIONAL",
    "KANGAROO LEATHER OPTIONAL",
    "BUFFALO LEATHER OPTIONAL",
    "CE LOGO OPTIONAL",
]

QC_ORDER_FIELD_ALIAS_MAP = {
    "CARE INSTRUCTION": (
        "CARE INSTRUCTION",
        "CARE INSTRUCTIONS",
    ),

    "CARE CODE": ("CARE CODE", "CARE_SET", "CAT CODE"),
    "STYLE NUMBER OPTIONAL": ("STYLE NUMBER OPTIONAL",),
    "COO": ("COO", "COUNTRY OF ORIGIN"),
    "CARE SYMBOL": (
        "CARE SYMBOL",
        "CARE SYMBOLS",
        "Care Symbols",
        "CARE_SYMBOL",          
    ),
    "CARE INSTRUCTION SET1 OPT": (
        "CARE INSTRUCTION SET1 OPT",
        "CARE INSTRUCTION SET1 OPTIONAL",
    ),
    "CARE SYMBOL SET1 OPTIONAL": (
        "CARE SYMBOL SET1 OPTIONAL",
        "CARE SYMBOL SET1 OPT",
    ),
    "CARE INSTRUCTION SET2 OPT": (
        "CARE INSTRUCTION SET2 OPT",
        "CARE INSTRUCTION SET2 OPTIONAL",
    ),
    "CARE SYMBOL SET2 OPTIONAL": (
        "CARE SYMBOL SET2 OPTIONAL",
        "CARE SYMBOL SET2 OPT",
    ),
    "CARE INSTRUCTION SET3 OPT": (
        "CARE INSTRUCTION SET3 OPT",
        "CARE INSTRUCTION SET3 OPTIONAL",
    ),
    "CARE SYMBOL SET3 OPTIONAL": (
        "CARE SYMBOL SET3 OPTIONAL",
        "CARE SYMBOL SET3 OPT",
    ),
    "PRODUCTION MONTH/YEAR": ("PRODUCTION MONTH/YEAR", "PRODUCTION DATE", "DATE STAMP MM/YY"),
    "RN NO OPTIONAL": ("RN NO OPTIONAL", "RN OPTIONAL"),
    "CA NO OPTIONAL": ("CA NO OPTIONAL", "CA OPTIONAL"),
    "FACTORY CODE OPTIONAL": ("FACTORY CODE OPTIONAL", "FACTORY CODE"),
    "NFHS/NCAA OR MAGNETIC SYMBOL": (
        "NFHS/NCAA OR MAGNETIC SYMBOL",
        "NFHS/NCAA OR MAGNETIC SYM",
    ),
    "LEATHER_STATEMENT_OPTIONAL": (
        "LEATHER_STATEMENT_OPTIONAL",
        "LEATHER_STATEMENT_OPTIONA",
    ),
    "POLYURETHANE (PU) OPTIONAL": (
        "POLYURETHANE (PU) OPTIONAL",
        "POLYURETHANE (PU) OPTIONA",
    ),
}

QC_LAYOUT_DETAIL_FIELDS = {
    re.sub(r"[^a-z0-9]+", "", name.lower())
    for name in (
        "LABEL WIDTH",
        "LABEL LENGTH",
        "MATERIAL QUALITY",
        "PRINT COLOUR - FACE 1",
        "PRINT COLOUR - REVERSE 1",
        "PRINT COLOUR \u2212 FACE 1",
        "PRINT COLOUR \u2212 REVERSE 1",
        "FINISHING INSTRUSTIONS 1",
        "FINISHING INSTRUCTIONS 1",
    )
}

QC_ARTIFACT_VALUES = re.compile(
    r"^\s*(opti(?:onal)?|default\s*value|n/a)\s*$",
    re.IGNORECASE,
)


# Structural/garment template field names that must never become order-level columns
QC_BLOCKED_FIELD_NAMES = {
    re.sub(r"[^a-z0-9]+", "", name.lower())
    for name in (
        "garment size",
        "garment style",
        "PALM",
        "OTHERS",
        "OTHER",
        "INSAEM",
        "INSAEM STYLE",
        "SIZE OF HEIGHT OF WEARER",
        "Size of Height of wearer",
        "Process Route",
        "Rewind Ref",
        "NUMBER",
        "Fibre Line 1",
        "Fibre Line 2",
        "Fibre Line 3",
        "Fibre Line 4",
        "Fibre Line 5",
        "Fibre Line 6",
        "Fibre Line 7",
        "Fibre Line 8",
        "Fibre Line 9",
        "Fibre Line 10",
        "COTTON",
        "POLYESTER",
        "NYLON",
        "WOOL",
        "SILK",
        "LINEN",
        "VISCOSE",
        "ACRYLIC",
        "ELASTANE",
        "SPANDEX",
        "RAYON",
    )
}
 
QC_ALLOWED_ORDER_FIELD_KEYS = {
    re.sub(r"[^a-z0-9]+", "", column.lower())
    for column in QC_ORDER_FIELD_COLUMNS
}
for _aliases in QC_ORDER_FIELD_ALIAS_MAP.values():
    QC_ALLOWED_ORDER_FIELD_KEYS.update(re.sub(r"[^a-z0-9]+", "", alias.lower()) for alias in _aliases)

QC_ORDER_SHEET_COLUMNS = [
    "Engineering Number",
    "Order Number",
    "Line Number",
    "Item Number",
    "Ordered Quantity",
    "Customer PO No",
    "Format Number",
    "Ordered Item",
    "Artwork Hold",
    "DoubleKey Required",
]
QC_RECORD_KEY_COLUMNS = [
    "Engineering Number",
    "Order Number",
    "Line Number",
    "Item Number",
]
QC_RECORD_DETAIL_KEY_COLUMNS = [
    "Engineering Number",
    "Order Number",
    "Line Number",
    "Item Number",
    "Ordered Quantity",
    "Customer PO No",
    "Format Number",
    "Ordered Item",
]

QC_LINE_SHEET_COLUMNS = [
    "Engineering Number",
    "Order Number",
    "Line Number",
    "Item Number",
    "Seq",
    "Entered Qty",
    "Ordered Qty (Line)",
    "QTY",
    "SKU CODE",
    "COLOR NAME",
    "COLOR CODE",
    "Size",
    "Size Optional",
    "STYLE",
    "COLOR",
    "UPC",
    "STYLE NUMBER",
    "HEEL DROP TYPE",
    "FACTORY CODE",
    "IS NO",
    "TYPE OPTIONAL",
]

QC_FIBRE_SHEET_COLUMNS = [
    "Engineering Number",
    "Order Number",
    "Line Number",
    "Item Number",
    "Ordered Quantity",
    "Customer PO No",
    "Fibre Seq",
    "Percentage (%)",
    "Fibre Content",
]


def _qc_norm_key(value):
    return re.sub(r"[^a-z0-9]+", "", str(value or "").lower())


def _qc_clean_cell(value):
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value).strip()


def _qc_clean_field_name(value):
    cleaned = _qc_clean_cell(value)
    if not cleaned:
        return ""

    cleaned = cleaned.replace("\ufffd", "").replace("�", "")
    cleaned = re.sub(r"[¿¡]+$", "", cleaned).strip()
    cleaned = re.sub(r"\s+(?:OPT|OPTIONA)\b\s*$", " OPTIONAL", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()

    candidates = list(QC_ORDER_FIELD_COLUMNS)
    for canonical, aliases in QC_ORDER_FIELD_ALIAS_MAP.items():
        candidates.append(canonical)
        candidates.extend(aliases)
    candidates.extend(QC_LINE_SHEET_COLUMNS)

    cleaned_key = _qc_norm_key(cleaned)
    for candidate in sorted(set(candidates), key=len, reverse=True):
        candidate_clean = _qc_clean_cell(candidate)
        candidate_key = _qc_norm_key(candidate_clean)
        if candidate_key and cleaned_key == candidate_key:
            return candidate_clean
        if candidate_key and cleaned_key.startswith(candidate_key):
            suffix = cleaned_key[len(candidate_key):]
            if not suffix or re.fullmatch(r"(?:opt|optional|optiona|defaultvalue|value)+", suffix):
                return candidate_clean

    return cleaned


def _qc_cell_value(value):
    cleaned = _qc_clean_cell(value)
    if cleaned == "":
        return ""
    normalized = cleaned.replace(",", "")
    if re.fullmatch(r"-?\d+", normalized) and not re.match(r"^-?0\d", normalized):
        try:
            return int(normalized)
        except ValueError:
            return cleaned
    if re.fullmatch(r"-?\d+\.\d+", normalized):        # ← ADD THIS LINE
        try:
            return float(normalized)
        except ValueError:
            return cleaned
    return cleaned                                      # ← ADD THIS LINE

def _qc_flat_kv_items(value):
    rows = []
    if isinstance(value, dict):
        for key, item_value in value.items():
            rows.append((key, item_value))
    elif isinstance(value, list):
        for item in value:
            if not isinstance(item, dict):
                continue
            if "key" in item and "value" in item:
                rows.append((item.get("key"), item.get("value")))
            else:
                rows.extend(item.items())
    return rows


def _qc_value_from_sources(sources, aliases):
    wanted = {_qc_norm_key(alias) for alias in aliases}
    for source in sources:
        for key, value in _qc_flat_kv_items(source):
            if _qc_norm_key(key) in wanted:
                cleaned = _qc_clean_cell(value)
                if cleaned:
                    return cleaned
    return ""


def _qc_header_row(data, page_key):
    sources = [(data.get("pdf_kv_pairs") or {}).get(page_key)]
    return [
        _qc_value_from_sources(sources, aliases)
        for _label, aliases in QC_HEADER_COLUMNS
    ]

def _qc_header_map(data, page_key):
    values = _qc_header_row(data, page_key)
    header = {
        label: _qc_cell_value(value) if label == "Ordered Quantity" else _qc_clean_cell(value)
        for (label, _aliases), value in zip(QC_HEADER_COLUMNS, values)
    }
    if not header.get("Engineering Number") and header.get("Format Number"):
        match = re.search(r"\d+", str(header["Format Number"]))
        if match:
            header["Engineering Number"] = match.group(0)

    if not header.get("Ordered Quantity") or header["Ordered Quantity"] == 0:
        for table in _qc_iter_tables(data, page_key):
            if not table or not isinstance(table[0], dict):
                continue
            for row in table:
                fn_raw = _qc_clean_cell(
                    row.get("Field Name") or row.get("field name") or
                    row.get("Description") or row.get("description") or ""
                )
                level_raw = _qc_clean_cell(
                    row.get("Level") or row.get("level") or ""
                ).upper()
                dv_raw = _qc_clean_cell(
                    row.get("Default Value") or row.get("default value") or
                    row.get("Code Value") or row.get("code value") or ""
                )
                fn_norm = re.sub(r"[^a-z0-9]+", "", fn_raw.lower())
                if fn_norm == "size" and level_raw == "LINE" and dv_raw:
                    try:
                        qty = float(dv_raw.replace(",", ""))
                        if qty > 0:
                            header["Ordered Quantity"] = int(qty) if qty == int(qty) else qty
                            break
                    except ValueError:
                        pass
            if header.get("Ordered Quantity") and header["Ordered Quantity"] != 0:
                break

    return header


def _qc_page_number(page_key):
    match = re.search(r"\d+", str(page_key or ""))
    return int(match.group(0)) if match else 0


def _qc_iter_tables(data, page_key):
    seen = set()
    tables = (data.get("pdf_tables") or {}).get(page_key) or []
    if not isinstance(tables, list):
        return
    for table in tables:
        if not isinstance(table, list) or not table:
            continue
        try:
            marker = json.dumps(table, sort_keys=True, ensure_ascii=False)
        except TypeError:
            marker = repr(table)
        if marker in seen:
            continue
        seen.add(marker)
        yield table


def _qc_row_value(row, aliases):
    if not isinstance(row, dict):
        return ""
    wanted = {_qc_norm_key(alias) for alias in aliases}
    for key, value in row.items():
        if _qc_norm_key(key) in wanted:
            return _qc_clean_cell(value)
    return ""


def _qc_row_cell_value(row, aliases):
    return _qc_cell_value(_qc_row_value(row, aliases))


def _qc_row_code(row):
    return _qc_clean_cell(_qc_row_value(row, ("code", "field code"))).strip()


def _qc_set_row_field_name(row, field_name):
    fixed = copy.deepcopy(row)
    for key in list(fixed.keys()):
        if _qc_norm_key(key) == "fieldname":
            fixed[key] = field_name
            return fixed
    fixed["Field Name"] = field_name
    return fixed


def _qc_apply_definition_field_name(row, field_defs):
    code = _qc_row_code(row)
    defined_name = _qc_clean_cell(field_defs.get(code, ""))
    current_name = _qc_order_field_name(row)
    if not code or not defined_name or not current_name:
        return row

    current_key = _qc_norm_key(current_name)
    defined_key = _qc_norm_key(defined_name)
    if current_key == defined_key:
        return row

    if current_key and current_key in defined_key:
        return _qc_set_row_field_name(row, defined_name)

    return row


def _qc_table_kind(table):

    if not isinstance(table, list) or not table or not isinstance(table[0], dict):
        return None
    keys = {_qc_norm_key(key) for key in table[0].keys()}
    if {"seq", "enteredqty", "orderedqty"}.issubset(keys):
        return "line"
    if "seq" in keys and ("percent" in keys or "per" in keys or "percentage" in keys) and (
        "valuedescription" in keys or "description" in keys or "fibrecontent" in keys or "fibercontent" in keys
    ):
        return "fibre"
    if "fieldname" in keys and "level" in keys:
        return "definition_fields"
    if {"seq", "code", "fieldname"}.issubset(keys) and not {"enteredqty", "orderedqty"} & keys:
        return "order"
    if "fieldname" in keys and "defaultvalue" in keys:
        if (
            "seq" in keys
            and "level" not in keys
            and "code" not in keys
            and "enteredqty" not in keys
        ):
            return "line_detail"
        return "default_fields"
    if {"col0", "col1"}.issubset(keys):
        for row in table:
            field_name = _qc_col_order_field_name(row)
            if field_name and _qc_is_allowed_order_field(field_name):
                return "order_continuation"
    return "generic"


def _qc_order_field_name(row):
    return _qc_clean_field_name(_qc_row_value(row, ("field name", "field", "name"))).strip()


def _qc_col_order_field_name(row):
    if not isinstance(row, dict):
        return ""

    seq = _qc_clean_cell(_qc_row_value(row, ("col_0", "col0")))
    if not re.fullmatch(r"\d+", seq):
        return ""

    raw = _qc_clean_cell(_qc_row_value(row, ("col_1", "col1")))
    if not raw:
        return ""

    parts = [part for part in re.split(r"\s+", raw.replace("\n", " ")) if part]
    while parts and re.fullmatch(r"\d+", parts[0]):
        parts.pop(0)
    return " ".join(parts).strip()


def _qc_order_fields_from_text(text):
    fields = []
    for line in str(text or "").splitlines():
        if re.search(r"\bLINE\s+LEVEL\s+SUMMARY\b", line, flags=re.IGNORECASE):
            break
        match = re.match(r"^\s*\d+\s+\d+\s+(.+?)\s*$", line)
        if not match:
            continue
        field_name = _qc_clean_field_name(match.group(1))
        if not field_name or not _qc_is_allowed_order_field(field_name):
            continue
        # Block fibre line pattern
        if re.search(r"\bfibre\s+line\s+\d+\b", field_name, re.IGNORECASE):
            continue
        canonical = _qc_canonical_order_field_name(field_name)
        if canonical not in fields:
            fields.append(canonical)
    return fields


def _qc_order_fields_from_pdf(pdf_path):
    if not pdf_path or not os.path.exists(pdf_path):
        return []
    try:
        import pdfplumber
    except Exception:
        return []

    fields = []
    try:
        with pdfplumber.open(pdf_path) as pdf:
            for page in pdf.pages:
                for field_name in _qc_order_fields_from_text(page.extract_text() or ""):
                    _qc_append_unique(fields, field_name)
    except Exception:
        return fields
    return fields

def _qc_style_number_from_text(text):
    """Extract STYLE NUMBER from typesetter text block: 'STYLE NUMBER : N.100.0292.038.A7'"""
    # pdf_full_text values are stored as dicts of lines, not plain strings.
    # Join the values into a proper newline-separated string before searching.
    if isinstance(text, dict):
        s = "\n".join(str(v) for v in text.values())
    else:
        s = str(text or "")
    match = re.search(
        r"STYLE\s+NUMBER\s*:\s*([^\n\r]+)",
        s,
        re.IGNORECASE,
    )
    return match.group(1).strip() if match else ""

def _qc_canonical_order_field_name(field_name):
    field_key = _qc_norm_key(field_name)
    for canonical, aliases in QC_ORDER_FIELD_ALIAS_MAP.items():
        if field_key in {_qc_norm_key(alias) for alias in aliases}:
            return canonical
    return _qc_clean_cell(field_name)


def _qc_split_embedded_order_field(field_name):
    """
    AD Variable Data reports sometimes emit rows like:
        Field Name: "Size Category S126", Code Value: ""
    Treat that as:
        Field Name: "Size Category", Code Value: "S126"
    """
    raw = _qc_clean_cell(field_name)
    if not raw:
        return "", ""
    
    # FIX: if the raw name is itself a known order field or alias, never split it
    _known_keys = {re.sub(r"[^a-z0-9]+", "", col.lower()) for col in QC_ORDER_FIELD_COLUMNS}
    for _aliases in QC_ORDER_FIELD_ALIAS_MAP.values():
        _known_keys.update(re.sub(r"[^a-z0-9]+", "", a.lower()) for a in _aliases)
    if re.sub(r"[^a-z0-9]+", "", raw.lower()) in _known_keys:
        return "", ""

    candidates = []
    for column in QC_ORDER_FIELD_COLUMNS:
        candidates.append((_qc_canonical_order_field_name(column), column))
    for canonical, aliases in QC_ORDER_FIELD_ALIAS_MAP.items():
        for alias in aliases:
            candidates.append((canonical, alias))

    seen = set()
    unique_candidates = []
    for canonical, alias in candidates:
        alias_clean = _qc_clean_cell(alias)
        marker = (_qc_norm_key(canonical), _qc_norm_key(alias_clean))
        if not alias_clean or marker in seen:
            continue
        seen.add(marker)
        unique_candidates.append((canonical, alias_clean))

    for canonical, alias in sorted(unique_candidates, key=lambda item: len(item[1]), reverse=True):
        pattern = r"^\s*" + re.escape(alias) + r"\s+(.+?)\s*$"
        match = re.match(pattern, raw, flags=re.IGNORECASE)
        if match:
            return canonical, _qc_clean_cell(match.group(1))

    return "", ""


def _qc_is_layout_detail_field(field_name):
    return _qc_norm_key(field_name) in QC_LAYOUT_DETAIL_FIELDS


def _qc_is_allowed_order_field(field_name):
    return _qc_norm_key(field_name) in QC_ALLOWED_ORDER_FIELD_KEYS


def _qc_is_definition_row(row):
    if not isinstance(row, dict):
        return False
    return bool(_qc_row_value(row, ("level",)))


def _qc_keep_order_field(row, allow_dynamic=False):
    field_name = _qc_order_field_name(row)
    if not field_name:
        return ""
    if _qc_is_definition_row(row) or _qc_is_layout_detail_field(field_name):
        return ""
    if re.sub(r"[^a-z0-9]+", "", field_name.lower()) in QC_BLOCKED_FIELD_NAMES:
        return ""
    # Block fibre line pattern e.g. "70 Fibre Line 1", "71 Fibre Line 2"
    if re.search(r"\bfibre\s+line\s+\d+\b", field_name, re.IGNORECASE):
        return ""
    if _qc_is_allowed_order_field(field_name) or allow_dynamic:
        return _qc_canonical_order_field_name(field_name)
    return ""


# FIXED
def _qc_order_field_value(row):
    value = _qc_row_value(row, ("code value", "default value", "value", "description", "desc", "code description"))
    cleaned = _qc_clean_cell(value)
    if cleaned and QC_ARTIFACT_VALUES.match(cleaned):
        # CARE_SYMBOL's value IS "call out by Care Set" — it's real, not a placeholder
        field_name = _qc_clean_cell(_qc_row_value(row, ("field name", "field", "name")))
        if re.sub(r"[^a-z0-9]+", "", field_name.lower()) == "caresymbol":
            return cleaned   # keep it
        return ""
    return cleaned


def _qc_default_field_name(row):
    return _qc_clean_cell(_qc_row_value(row, ("field name", "field", "name"))).strip()


# FIXED
def _qc_default_field_value(row):
    value = _qc_clean_cell(_qc_row_value(row, ("default value", "value", "code value", "description", "desc")))
    if value and QC_ARTIFACT_VALUES.match(value):
        field_name = _qc_clean_cell(_qc_row_value(row, ("field name", "field", "name")))
        if re.sub(r"[^a-z0-9]+", "", field_name.lower()) == "caresymbol":
            return value   # keep it
        return ""
    return value
def _qc_line_row(row, dynamic_line_columns=None):
    print(f"[_qc_line_row] Processing row with keys: {list(row.keys())}")
    # Fixed known columns
    result = {
        "Seq": _qc_row_cell_value(row, ("seq",)),
        "Entered Qty": _qc_row_cell_value(row, ("entered qty", "entered quantity")),
        "Ordered Qty (Line)": _qc_row_cell_value(row, ("ordered qty", "ordered quantity", "ordered qty (line)")),
        "QTY": _qc_row_cell_value(row, ("qty", "quantity", "qty pcs", "quantity pcs")),
        "SKU CODE": _qc_row_value(row, ("sku code", "sku", "sku_code")),
        "COLOR NAME": _qc_row_value(row, ("color name", "colour name")),
        "COLOR CODE": _qc_row_value(row, ("color code", "colour code")),
        "Size": _qc_row_value(row, ("size", "size code")),
        "Size Optional": _qc_row_value(row, ("size optional", "size opt")),
        "STYLE": _qc_row_value(row, ("style", "style name")),
        "COLOR": _qc_row_value(row, ("color", "colour")),
        "UPC": _qc_row_value(row, ("upc", "upc code", "upc#")),
        "STYLE NUMBER": _qc_row_value(row, ("style number", "style no", "style#", "style no.")),
        "HEEL DROP TYPE": _qc_row_value(row, ("heel drop type", "heel drop", "heel type")),
        "FACTORY CODE": _qc_row_value(row, ("factory code", "factory")),
        "IS NO": _qc_row_value(row, ("is no", "is number", "is#")),
        "TYPE OPTIONAL": _qc_row_value(row, ("type optional", "type opt", "type")),
        
    }

    print(f"[_qc_line_row] Input row keys: {list(row.keys())}")

    # Dynamic: any column in the row not already captured
    known_keys = {_qc_norm_key(k) for k in result.keys()}
    for key, value in row.items():
        norm = _qc_norm_key(key)
        if norm and norm not in known_keys:
            clean_key = _qc_clean_cell(key)
            result[clean_key] = _qc_clean_cell(value)
            print(f"[_qc_line_row] Dynamic column detected: '{clean_key}' = '{_qc_clean_cell(value)}'")
            if dynamic_line_columns is not None:
                _qc_append_unique(dynamic_line_columns, clean_key)

    print(f"[_qc_line_row] Final result keys: {list(result.keys())}")
    print(f"[_qc_line_row] dynamic_line_columns so far: {dynamic_line_columns}")
    return result
def _qc_fibre_row(row):
    return {
        "Fibre Seq": _qc_row_cell_value(row, ("seq", "fibre seq", "fiber seq")),
        "Percentage (%)": _qc_row_cell_value(row, ("per", "percent", "%", "percentage", "percentage (%)")),
        "Fibre Content": _qc_row_value(
            row,
            ("value description", "material", "value", "description", "desc", "fibre content", "fiber content"),
        ),
    }


def _qc_numeric(value):
    if isinstance(value, (int, float)):
        return value
    cleaned = _qc_clean_cell(value).replace(",", "")
    try:
        return float(cleaned)
    except ValueError:
        return None


def _qc_qty_match(header_qty, line_sum):
    header_num = _qc_numeric(header_qty)
    line_num = _qc_numeric(line_sum)
    if header_num is None or line_num is None:
        return ""
    return "YES" if abs(header_num - line_num) < 0.0001 else "NO"


def _qc_append_unique(target, value):
    cleaned = _qc_clean_cell(value)
    if cleaned and cleaned not in target:
        target.append(cleaned)


def _qc_unique_columns(columns):
    result = []
    seen = set()
    for column in columns:
        cleaned = _qc_clean_cell(column)
        key = _qc_norm_key(cleaned)
        if not cleaned or key in seen:
            continue
        seen.add(key)
        result.append(cleaned)
    return result


def _qc_order_columns_for_records(records, seen_order_columns):
    all_columns = _qc_unique_columns(seen_order_columns)

    def has_value(column):
        for record in records:
            if _qc_clean_cell(record.get("order_fields", {}).get(column, "")):
                return True
        return False

    valued_columns = [column for column in all_columns if has_value(column)]
    empty_columns = [column for column in all_columns if column not in valued_columns]
    return valued_columns + empty_columns


def _qc_record_key(header):
    return tuple(_qc_clean_cell(header.get(column, "")) for column in QC_RECORD_KEY_COLUMNS)


def _qc_record_detail_key(header):
    return tuple(_qc_clean_cell(header.get(column, "")) for column in QC_RECORD_DETAIL_KEY_COLUMNS)


def _qc_merge_records(records):
    merged = []
    by_core_key = {}
    by_detail_key = {}
    for record in records:
        header = record.get("header", {})
        core_key = _qc_record_key(header)
        detail_key = _qc_record_detail_key(header)
        target = None
        if core_key and any(core_key):
            target = by_core_key.get(core_key)
        if target is None and detail_key and any(detail_key):
            target = by_detail_key.get(detail_key)

        if target is not None:
            target["header"].update({
                k: v for k, v in record.get("header", {}).items()
                if _qc_clean_cell(v) and not _qc_clean_cell(target["header"].get(k, ""))
            })
            target["order_fields"].update({
                k: v for k, v in record.get("order_fields", {}).items()
                if _qc_clean_cell(v)
            })
            target["line_rows"].extend(record.get("line_rows", []))
            target["fibre_rows"].extend(record.get("fibre_rows", []))
            for pending_row in record.get("_pending_line_details", []):
                _qc_apply_line_detail(target, pending_row)
            _qc_flush_pending_line_details(target)
            continue

        merged.append(record)
        if core_key and any(core_key):
            by_core_key[core_key] = record
        if detail_key and any(detail_key):
            by_detail_key[detail_key] = record
    return merged


def _qc_apply_line_detail(record, row):
    try:
        seq_num = int(str(row.get("Seq") or row.get("seq") or "0").strip())
    except (ValueError, TypeError):
        seq_num = 0

    field_name = _qc_clean_field_name(row.get("Field Name") or row.get("field name") or "")
    default_val = _qc_clean_cell(row.get("Default Value") or row.get("default value") or "")
    if not field_name or not default_val:
        return False

    fn_norm = re.sub(r"[^a-z0-9]+", "", field_name.lower())
    line_detail_map = {
        "skucode": "SKU CODE",
        "sku": "SKU CODE",
        "colorname": "COLOR NAME",
        "colourname": "COLOR NAME",
        "colorcode": "COLOR CODE",
        "colourcode": "COLOR CODE",
        "sizeoptional": "Size Optional",
        "size": "Size",
        "style": "STYLE",
        "stylenumber": "STYLE NUMBER",
        "stylenumberoptional": "STYLE NUMBER",
        "upc": "UPC",
        "upccode": "UPC",
        "factorycode": "FACTORY CODE",
        "factorycodeoptional": "FACTORY CODE",
        "isno": "IS NO",
        "heeldroptype": "HEEL DROP TYPE",
        "typenoptional": "TYPE OPTIONAL",
        "typeoptional": "TYPE OPTIONAL",
    }
    target_key = line_detail_map.get(fn_norm, field_name)  # ✅ fall back to raw field_name if unknown

    if 1 <= seq_num <= len(record.get("line_rows", [])):
        existing = record["line_rows"][seq_num - 1]
        if not existing.get(target_key):
            existing[target_key] = default_val
            print(f"[_qc_apply_line_detail] Seq={seq_num} '{target_key}' = '{default_val}'")
        return True

    record.setdefault("_pending_line_details", []).append(row)
    return False

def _qc_flush_pending_line_details(record):
    pending = list(record.get("_pending_line_details", []))
    if not pending:
        return
    record["_pending_line_details"] = []
    for row in pending:
        _qc_apply_line_detail(record, row)


def _qc_generic_row_value(row, aliases):
    return _qc_row_value(row, aliases)


def _qc_apply_generic_row(header, fields, row, dynamic_order_columns):
    if not isinstance(row, dict):
        return

    po_no = _qc_generic_row_value(row, ("po no", "po no.", "customer po", "customer po no"))
    qty = _qc_generic_row_value(row, ("quantity pcs", "quantity", "qty", "ordered qty", "order quantity"))
    item = _qc_generic_row_value(row, ("nike item code", "item code", "item number"))
    format_no = _qc_generic_row_value(row, ("gcw# or color code", "gcw", "color code", "format"))
    ordered_item = _qc_generic_row_value(row, ("item code colorway", "item code & colorway", "ordered item"))

    if po_no and not str(po_no).lower().startswith("example"):
        header["Customer PO No"] = _qc_clean_cell(po_no)   # ← was "Customer PO"
    if qty:
        header["Ordered Quantity"] = _qc_cell_value(qty)    # ← was "Ord Qty"
    if item:
        header["Item Number"] = _qc_clean_cell(item)        # ← was "Item#"
    if format_no:
        header["Format Number"] = _qc_clean_cell(format_no) # ← was "Format#"
    if ordered_item:
        header["Ordered Item"] = _qc_clean_cell(ordered_item)

    for key, value in row.items():
        clean_key = _qc_clean_cell(key)
        if not clean_key:
            continue
        if _qc_is_layout_detail_field(clean_key) or not _qc_is_allowed_order_field(clean_key):
            continue
        canonical_key = _qc_canonical_order_field_name(clean_key)
        fields[canonical_key] = _qc_clean_cell(value)
        _qc_append_unique(dynamic_order_columns, canonical_key)


def _qc_create_sheet(workbook, title, headers):
    ws = workbook.create_sheet(title[:31])
    ws.append(headers)
    for cell in ws[1]:
        font = copy.copy(cell.font)
        font.bold = True
        cell.font = font
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    return ws


def _qc_autosize(workbook):
    for ws in workbook.worksheets:
        for column_cells in ws.columns:
            width = max(len(_qc_clean_cell(cell.value)) for cell in column_cells)
            ws.column_dimensions[column_cells[0].column_letter].width = min(max(width + 2, 12), 45)


def _qc_collect_records(data):
    records = []
    current_key = None
    current_record = None
    dynamic_order_columns = []
    dynamic_line_columns = []   # ✅ ADD THIS

    page_keys = sorted(
        set((data.get("pdf_kv_pairs") or {}).keys())
        | set((data.get("pdf_tables") or {}).keys()),
        key=_qc_page_number,
    )

    for page_key in page_keys:
        header = _qc_header_map(data, page_key)
        header_key = _qc_record_detail_key(header)
        has_header_values = any(header_key)

        if current_record is None or (has_header_values and header_key != current_key):
            current_key = header_key
            current_record = {
                "header": header,
                "order_fields": {},
                "line_rows": [],
                "fibre_rows": [],
                "_pending_line_details": [],
            }
            records.append(current_record)
        elif has_header_values:
            current_record["header"].update({k: v for k, v in header.items() if v != ""})

        page_text = (
            (data.get("pdf_full_text") or {}).get(page_key)
            or (data.get("full_text") or {}).get(page_key)
            or ""
        )

        # FIXED — normalise dict to string immediately
        _raw_text = (
            (data.get("pdf_full_text") or {}).get(page_key)
            or (data.get("full_text") or {}).get(page_key)
            or ""
        )
        page_text = "\n".join(str(v) for v in _raw_text.values()) if isinstance(_raw_text, dict) else str(_raw_text)
        for field_name in _qc_order_fields_from_text(page_text):
            _qc_append_unique(dynamic_order_columns, field_name)
            current_record["order_fields"].setdefault(field_name, "")

        page_tables = list(_qc_iter_tables(data, page_key))
        page_field_defs = {}
        for table in page_tables:
            if _qc_table_kind(table) != "definition_fields":
                continue
            for row in table:
                if not isinstance(row, dict):
                    continue
                code = _qc_row_code(row)
                field_name = _qc_order_field_name(row)
                if code and field_name:
                    page_field_defs[code] = field_name

        for table in page_tables:
            kind = _qc_table_kind(table)
            if not kind:
                continue

            for row in table:
                if not isinstance(row, dict):
                    continue
                row = _qc_apply_definition_field_name(row, page_field_defs)
                if kind == "order":
                    raw_field_name = _qc_order_field_name(row)
                    embedded_field_name, embedded_value = _qc_split_embedded_order_field(raw_field_name)
                    field_name = embedded_field_name or _qc_keep_order_field(row, allow_dynamic=True)
                    if not field_name:
                        continue
                    _qc_append_unique(dynamic_order_columns, field_name)
                    if embedded_value and QC_ARTIFACT_VALUES.match(embedded_value):
                        embedded_value = ""
                    current_record["order_fields"][field_name] = embedded_value or _qc_order_field_value(row)
                elif kind == "order_continuation":
                    field_name = _qc_col_order_field_name(row)
                    if not field_name or not _qc_is_allowed_order_field(field_name):
                        continue
                    field_name = _qc_canonical_order_field_name(field_name)
                    _qc_append_unique(dynamic_order_columns, field_name)
                    current_record["order_fields"].setdefault(field_name, "")
                elif kind == "line":
                    line_row = _qc_line_row(row, dynamic_line_columns)
                    # STYLE NUMBER is two words so the KV extractor misses it.
                    # Parse it directly from the typesetter text block on this page.
                    if not line_row.get("STYLE NUMBER"):
                        style_num = _qc_style_number_from_text(page_text)
                        if style_num and style_num.upper() != "STYLE#":
                            current_record["order_fields"].setdefault("STYLE NUMBER", style_num)
                    current_record["line_rows"].append(line_row)
                    _qc_flush_pending_line_details(current_record)
                elif kind == "line_detail":
                    _qc_apply_line_detail(current_record, row)
                elif kind == "fibre":
                    current_record["fibre_rows"].append(_qc_fibre_row(row))
                elif kind == "default_fields":                          # ← THIS BLOCK
                    field_name = _qc_keep_order_field(row, allow_dynamic=False)
                    if not field_name:
                        continue
                    _qc_append_unique(dynamic_order_columns, field_name)
                    value = _qc_default_field_value(row)
                    if value:
                        current_record["order_fields"][field_name] = value
                elif kind == "definition_fields":
                    continue
                elif kind == "generic":
                    _qc_apply_generic_row(current_record["header"], current_record["order_fields"], row, dynamic_order_columns)

    for record in records:
        _qc_flush_pending_line_details(record)

    records = [
        record for record in records
        if any(record["header"].values())
        or record["order_fields"]
        or record["line_rows"]
        or record["fibre_rows"]
    ]
    if any(record["order_fields"] or record["line_rows"] or record["fibre_rows"] for record in records):
        records = [
            record for record in records
            if record["order_fields"] or record["line_rows"] or record["fibre_rows"]
        ]
    records = _qc_merge_records(records)

    if not records:
        records.append({
            "header": {label: "" for label, _aliases in QC_HEADER_COLUMNS},
            "order_fields": {},
            "line_rows": [],
            "fibre_rows": [],
        })

    # ✅ Collect any dynamic keys added by _qc_apply_line_detail
    known_line_keys = {_qc_norm_key(k) for k in QC_LINE_SHEET_COLUMNS}
    for record in records:
        for line_row in record.get("line_rows", []):
            for key in line_row.keys():
                norm = _qc_norm_key(key)
                if norm and norm not in known_line_keys:
                    _qc_append_unique(dynamic_line_columns, key)
                    print(f"[_qc_collect_records] Late dynamic column picked up: '{key}'")

    return records, dynamic_order_columns, dynamic_line_columns

def _qc_header_values(header, columns):
    return [header.get(column, "") for column in columns]


def _qc_line_sum(record):
    total = 0
    found = False
    for row in record["line_rows"]:
        value = _qc_numeric(row.get("Entered Qty"))
        if value is None:
            continue
        total += value
        found = True
    if not found:
        return ""
    return int(total) if float(total).is_integer() else total


def _qc_order_row(record, order_columns):
    header = record["header"]
    fields = record["order_fields"]
    return (
        _qc_header_values(header, QC_ORDER_SHEET_COLUMNS)
        + [fields.get(column, "") for column in order_columns]
    )

def _qc_line_rows(record, extra_line_columns=None):
    extra_line_columns = extra_line_columns or []
    header = record["header"]
    order_fields = record["order_fields"]

    prefix = [
        header.get("Engineering Number", ""),
        header.get("Order Number", ""),
        header.get("Line Number", ""),
        header.get("Item Number", ""),
    ]

    if not record["line_rows"]:
        return []

    rows = []
    for row in record["line_rows"]:
        raw_size = row.get("Size", "")
        if isinstance(raw_size, str) and "heightofwearer" in raw_size.lower():
            raw_size = ""

        size_value = raw_size

        raw_style_number = row.get("STYLE NUMBER") or ""
        if isinstance(raw_style_number, str) and raw_style_number.strip().upper() == "STYLE#":
            raw_style_number = ""

        base = prefix + [
            row.get("Seq", ""),
            row.get("Entered Qty", ""),
            row.get("Ordered Qty (Line)", ""),
            row.get("QTY", ""),
            row.get("SKU CODE", ""),
            row.get("COLOR NAME", ""),
            row.get("COLOR CODE", ""),
            size_value,
            row.get("Size Optional", ""),
            row.get("STYLE", ""),
            row.get("COLOR", ""),
            row.get("UPC", ""),
            raw_style_number,
            row.get("HEEL DROP TYPE", ""),
            row.get("FACTORY CODE", ""),
            row.get("IS NO", ""),
            row.get("TYPE OPTIONAL", ""),
        ]

        # ✅ Append dynamic column values
        for col in extra_line_columns:
            base.append(row.get(col, ""))

        rows.append(base)
    return rows


def _qc_fibre_rows(record):
    header = record["header"]
    prefix = [
        header.get("Engineering Number", ""),
        header.get("Order Number", ""),
        header.get("Line Number", ""),
        header.get("Item Number", ""),
        header.get("Ordered Quantity", ""),
        header.get("Customer PO No", ""),
    ]
    if not record["fibre_rows"]:
        return []

    rows = []
    for row in record["fibre_rows"]:
        pct = row.get("Percentage (%)", "")
        content = _qc_clean_cell(row.get("Fibre Content", ""))
        try:
            pct_num = float(str(pct).replace(",", "")) if pct != "" else None
        except (ValueError, TypeError):
            pct_num = None
        if pct_num == 0 and not content:
            continue
        rows.append(prefix + [row.get("Fibre Seq", ""), pct, content])
    return rows


def _qc_combined_rows(record, order_columns, max_fibres):
    header = record["header"]

    # Order sheet values
    order_sheet_values = [header.get(col, "") for col in QC_ORDER_SHEET_COLUMNS]

    # Dynamic order field values
    order_field_values = [record["order_fields"].get(col, "") for col in order_columns]

    # Line only columns
    line_only_columns = [col for col in QC_LINE_SHEET_COLUMNS if col not in QC_ORDER_SHEET_COLUMNS]

    # Real fibres (skip empty placeholder rows)
    real_fibres = []
    for row in record["fibre_rows"]:
        pct = row.get("Percentage (%)", "")
        content = _qc_clean_cell(row.get("Fibre Content", ""))
        try:
            pct_num = float(str(pct).replace(",", "")) if pct != "" else None
        except (ValueError, TypeError):
            pct_num = None
        if pct_num == 0 and not content:
            continue
        real_fibres.append(row)

    # Build flat fibre values: [pct1, content1, pct2, content2, ...]
    # padded to max_fibres
    fibre_flat = []
    for idx in range(max_fibres):
        if idx < len(real_fibres):
            fibre_flat.append(real_fibres[idx].get("Percentage (%)", ""))
            fibre_flat.append(_qc_clean_cell(real_fibres[idx].get("Fibre Content", "")))
        else:
            fibre_flat.append("")
            fibre_flat.append("")

    line_rows = record["line_rows"] or [{}]

    rows = []
    for line in line_rows:
        # Line values
        line_values = []
        for col in line_only_columns:
            if col == "Size":
                raw_size = line.get("Size", "")
                if isinstance(raw_size, str) and "heightofwearer" in raw_size.lower():
                    raw_size = ""
                line_values.append(raw_size)
            elif col == "STYLE NUMBER":
                raw_style = (
                    line.get("STYLE NUMBER")
                    or record["order_fields"].get("STYLE NUMBER", "")
                    or record["order_fields"].get("STYLE NUMBER OPTIONAL", "")
                    or header.get("Style Number", "")
                )
                if isinstance(raw_style, str) and raw_style.strip().upper() == "STYLE#":
                    raw_style = ""
                line_values.append(raw_style)
            else:
                line_values.append(line.get(col, ""))

        rows.append(
            order_sheet_values
            + order_field_values
            + line_values
            + fibre_flat  # same fibre values repeated for every line row
        )

    return rows

def _build_qc_workbook(data, pdf_path=None):
    from openpyxl import Workbook

    records, dynamic_order_columns, dynamic_line_columns = _qc_collect_records(data)

    for field_name in _qc_order_fields_from_pdf(pdf_path):
        _qc_append_unique(dynamic_order_columns, field_name)
    order_columns = _qc_order_columns_for_records(records, dynamic_order_columns)

    # Calculate max fibres across all records for horizontal spread
    max_fibres = 0
    for record in records:
        real_fibres = [
            row for row in record["fibre_rows"]
            if not (
                _qc_numeric(row.get("Percentage (%)", "")) == 0
                and not _qc_clean_cell(row.get("Fibre Content", ""))
            )
        ]
        max_fibres = max(max_fibres, len(real_fibres))
    max_fibres = max(max_fibres, 1)

    workbook = Workbook()
    workbook.remove(workbook.active)

    # AFTER
    order_sheet = _qc_create_sheet(
        workbook,
        "Order Level Summary",
        QC_ORDER_SHEET_COLUMNS + order_columns,
    )

    # Build dynamic line columns
    known_line_keys = {_qc_norm_key(c) for c in QC_LINE_SHEET_COLUMNS}
    extra_line_columns = [
        col for col in dynamic_line_columns
        if _qc_norm_key(col) not in known_line_keys
    ]
    final_line_columns = QC_LINE_SHEET_COLUMNS + extra_line_columns
    print(f"[_build_qc_workbook] extra_line_columns: {extra_line_columns}")
    print(f"[_build_qc_workbook] final_line_columns: {final_line_columns}")

    line_sheet = _qc_create_sheet(workbook, "Line Level Summary", final_line_columns)
    fibre_sheet = _qc_create_sheet(workbook, "Fibre Summary", QC_FIBRE_SHEET_COLUMNS)

    line_only_columns = [col for col in QC_LINE_SHEET_COLUMNS if col not in QC_ORDER_SHEET_COLUMNS]

    # Horizontal fibre columns: Fibre_1_Pct, Fibre_1_Content, Fibre_2_Pct, Fibre_2_Content...
    fibre_columns = []
    for idx in range(1, max_fibres + 1):
        fibre_columns.append(f"Fibre_{idx}_Pct")
        fibre_columns.append(f"Fibre_{idx}_Content")

    combined_columns = (
        QC_ORDER_SHEET_COLUMNS
        + order_columns
        + line_only_columns
        + fibre_columns
    )
    combined_sheet = _qc_create_sheet(workbook, "Combined View", combined_columns)

    # AFTER
    for record in records:
        order_sheet.append(_qc_order_row(record, order_columns))
        for row in _qc_line_rows(record, extra_line_columns):
            line_sheet.append(row)
        for row in _qc_fibre_rows(record):
            fibre_sheet.append(row)
        for row in _qc_combined_rows(record, order_columns, max_fibres):
            combined_sheet.append(row)

    _qc_autosize(workbook)
    return workbook

@login_required
def qc_job_file_extraction_download(request, job_id: int, file_id: int):
    job_filter = {"id": job_id}
    if not request.user.is_superuser:
        job_filter["user"] = request.user
    job = get_object_or_404(UploadJob, **job_filter)

    file_obj = get_object_or_404(
        UploadedFile.objects.select_related("derived_from", "job"),
        id=file_id,
        job=job,
    )

    if file_obj.file_type == "excel" and file_obj.derived_files.exists():
        return JsonResponse({"error": "This Excel file is represented by a derived PDF."}, status=404)

    data = _build_payload_from_pages(file_obj)
    data = _normalize_pdf_kv_payload(data, getattr(file_obj, "file_path", None))
    workbook = _build_qc_workbook(data, getattr(file_obj, "file_path", None))

    output = BytesIO()
    workbook.save(output)
    output.seek(0)

    source_name = file_obj.original_name
    if file_obj.file_type == "pdf" and file_obj.derived_from and file_obj.derived_from.file_type == "excel":
        source_name = file_obj.derived_from.original_name
    base_name = os.path.splitext(source_name or f"file_{file_obj.id}")[0]
    filename = re.sub(r'[^A-Za-z0-9._ -]+', "_", f"{base_name}_qc.xlsx").strip() or "qc_download.xlsx"

    response = HttpResponse(
        output.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


# ----------------------------
# AUTH
# ----------------------------
def signup(request):
    if request.method == "POST":
        form = SignUpForm(request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, "Signup successful!")
            return redirect("dashboard")
    else:
        form = SignUpForm()

    return render(request, "signup.html", {"form": form})


def login(request):
    if request.method == "POST":
        username = request.POST.get("username")
        password = request.POST.get("password")

        user = authenticate(request, username=username, password=password)
        if user is not None:
            profile = UserProfile.objects.filter(user=user).first()
            if profile and not profile.is_active:
                messages.error(request, "Your account has been deactivated. Please contact the administrator.")
                return redirect("login")
            auth_login(request, user)
            return redirect("dashboard")

        messages.error(request, "Invalid username or password.")
        return redirect("login")

    return render(request, "login.html")


from extraction_model.tasks import send_reset_email_task
from django.db.models import Count, F, Q as DQ

def forgot_password(request):

    if request.method == "POST":

        email = (request.POST.get("email") or "").strip()

        # Check if email exists
        user = (
            User.objects
            .filter(
                email__iexact=email,
                is_active=True
            )
            .filter(
                Q(profile__is_active=True) |
                Q(profile__isnull=True)
            )
            .first()
        )

        # ❌ Email not found
        if not user:

            messages.error(
                request,
                "Email does not exist."
            )

            return render(
                request,
                "forgot_password.html",
                {"email": email}
            )

        # ✅ Generate reset link
        uid = urlsafe_base64_encode(
            force_bytes(user.pk)
        )

        token = default_token_generator.make_token(user)

        reset_link = request.build_absolute_uri(
            f"/reset-password/{uid}/{token}/"
        )

        html_message = render_to_string(
            "reset_password_mail.html",
            {
                "reset_link": reset_link,
                "user": user,
            },
        )

        try:

            # Queue email via Celery
            send_reset_email_task.delay(
                subject="Reset your Extraction Agent password",

                body=(
                    "We received a request to reset your "
                    "Extraction Agent password. "
                    f"Use this link to continue: {reset_link}"
                ),

                html_message=html_message,

                from_email=settings.DEFAULT_FROM_EMAIL,

                to_email=email,
            )

        except Exception as e:

            print(
                "Failed to queue reset email:",
                str(e)
            )

            messages.error(
                request,
                "We could not send the reset email. "
                "Please try again later."
            )

            return render(
                request,
                "forgot_password.html",
                {"email": email}
            )

        # ✅ Success
        messages.success(
            request,
            "Password reset link has been sent to your email."
        )

        return redirect("forgot_password")

    return render(
        request,
        "forgot_password.html"
    )

def reset_password(request, uidb64, token):
    print("reset_password view called")
    print("UIDB64:", uidb64)
    print("Token:", token)

    try:
        uid = force_str(urlsafe_base64_decode(uidb64))
        print("Decoded UID:", uid)

        user = (
            User.objects
            .filter(pk=uid, is_active=True)
            .filter(Q(profile__is_active=True) | Q(profile__isnull=True))
            .first()
        )

        print("Fetched user:", user)

    except (User.DoesNotExist, ValueError, TypeError, OverflowError) as e:
        print("Error decoding UID or fetching user:", str(e))
        user = None

    valid_link = user is not None and default_token_generator.check_token(user, token)

    print("Valid link:", valid_link)

    if not valid_link:
        print("Invalid or expired reset link")

        messages.error(request, "Invalid or expired password reset link.")
        return redirect("forgot_password")

    if request.method == "POST":
        print("POST request received for password reset")

        new_password = request.POST.get("password") or ""
        confirm_password = request.POST.get("confirm_password") or ""

        print("New password length:", len(new_password))
        print("Confirm password length:", len(confirm_password))

        if new_password != confirm_password:
            print("Passwords do not match")

            messages.error(request, "Passwords do not match.")
            return render(request, "reset_password.html")

        try:
            print("Validating password")

            validate_password(new_password, user)

            print("Password validation successful")

        except ValidationError as exc:
            print("Password validation failed:", exc.messages)

            for error in exc.messages:
                messages.error(request, error)

            return render(request, "reset_password.html")

        try:
            print("Updating password")

            user.set_password(new_password)
            user.save(update_fields=["password"])

            print("Password updated successfully")

            messages.success(request, "Password reset successful. Please log in.")

            print("Redirecting to login")

            return redirect("login")

        except Exception as e:
            print("Error saving password:", str(e))

            messages.error(
                request,
                "Something went wrong while resetting the password."
            )

            return render(request, "reset_password.html")

    print("Rendering reset_password.html")

    return render(request, "reset_password.html")

def logout(request):
    auth_logout(request)
    return redirect("login")


# ----------------------------
# ADMIN — USER MANAGEMENT
# ----------------------------
def _require_superuser(request):
    if not request.user.is_authenticated or not request.user.is_superuser:
        return JsonResponse({"error": "Forbidden"}, status=403)
    return None


CUSTOMER_PO_KEY_ALIASES = {
    "customer po no",
    "customer po#",
    "customer po",
    "po no",
    "po#",
    "po number",
    "purchase order",
    "purchase order no",
    "purchase order #",
    "purchase order number",
    "vendor purchase order #",
    "vendor po#",
    "your order number",
    "p.o. #",
    "p.o.#",
    "p.o",
}


def _normalize_po_key(value):
    return " ".join(
        re.sub(r"[^a-z0-9#]+", " ", str(value).lower()).split()
    )


NORMALIZED_CUSTOMER_PO_KEY_ALIASES = {
    _normalize_po_key(alias) for alias in CUSTOMER_PO_KEY_ALIASES
}


def _normalize_po_value(value):
    return re.sub(r"\s+", "", str(value).strip()).upper()


def _iter_po_values_from_kv(kv_pairs):
    if isinstance(kv_pairs, dict):
        iterator = kv_pairs.items()
    elif isinstance(kv_pairs, list):
        iterator = []
        for item in kv_pairs:
            if isinstance(item, dict):
                if "key" in item and "value" in item:
                    iterator.append((item.get("key"), item.get("value")))
                else:
                    iterator.extend(item.items())
    else:
        return

    for key, raw_value in iterator:
        if _normalize_po_key(key) not in NORMALIZED_CUSTOMER_PO_KEY_ALIASES:
            continue
        if raw_value is None:
            continue
        for part in re.split(r"[\n\r]+", str(raw_value)):
            po_value = part.strip()
            if po_value:
                yield po_value


def _collect_po_runs(*, user_ids=None, search=""):
    pages = (
        ExtractionPage.objects
        .select_related("file", "file__job", "file__job__user")
        .order_by("-file__job__created_at", "file_id", "page_number")
    )
    if user_ids:
        pages = pages.filter(file__job__user_id__in=user_ids)

    grouped = {}
    for page in pages:
        job = page.file.job
        user = job.user
        for po_value in _iter_po_values_from_kv(page.kv_pairs):
            po_norm = _normalize_po_value(po_value)
            if not po_norm:
                continue
            key = (user.id, page.file_id, po_norm)
            row = grouped.setdefault(key, {
                "user_id": user.id,
                "username": user.username,
                "po_number": po_value,
                "po_norm": po_norm,
                "job_id": job.id,
                "job_title": job.title or "Unnamed Record",
                "created_at": job.created_at,
                "created_at_display": job.created_at.strftime("%b %d, %Y %I:%M %p"),
                "file_id": page.file_id,
                "file_name": page.file.original_name,
                "file_type": page.file.file_type,
                "page_numbers": [],
                "occurrence_count": 0,
                "job_url": f"/jobs/{job.id}/",
            })
            row["occurrence_count"] += 1
            if page.page_number not in row["page_numbers"]:
                row["page_numbers"].append(page.page_number)

    rows = list(grouped.values())
    q = search.strip().lower()
    if q:
        rows = [
            row for row in rows
            if (
                q in row["username"].lower()
                or q in row["po_number"].lower()
                or q in row["file_name"].lower()
                or q in row["job_title"].lower()
            )
        ]
    return rows


def _po_counts_for_users(user_ids):
    if not user_ids:
        return {}

    unique_po = {user_id: set() for user_id in user_ids}
    file_po = {user_id: set() for user_id in user_ids}

    for row in _collect_po_runs(user_ids=user_ids):
        unique_po.setdefault(row["user_id"], set()).add(row["po_norm"])
        file_po.setdefault(row["user_id"], set()).add((row["file_id"], row["po_norm"]))

    return {
        user_id: {
            "unique_po_count": len(unique_po.get(user_id, set())),
            "file_po_count": len(file_po.get(user_id, set())),
        }
        for user_id in user_ids
    }


@login_required
def admin_dashboard(request):
    if not request.user.is_superuser:
        return redirect("dashboard")
    return render(request, "admin_dashboard.html")


@login_required
def admin_po_review(request):
    if not request.user.is_superuser:
        return redirect("dashboard")
    return render(request, "admin_po_review.html")


@login_required
def api_admin_users(request):
    guard = _require_superuser(request)
    if guard:
        return guard

    page       = int(request.GET.get("page", 1))
    page_size  = int(request.GET.get("page_size", 15))
    q          = request.GET.get("q", "").strip()

    sort_by    = request.GET.get("sort_by", "last_login")
    sort_order = request.GET.get("sort_order", "desc")

    qs = User.objects.all()

    # Search
    if q:
        qs = qs.filter(
            DQ(username__icontains=q) |
            DQ(email__icontains=q)
        )

    # Date range filter
    date_field = request.GET.get("date_field", "").strip()
    date_from  = request.GET.get("date_from",  "").strip()
    date_to    = request.GET.get("date_to",    "").strip()

    if date_field in {"date_joined", "last_login"} and (date_from or date_to):
        from datetime import datetime as _dt
        if date_from:
            try:
                qs = qs.filter(**{f"{date_field}__date__gte": _dt.strptime(date_from, "%Y-%m-%d").date()})
            except ValueError:
                pass
        if date_to:
            try:
                qs = qs.filter(**{f"{date_field}__date__lte": _dt.strptime(date_to, "%Y-%m-%d").date()})
            except ValueError:
                pass

    # Annotate job count
    qs = qs.annotate(
        job_count=Count("upload_jobs")
    )

    # Stats (computed before any PO-sort re-ordering)
    all_users = User.objects.all()
    total_users = all_users.count()
    admin_deactivated_ids = set(
        UserProfile.objects.filter(is_active=False).values_list("user_id", flat=True)
    )
    inactive_users = len(admin_deactivated_ids)
    active_users   = total_users - inactive_users
    total_jobs     = UploadJob.objects.count()

    # Allowed DB sorting fields
    allowed_sort_fields = {
        "last_login": "last_login",
        "date_joined": "date_joined",
        "job_count": "job_count",
    }

    # Sort by unique_po_count: fetch all filtered IDs, sort in Python, then paginate
    if sort_by == "unique_po_count":
        all_ids = list(qs.values_list("id", flat=True))
        all_po  = _po_counts_for_users(all_ids)
        all_ids.sort(
            key=lambda uid: all_po.get(uid, {}).get("unique_po_count", 0),
            reverse=(sort_order == "desc")
        )
        total       = len(all_ids)
        import math
        total_pages = max(1, math.ceil(total / page_size))
        page        = min(page, total_pages)
        page_user_ids = all_ids[(page - 1) * page_size : page * page_size]
        page_obj_list = list(
            qs.filter(id__in=page_user_ids)
              .annotate(job_count=Count("upload_jobs"))
        )
        # preserve order
        id_order = {uid: i for i, uid in enumerate(page_user_ids)}
        page_obj_list.sort(key=lambda u: id_order.get(u.id, 9999))
        job_counts = {
            row["user_id"]: row["cnt"]
            for row in UploadJob.objects.values("user_id").annotate(cnt=Count("id"))
        }
        profile_map = {
            p.user_id: p.is_active
            for p in UserProfile.objects.filter(user_id__in=page_user_ids)
        }
        po_counts = _po_counts_for_users(page_user_ids)
        paginator_info = {"page": page, "total_pages": total_pages, "total": total}
    else:
        sort_field = allowed_sort_fields.get(sort_by, "last_login")
        if sort_order == "desc":
            sort_field = f"-{sort_field}"

        if sort_by == "last_login":
            if sort_order == "desc":
                qs = qs.order_by(F("last_login").desc(nulls_last=True))
            else:
                qs = qs.order_by(F("last_login").asc(nulls_last=True))
        else:
            qs = qs.order_by(sort_field)

        paginator     = Paginator(qs, page_size)
        page_obj      = paginator.get_page(page)
        total         = paginator.count
        page_obj_list = list(page_obj)
        page_user_ids = [u.id for u in page_obj_list]
        job_counts = {
            row["user_id"]: row["cnt"]
            for row in UploadJob.objects.values("user_id").annotate(cnt=Count("id"))
        }
        profile_map = {
            p.user_id: p.is_active
            for p in UserProfile.objects.filter(user_id__in=page_user_ids)
        }
        po_counts       = _po_counts_for_users(page_user_ids)
        paginator_info  = {"page": page_obj.number, "total_pages": paginator.num_pages, "total": total}

    users_data = []

    for idx, u in enumerate(page_obj_list):

        user_po_counts = po_counts.get(u.id, {})

        users_data.append({
            "display_id": (paginator_info["page"] - 1) * page_size + idx + 1,

            "id": u.id,
            "username": u.username,
            "email": u.email,

            "is_active": profile_map.get(u.id, True),

            "is_staff": u.is_staff,
            "is_superuser": u.is_superuser,

            "job_count": job_counts.get(u.id, 0),

            "unique_po_count": user_po_counts.get("unique_po_count", 0),

            "file_po_count": user_po_counts.get("file_po_count", 0),

            "po_review_url": f"/admin-po-review/?user_id={u.id}",

            "date_joined": (
                u.date_joined.strftime("%b %d, %Y")
                if u.date_joined else None
            ),

            "last_login": (
                u.last_login.strftime("%b %d, %Y %I:%M %p")
                if u.last_login else None
            ),
        })

    return JsonResponse({
        "page": paginator_info["page"],
        "page_size": page_size,

        "total_users": paginator_info["total"],
        "total_pages": paginator_info["total_pages"],

        "stats": {
            "total_users": total_users,
            "active_users": active_users,
            "inactive_users": inactive_users,
            "total_jobs": total_jobs,
        },

        "users": users_data,
    })

@login_required
def api_admin_po_runs(request):
    guard = _require_superuser(request)
    if guard:
        return guard

    page = int(request.GET.get("page", 1))
    page_size = int(request.GET.get("page_size", 15))

    q = request.GET.get("q", "").strip()
    user_id = request.GET.get("user_id", "").strip()

    sort_by = request.GET.get("sort_by", "created_at")
    sort_order = request.GET.get("sort_order", "desc")

    user_ids = [int(user_id)] if user_id.isdigit() else None

    rows = _collect_po_runs(
        user_ids=user_ids,
        search=q
    )

    # Date range filter on created_at
    date_from = request.GET.get("date_from", "").strip()
    date_to   = request.GET.get("date_to",   "").strip()

    if date_from or date_to:
        from datetime import datetime as _dt
        if date_from:
            try:
                df = _dt.strptime(date_from, "%Y-%m-%d").date()
                rows = [r for r in rows if r.get("created_at") and r["created_at"].date() >= df]
            except ValueError:
                pass
        if date_to:
            try:
                dt = _dt.strptime(date_to, "%Y-%m-%d").date()
                rows = [r for r in rows if r.get("created_at") and r["created_at"].date() <= dt]
            except ValueError:
                pass

    # =========================
    # SORTING
    # =========================

    def get_page_count(row):
        pages = row.get("page_numbers")

        if not pages:
            return 0

        # If already list
        if isinstance(pages, list):
            return len(pages)

        # If string like "1,2,3"
        if isinstance(pages, str):
            return len([
                p for p in pages.split(",")
                if p.strip()
            ])

        return 0

    sort_key_map = {

        # Created Date
        "created_at": lambda row: (
            row.get("created_at")
            or ""
        ),

        # Page Count
        "page_count": lambda row: get_page_count(row),

        # File Count
        "occurrence_count": lambda row: (
            row.get("occurrence_count", 0)
        ),
    }

    sort_func = sort_key_map.get(
        sort_by,
        sort_key_map["created_at"]
    )

    rows.sort(
        key=sort_func,
        reverse=(sort_order == "desc")
    )

    # =========================
    # PAGINATION
    # =========================

    paginator = Paginator(rows, page_size)

    page_obj = paginator.get_page(page)

    start_index = (
        (page_obj.number - 1) * page_size
    )

    # =========================
    # RESPONSE
    # =========================

    return JsonResponse({
        "page": page_obj.number,

        "page_size": page_size,

        "total_runs": paginator.count,

        "total_pages": paginator.num_pages,

        "rows": [
            {
                "display_id": start_index + idx + 1,

                "user_id": row["user_id"],

                "username": row["username"],

                "po_number": row["po_number"],

                "job_id": row["job_id"],

                "job_title": row["job_title"],

                "created_at": row["created_at_display"],

                "file_id": row["file_id"],

                "file_name": row["file_name"],

                "file_type": row["file_type"],

                "page_numbers": row["page_numbers"],

                "occurrence_count": row["occurrence_count"],

                "job_url": row["job_url"],
            }
            for idx, row in enumerate(page_obj)
        ],
    })

@login_required
def api_admin_po_runs(request):
    guard = _require_superuser(request)
    if guard:
        return guard

    page = int(request.GET.get("page", 1))
    page_size = int(request.GET.get("page_size", 15))

    q = request.GET.get("q", "").strip()
    user_id = request.GET.get("user_id", "").strip()

    sort_by = request.GET.get("sort_by", "created_at")
    sort_order = request.GET.get("sort_order", "desc")

    user_ids = [int(user_id)] if user_id.isdigit() else None

    rows = _collect_po_runs(
        user_ids=user_ids,
        search=q
    )

    # Date range filter on created_at
    date_from = request.GET.get("date_from", "").strip()
    date_to   = request.GET.get("date_to",   "").strip()

    if date_from or date_to:
        from datetime import datetime as _dt
        if date_from:
            try:
                df = _dt.strptime(date_from, "%Y-%m-%d").date()
                rows = [r for r in rows if r.get("created_at") and r["created_at"].date() >= df]
            except ValueError:
                pass
        if date_to:
            try:
                dt = _dt.strptime(date_to, "%Y-%m-%d").date()
                rows = [r for r in rows if r.get("created_at") and r["created_at"].date() <= dt]
            except ValueError:
                pass

    # =========================
    # SORTING
    # =========================

    def get_page_count(row):
        pages = row.get("page_numbers")

        if not pages:
            return 0

        # If already list
        if isinstance(pages, list):
            return len(pages)

        # If string like "1,2,3"
        if isinstance(pages, str):
            return len([
                p for p in pages.split(",")
                if p.strip()
            ])

        return 0

    sort_key_map = {

        # Created Date
        "created_at": lambda row: (
            row.get("created_at")
            or ""
        ),

        # Page Count
        "page_count": lambda row: get_page_count(row),

        # File Count
        "occurrence_count": lambda row: (
            row.get("occurrence_count", 0)
        ),
    }

    sort_func = sort_key_map.get(
        sort_by,
        sort_key_map["created_at"]
    )

    rows.sort(
        key=sort_func,
        reverse=(sort_order == "desc")
    )

    # =========================
    # PAGINATION
    # =========================

    paginator = Paginator(rows, page_size)

    page_obj = paginator.get_page(page)

    start_index = (
        (page_obj.number - 1) * page_size
    )

    # =========================
    # RESPONSE
    # =========================

    return JsonResponse({
        "page": page_obj.number,

        "page_size": page_size,

        "total_runs": paginator.count,

        "total_pages": paginator.num_pages,

        "rows": [
            {
                "display_id": start_index + idx + 1,

                "user_id": row["user_id"],

                "username": row["username"],

                "po_number": row["po_number"],

                "job_id": row["job_id"],

                "job_title": row["job_title"],

                "created_at": row["created_at_display"],

                "file_id": row["file_id"],

                "file_name": row["file_name"],

                "file_type": row["file_type"],

                "page_numbers": row["page_numbers"],

                "occurrence_count": row["occurrence_count"],

                "job_url": row["job_url"],
            }
            for idx, row in enumerate(page_obj)
        ],
    })


@login_required
def api_admin_po_runs(request):
    guard = _require_superuser(request)
    if guard:
        return guard

    page = int(request.GET.get("page", 1))
    page_size = int(request.GET.get("page_size", 15))
    q = request.GET.get("q", "").strip()
    user_id = request.GET.get("user_id", "").strip()

    user_ids = [int(user_id)] if user_id.isdigit() else None
    rows = _collect_po_runs(user_ids=user_ids, search=q)
    rows.sort(key=lambda row: (row["created_at"], row["username"], row["po_norm"]), reverse=True)

    paginator = Paginator(rows, page_size)
    page_obj = paginator.get_page(page)
    start_index = (page_obj.number - 1) * page_size

    return JsonResponse({
        "page": page_obj.number,
        "page_size": page_size,
        "total_runs": paginator.count,
        "total_pages": paginator.num_pages,
        "rows": [
            {
                "display_id": start_index + idx + 1,
                "user_id": row["user_id"],
                "username": row["username"],
                "po_number": row["po_number"],
                "job_id": row["job_id"],
                "job_title": row["job_title"],
                "created_at": row["created_at_display"],
                "file_id": row["file_id"],
                "file_name": row["file_name"],
                "file_type": row["file_type"],
                "page_numbers": row["page_numbers"],
                "occurrence_count": row["occurrence_count"],
                "job_url": row["job_url"],
            }
            for idx, row in enumerate(page_obj)
        ],
    })


@login_required
@require_POST
def api_admin_toggle_user(request, user_id):
    guard = _require_superuser(request)
    if guard:
        return guard

    target = get_object_or_404(User, id=user_id)

    if target.is_superuser:
        return JsonResponse({"error": "Cannot modify a superuser."}, status=400)

    try:
        body   = json.loads(request.body)
        action = body.get("action")
    except (json.JSONDecodeError, AttributeError):
        return JsonResponse({"error": "Invalid request body."}, status=400)

    if action == "deactivate":
        new_status = False
    elif action == "activate":
        new_status = True
    else:
        return JsonResponse({"error": "Unknown action."}, status=400)

    profile, _ = UserProfile.objects.get_or_create(user=target, defaults={"is_active": True})
    profile.is_active = new_status
    profile.save(update_fields=["is_active"])
    return JsonResponse({"success": True, "is_active": profile.is_active})


# ----------------------------
# COMPARE — HELPERS
# ----------------------------

def _resolve_source_files_for_compare(job, process_result):
    source_ids = []
    for item in process_result.get("files", []):
        file_id = item.get("id")
        if file_id is None:
            continue
        source_ids.append(file_id)
        if len(source_ids) == 2:
            break

    if len(source_ids) != 2:
        raise ValueError("Unable to identify the two uploaded source files.")

    source_files_qs = UploadedFile.objects.filter(job=job, id__in=source_ids)
    source_map = {f.id: f for f in source_files_qs}
    if len(source_map) != 2:
        raise ValueError("Source files were not saved correctly.")
    return [source_map[source_ids[0]], source_map[source_ids[1]]]


def _resolve_extraction_payload_for_file(source_file, process_result):
    """
    Returns {data: <extracted json>, extracted_file: <UploadedFile>}
    """
    if source_file.file_type == "excel":
        for item in process_result.get("excel_results", []):
            if item.get("excel_file_id") == source_file.id:
                extracted_id = item.get("pdf_file_id")
                extracted_obj = (
                    UploadedFile.objects.filter(id=extracted_id).first()
                    if extracted_id
                    else source_file
                )
                normalized_data = _normalize_pdf_kv_payload(
                    item.get("data") or {},
                    getattr(extracted_obj, "file_path", None),
                )
                return {"data": normalized_data, "extracted_file": extracted_obj}

        derived = (
            UploadedFile.objects.filter(derived_from=source_file)
            .order_by("-uploaded_at")
            .first()
        )
        if derived:
            data = _build_payload_from_pages(derived)
            if data:
                normalized_data = _normalize_pdf_kv_payload(data, getattr(derived, "file_path", None))
                return {"data": normalized_data, "extracted_file": derived}
        raise ValueError(f"Excel extraction not found for {source_file.original_name}.")

    if source_file.file_type == "pdf":
        for item in process_result.get("pdf_results", []):
            if item.get("pdf_file_id") == source_file.id:
                normalized_data = _normalize_pdf_kv_payload(
                    item.get("data") or {},
                    getattr(source_file, "file_path", None),
                )
                return {"data": normalized_data, "extracted_file": source_file}

        data = _build_payload_from_pages(source_file)
        if data:
            normalized_data = _normalize_pdf_kv_payload(data, getattr(source_file, "file_path", None))
            return {"data": normalized_data, "extracted_file": source_file}
        raise ValueError(f"PDF extraction not found for {source_file.original_name}.")

    if source_file.file_type == "image":
        for item in process_result.get("image_results", []):
            if item.get("file_id") == source_file.id:
                return {"data": item.get("data") or {}, "extracted_file": source_file}

        data = _build_payload_from_pages(source_file)
        if data:
            return {"data": data, "extracted_file": source_file}
        raise ValueError(f"Image extraction not found for {source_file.original_name}.")

    raise ValueError(
        f"Unsupported file type '{source_file.file_type}' for comparison. Use excel, pdf, or image."
    )


def _build_comparison_meta(job, source_a, source_b, payload_a, payload_b):
    return {
        "comparison_data_version": COMPARISON_DATA_VERSION,
        "job_id": job.id,
        "source_file_a_id": source_a.id,
        "source_file_b_id": source_b.id,
        "source_file_a_name": source_a.original_name,
        "source_file_b_name": source_b.original_name,
        "source_file_a_type": source_a.file_type,
        "source_file_b_type": source_b.file_type,
        "extracted_file_a_id": payload_a["extracted_file"].id if payload_a["extracted_file"] else None,
        "extracted_file_b_id": payload_b["extracted_file"].id if payload_b["extracted_file"] else None,
    }


def _attach_compare_log_path(meta, log_path):
    updated = dict(meta or {})
    updated["compare_log_path"] = os.path.abspath(log_path)
    return updated


def _resolve_saved_compare_payload(source_file, extracted_file):
    target = extracted_file or source_file
    data = _build_payload_from_pages(target)
    if data:
        if source_file.file_type != "image":
            data = _normalize_pdf_kv_payload(data, getattr(target, "file_path", None))
        return {"data": data, "extracted_file": target}
    return _resolve_extraction_payload_for_file(source_file, {})


def _patch_size_rows(comparison_data):
    """Fill in size_rows for any table rows that predate that field (backward compat)."""
    for pair in comparison_data.get("page_comparisons", []):
        for row in pair.get("table_rows", []):
            if row.get("size_rows") is not None:
                continue
            size_map_a = row.get("size_map_a", {})
            size_map_b = row.get("size_map_b", {})
            all_sizes = sorted(set(size_map_a.keys()) | set(size_map_b.keys()))
            size_rows = []
            for size in all_sizes:
                a_qty = size_map_a.get(size)
                b_qty = size_map_b.get(size)
                if a_qty is not None and b_qty is not None:
                    status = "matched" if a_qty == b_qty else "different"
                elif a_qty is not None:
                    status = "missing_in_b"
                else:
                    status = "missing_in_a"
                size_rows.append({
                    "size":   size,
                    "a_qty":  a_qty if a_qty is not None else "—",
                    "b_qty":  b_qty if b_qty is not None else "—",
                    "status": status,
                })
            row["size_rows"] = size_rows
    return comparison_data


def _create_page_pairs(run, comparison_data):
    """Bulk-create ComparisonPagePair rows from already-patched comparison_data."""
    ComparisonPagePair.objects.filter(run=run).delete()
    pairs_data = comparison_data.get("page_comparisons", [])
    if not pairs_data:
        return
    ComparisonPagePair.objects.bulk_create([
        ComparisonPagePair(
            run=run,
            pair_index=idx,
            page_a=pair.get("page_a", ""),
            page_b=pair.get("page_b", ""),
            score=pair.get("score", 0),
            confidence=pair.get("confidence", 0),
            prominent_signal=pair.get("prominent_signal", {}),
            matched_anchors=pair.get("matched_anchors", []),
            kv_rows=pair.get("kv_rows", []),
            kv_summary=pair.get("kv_summary", {}),
            table_rows=pair.get("table_rows", []),
            table_summary=pair.get("table_summary", {}),
        )
        for idx, pair in enumerate(pairs_data)
    ])


def _migrate_legacy_run(run):
    """Convert old comparison_data blob → new normalized structure in-place."""
    cd = run.comparison_data
    if not cd:
        return
    cd = _patch_size_rows(cd)

    run.mode = cd.get("mode", "anchor_page_mapping_v2")
    run.summary = cd.get("summary", {})
    run.page_mappings = cd.get("page_mappings", [])
    run.unmapped_pages = cd.get("unmapped_pages", {})
    if not run.meta:
        run.meta = cd.get("meta", {})
    run.comparison_data = None
    run.save(update_fields=[
        "mode", "summary", "page_mappings", "unmapped_pages", "meta", "comparison_data"
    ])
    _create_page_pairs(run, cd)


def _comparison_data_needs_refresh(run):
    """True when the stored comparison is outdated and should be recomputed."""
    if run.comparison_data is not None:
        return False  # will be migrated, not refreshed
    meta = run.meta or {}
    return meta.get("comparison_data_version") != COMPARISON_DATA_VERSION


def _refresh_comparison_data_for_run(run):
    """Recompute comparison from stored files and save to new structure."""
    # comparison_log_path = build_compare_log_path(
    #     name_a=run.source_file_a.original_name,
    #     name_b=run.source_file_b.original_name,
    #     run_id=run.id,
    # )

    # with capture_compare_logs(
    #     label=f"Refresh run {run.id}: {run.source_file_a.original_name} vs {run.source_file_b.original_name}",
    #     log_path=comparison_log_path,
    # ):
    payload_a = _resolve_saved_compare_payload(run.source_file_a, run.extracted_file_a)
    payload_b = _resolve_saved_compare_payload(run.source_file_b, run.extracted_file_b)

    comparison_data = compare_extractions(
        payload_a["data"],
        payload_b["data"],
        source_type_a=run.source_file_a.file_type,
        source_type_b=run.source_file_b.file_type,
    )
    comparison_data = _patch_size_rows(comparison_data)

    run.meta = _build_comparison_meta(
        run.job,
        run.source_file_a,
        run.source_file_b,
        payload_a,
        payload_b,
    )
    # run.meta = _attach_compare_log_path(
    #     _build_comparison_meta(
    #         run.job,
    #         run.source_file_a,
    #         run.source_file_b,
    #         payload_a,
    #         payload_b,
    #     ),
    #     comparison_log_path,
    # )
    run.mode = comparison_data.get("mode", "anchor_page_mapping_v2")
    run.summary = comparison_data.get("summary", {})
    run.page_mappings = comparison_data.get("page_mappings", [])
    run.unmapped_pages = comparison_data.get("unmapped_pages", {})
    run.comparison_data = None
    run.save(update_fields=[
        "meta", "mode", "summary", "page_mappings", "unmapped_pages", "comparison_data"
    ])
    _create_page_pairs(run, comparison_data)


# ----------------------------
# COMPARE — VIEWS
# ----------------------------

@login_required
@never_cache
def compare_dashboard(request):
    page_number = request.GET.get('page', 1)
    per_page = int(request.GET.get('per_page', 5))
    if per_page not in (5, 10, 25):
        per_page = 5

    recent_comparisons_qs = (
        ComparisonRun.objects.filter(user=request.user)
        .select_related("source_file_a", "source_file_b")
        .only(
            "id",
            "created_at",
            "source_file_a__id",
            "source_file_a__original_name",
            "source_file_b__id",
            "source_file_b__original_name",
        )
        .order_by("-id")
    )

    recent_count = recent_comparisons_qs.count()
    paginator = Paginator(recent_comparisons_qs, per_page)
    recent_comparisons = paginator.get_page(page_number)

    return render(
        request,
        "compare_dashboard.html",
        {
            "recent_comparisons": recent_comparisons,
            "recent_count": recent_count,
            "per_page": per_page,
        },
    )


@login_required
@require_POST
def process_compare(request):
    uploaded_files = request.FILES.getlist("files")
    if len(uploaded_files) != 2:
        messages.error(request, "Please upload exactly 2 files.")
        return redirect("compare_dashboard")

    zip_files = [f.name for f in uploaded_files if f.name.lower().endswith(".zip")]
    if zip_files:
        messages.error(request, "ZIP files are not allowed in compare mode.")
        return redirect("compare_dashboard")

    # comparison_log_path = build_compare_log_path(
    #     name_a=uploaded_files[0].name,
    #     name_b=uploaded_files[1].name,
    # )

    # with capture_compare_logs(
    #     label=f"Compare upload: {uploaded_files[0].name} vs {uploaded_files[1].name}",
    #     log_path=comparison_log_path,
    # ):
    compare_title = request.POST.get("title", "").strip() or "Comparison Run"
    process_result = process_uploaded_inputs(
        user=request.user,
        uploaded_files=uploaded_files,
        job_title=compare_title,
    )

    if process_result.get("errors"):
        messages.error(
            request,
            "One or more files failed during extraction. Please review file format and try again.",
        )
        return redirect("compare_dashboard")

    job_id = process_result.get("job_id")
    job = get_object_or_404(UploadJob, id=job_id, user=request.user)

    try:
        source_a, source_b = _resolve_source_files_for_compare(job, process_result)

        if source_a.file_type not in {"excel", "pdf", "image"} or source_b.file_type not in {
            "excel",
            "pdf",
            "image",
        }:
            messages.error(request, "Only excel, pdf, and image files are supported in compare mode.")
            return redirect("compare_dashboard")

        payload_a = _resolve_extraction_payload_for_file(source_a, process_result)
        payload_b = _resolve_extraction_payload_for_file(source_b, process_result)
    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect("compare_dashboard")

    comparison_data = compare_extractions(
        payload_a["data"],
        payload_b["data"],
        source_type_a=source_a.file_type,
        source_type_b=source_b.file_type,
    )
    comparison_data = _patch_size_rows(comparison_data)
    meta = _build_comparison_meta(job, source_a, source_b, payload_a, payload_b)
    # meta = _attach_compare_log_path(
    #     _build_comparison_meta(job, source_a, source_b, payload_a, payload_b),
    #     comparison_log_path,
    # )

    comparison_run = ComparisonRun.objects.create(
        user=request.user,
        job=job,
        source_file_a=source_a,
        source_file_b=source_b,
        extracted_file_a=payload_a["extracted_file"],
        extracted_file_b=payload_b["extracted_file"],
        meta=meta,
        mode=comparison_data.get("mode", "anchor_page_mapping_v2"),
        summary=comparison_data.get("summary", {}),
        page_mappings=comparison_data.get("page_mappings", []),
        unmapped_pages=comparison_data.get("unmapped_pages", {}),
    )
    _create_page_pairs(comparison_run, comparison_data)

    return redirect("compare_detail", run_id=comparison_run.id)


@login_required
@never_cache
def compare_detail(request, run_id: int):
    run = get_object_or_404(
        ComparisonRun.objects.select_related(
            "job",
            "source_file_a",
            "source_file_b",
            "extracted_file_a",
            "extracted_file_b",
        ),
        id=run_id,
        user=request.user,
    )

    # Migrate old blob-based records to new structure
    if run.comparison_data is not None:
        try:
            _migrate_legacy_run(run)
        except Exception:
            pass
    elif _comparison_data_needs_refresh(run):
        try:
            _refresh_comparison_data_for_run(run)
        except ValueError:
            pass

    total_pairs = ComparisonPagePair.objects.filter(run=run).count()

    unmapped_raw = run.unmapped_pages or {}
    unmapped_enriched = {
        "file_a": _get_po_for_unmapped_pages(
            unmapped_raw.get("file_a", []),
            run.source_file_a,
            fallback_file=run.source_file_b,
        ),
        "file_b": _get_po_for_unmapped_pages(
            unmapped_raw.get("file_b", []),
            run.source_file_b,
            fallback_file=run.source_file_a,
        ),
    }
    
    # TEMP DEBUG
    print("=== UNMAPPED DEBUG ===")
    print("run.id:", run.id)
    print("unmapped_raw:", unmapped_raw)
    print("unmapped_enriched:", unmapped_enriched)
    print("=== END DEBUG ===")

    return render(request, "compare_detail.html", {
        "run": run,
        "total_pairs": total_pairs,
        "unmapped_enriched": unmapped_enriched,
    })


@login_required
def api_compare_pairs(request, run_id: int):
    """
    Returns a paginated batch of ComparisonPagePair records as JSON.
    Query params: offset (default 0), limit (default 10, max 50)
    """
    run = get_object_or_404(ComparisonRun, id=run_id, user=request.user)

    # Handle any still-unmigrated legacy record
    if run.comparison_data is not None:
        try:
            _migrate_legacy_run(run)
        except Exception:
            pass

    try:
        offset = max(0, int(request.GET.get("offset", 0)))
        limit  = min(50, max(1, int(request.GET.get("limit", 10))))
    except (ValueError, TypeError):
        offset, limit = 0, 10

    total = ComparisonPagePair.objects.filter(run=run).count()
    pairs_qs = (
        ComparisonPagePair.objects
        .filter(run=run)
        .order_by("pair_index")[offset: offset + limit]
    )

    return JsonResponse({
        "total":    total,
        "offset":   offset,
        "limit":    limit,
        "has_more": offset + limit < total,
        "mode":     run.mode,
        "pairs": [
            {
                "id":               pair.id,
                "pair_index":       pair.pair_index,
                "page_a":           pair.page_a,
                "page_b":           pair.page_b,
                "score":            pair.score,
                "confidence":       pair.confidence,
                "prominent_signal": pair.prominent_signal,
                "matched_anchors":  pair.matched_anchors,
                "kv_rows":          pair.kv_rows,
                "kv_summary":       pair.kv_summary,
                "table_rows":       pair.table_rows,
                "table_summary":    pair.table_summary,
            }
            for pair in pairs_qs
        ],
    })

def _get_po_from_kv_fallback(kv_pairs):
    FALLBACK_ALIASES = {
        "texas xref no", "texas xref", "web confirmation no",
        "web confirmation", "goes order", "goes order no", "report",
    }
    def _norm(v):
        return re.sub(r"[^a-z0-9 ]+", "", str(v).lower()).strip()
    wanted = {_norm(alias) for alias in FALLBACK_ALIASES}
    if isinstance(kv_pairs, dict):
        items = list(kv_pairs.items())
    elif isinstance(kv_pairs, list):
        items = []
        for item in kv_pairs:
            if isinstance(item, dict):
                if "key" in item and "value" in item:
                    items.append((item["key"], item["value"]))
                else:
                    items.extend(item.items())
    else:
        return ""
    for key, value in items:
        if _norm(key) in wanted:
            val = str(value or "").strip()
            if val:
                return val
    return ""


def _get_po_for_unmapped_pages(page_names, source_file, fallback_file=None):
    if not page_names:
        return []
    result = []
    for page_name in page_names:
        customer_po = ""
        po_match = re.match(r"page_\d+_po_(\d+)$", str(page_name))
        if po_match:
            po_index = int(po_match.group(1))
            excel_file = None
            if source_file and source_file.file_type == "excel":
                excel_file = source_file
            elif fallback_file and fallback_file.file_type == "excel":
                excel_file = fallback_file
            if excel_file:
                try:
                    ep = ExtractionPage.objects.filter(file=excel_file).first()
                    if ep:
                        tables = ep.cleaned_tables or ep.excel_tables or []
                        if tables:
                            rows = tables[0]
                            seen = []
                            for row in rows:
                                po = str(row.get("PO#", "") or "").strip()
                                if po and po not in seen:
                                    seen.append(po)
                            if 1 <= po_index <= len(seen):
                                customer_po = seen[po_index - 1]
                except Exception:
                    pass
        else:
            def _page_num(name):
                nums = re.findall(r"\d+", str(name))
                return int(nums[-1]) if nums else None
            page_num = _page_num(page_name)
            if page_num and source_file:
                target_file = source_file
                if source_file.file_type == "excel":
                    derived = UploadedFile.objects.filter(derived_from=source_file).order_by("-uploaded_at").first()
                    if derived:
                        target_file = derived
                ep = ExtractionPage.objects.filter(file=target_file, page_number=page_num).first()
                if not ep and fallback_file:
                    ep = ExtractionPage.objects.filter(file=fallback_file, page_number=page_num).first()
                if ep:
                    po_values = list(_iter_po_values_from_kv(ep.kv_pairs))
                    customer_po = po_values[0] if po_values else ""
                    if not customer_po:
                        customer_po = _get_po_from_kv_fallback(ep.kv_pairs)
        result.append({"page": page_name, "customer_po": customer_po})
    return result


# ─────────────────────────────────────────────────────────────────────────────
# CARTER — CONSTANTS
# ─────────────────────────────────────────────────────────────────────────────

CARTER_MACRO_COLUMNS = [
    {"sort": "", "limit": "", "condition": "", "field": "SKU#"},
    {"sort": "", "limit": "", "condition": "", "field": "Customer Job"},
    {"sort": "", "limit": "", "condition": "", "field": "Sample"},
    {"sort": "", "limit": "", "condition": "款類庫存單位", "field": "#Line# Item"},
    {"sort": "", "limit": "", "condition": "", "field": "Avery%"},
    {"sort": "", "limit": "", "condition": "", "field": "Part#"},
    {"sort": "1", "limit": "", "condition": "", "field": "#Line# QTY"},
    {"sort": "", "limit": "", "condition": "", "field": "#Line# PO# 2#"},
    {"sort": "2", "limit": "", "condition": "跟美泰菲客戶名", "field": "#Zoom#SBU"},
    {"sort": "3", "limit": "", "condition": "跟美泰菲客戶名", "field": "#Zoom#PROGRAM"},
    {"sort": "4", "limit": "", "condition": "跟美泰菲客戶名", "field": "#Zoom#SEASON YEAR"},
    {"sort": "5", "limit": "", "condition": "跟美泰菲客戶名", "field": "#Zoom#VIN NUMBER"},
    {"sort": "6", "limit": "", "condition": "跟美泰菲客戶名", "field": "#Zoom#QUARTER"},
    {"sort": "7", "limit": "", "condition": "跟美泰菲客戶名", "field": "#Zoom#QUARTER YEAR"},
    {"sort": "8", "limit": "", "condition": "跟美泰菲客戶名", "field": "#Zoom#COO"},
    {"sort": "9", "limit": "", "condition": "跟美泰菲客戶名", "field": "#Zoom#ELASTIC FABRIC CONTENT1"},
    {"sort": "20", "limit": "", "condition": "跟客戶指定字段", "field": "#Zoom#ELASTIC FABRIC CONTENT2"},
    {"sort": "10", "limit": "", "condition": "跟美泰菲客戶名", "field": "#Zoom#ELASTIC FABRIC CONTENT3"},
    {"sort": "11", "limit": "", "condition": "跟美泰菲客戶名", "field": "#Zoom#ELASTIC FABRIC CONTENT4"},
    {"sort": "12", "limit": "", "condition": "跟美泰菲客戶名", "field": "#Zoom#ELASTIC FABRIC CONTENT5"},
    {"sort": "13", "limit": "", "condition": "跟美泰菲客戶名", "field": "#Zoom#ELASTIC FABRIC CONTENT6"},
    {"sort": "14", "limit": "", "condition": "跟美泰菲客戶名", "field": "#Zoom#ELASTIC FABRIC CONTENT7"},
    {"sort": "15", "limit": "", "condition": "跟美泰菲客戶名", "field": "#Zoom#ELASTIC FABRIC CONTENT8"},
    {"sort": "16", "limit": "", "condition": "跟美泰菲客戶名", "field": "#Zoom#ELASTIC FABRIC CONTENT9"},
    {"sort": "17", "limit": "", "condition": "跟美泰菲客戶名", "field": "#Zoom#ELASTIC FABRIC CONTENT10 (Order level,OPTIONAL)"},
    {"sort": "21", "limit": "", "condition": "跟美泰菲客戶名", "field": "#Zoom#WOV LAYOUT NO FOR TYPESET REF0"},
    {"sort": "22", "limit": "", "condition": "", "field": "#Zoom# QTY"},
    {"sort": "23", "limit": "", "condition": "跟美泰菲客戶名", "field": "SIZE"},
    {"sort": "24", "limit": "", "condition": "跟美泰菲客戶名", "field": "STYLE"},
    {"sort": "25", "limit": "", "condition": "跟美泰菲客戶名", "field": "UPC"},
    {"sort": "26", "limit": "", "condition": "跟美泰菲客戶名", "field": "EAN"},
    {"sort": "27", "limit": "", "condition": "跟美泰菲客戶名", "field": "#Zoom#Fibre Percentage"},
    {"sort": "28", "limit": "", "condition": "跟美泰菲客戶名", "field": "#Zoom#Fibre Value"},
    {"sort": "29", "limit": "", "condition": "跟美泰菲客戶名", "field": "INVOICE LINE INSTRUCTION #1"},
    {"sort": "30", "limit": "", "condition": "", "field": "Description"},
    {"sort": "31", "limit": "", "condition": "跟美泰菲客戶名", "field": "MFG #2"},
    {"sort": "32", "limit": "", "condition": "跟美泰菲客戶名", "field": "SHIPPING ONLY NOTE #3"},
    {"sort": "33", "limit": "", "condition": "", "field": "Description"},
]


# ─────────────────────────────────────────────────────────────────────────────
# CARTER — HELPERS
# ─────────────────────────────────────────────────────────────────────────────

CARTER_EXPORT_HEADER_LABELS = {
    "po_raw": "Purchase Order No",
    "#Line# Item": "Customer item#",
    "Avery%": "Avery%",
    "Part#": "Avery Part#",
    "#Line# QTY": "Total QTY",
    "#Line# PO# 2#": "Order PO#",
    "#Zoom#SBU": "SBU",
    "#Zoom#PROGRAM": "PROGRAM",
    "#Zoom#SEASON YEAR": "SEASON YEAR",
    "#Zoom#VIN NUMBER": "VIN#",
    "#Zoom#QUARTER": "QUARTER",
    "#Zoom#QUARTER YEAR": "QUARTER YEAR",
    "#Zoom#COO": "Country of Origin",
    "#Zoom# QTY": "QTY",
    "SIZE": "SIZE",
    "STYLE": "STYLE",
    "UPC": "UPC",
    "EAN": "EAN",
    "#Zoom#Fibre Percentage": "Fibre Percentage",
    "#Zoom#Fibre Value": "Fibre Value",
    "SHIPPING ONLY NOTE #3": "SHIPPING ONLY NOTE",
    "#Zoom#PO": "PO",
    "#Zoom#COLOR": "COLOR",
}


def _carter_clean_cell(value):
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value).strip()


def _carter_parse_fibre_rows(raw_value):
    text = re.sub(r"\s+", " ", str(raw_value or "")).strip()
    if not text:
        return []

    material_words = {
        "acrylic", "bamboo", "cotton", "elastane", "linen", "lycra",
        "modal", "nylon", "polyamide", "polyester", "rayon", "spandex",
        "viscose", "wool",
    }

    def split_fibre_tail(value):
        words = str(value or "").strip(" -/:").split()
        if not words:
            return "", ""
        material_end = 0
        for index, word in enumerate(words):
            clean_word = re.sub(r"[^A-Za-z]+", "", word).lower()
            if clean_word in material_words:
                material_end = index + 1
        if material_end:
            return " ".join(words[:material_end]).strip(" -/:"), " ".join(words[material_end:]).strip(" -/:")
        return " ".join(words).strip(" -/:"), ""

    rows = []
    colon_match = re.match(r"^[^:]+:\s*(.+)$", text)
    parse_text = colon_match.group(1).strip() if colon_match else text
    percent_matches = list(re.finditer(r"(\d+(?:\.\d+)?)\s*%", parse_text))
    pending_label = ""

    for index, match in enumerate(percent_matches):
        prefix = parse_text[percent_matches[index - 1].end():match.start()] if index else parse_text[:match.start()]
        prefix = prefix.strip(" -/:")
        if prefix:
            if ":" in prefix:
                pending_label = prefix.rsplit(":", 1)[-1].strip(" -/:")
            elif index == 0:
                pending_label = prefix

        next_start = percent_matches[index + 1].start() if index + 1 < len(percent_matches) else len(parse_text)
        tail = parse_text[match.end():next_start].strip()
        fibre_value, next_label = split_fibre_tail(tail)

        if pending_label:
            rows.append({"percentage": "0", "value": pending_label})
        if fibre_value:
            rows.append({"percentage": match.group(1), "value": fibre_value})
        pending_label = next_label

    if rows:
        return rows

    for fibre, pct in re.findall(r"([A-Za-z][A-Za-z /-]*?)\s+(\d+(?:\.\d+)?)\s*%?(?=\s+[A-Za-z]|\s*$)", text):
        value = fibre.strip(" -/")
        if value:
            rows.append({"percentage": pct, "value": value})
    return rows


def _carter_append_kv_rows(sheet, rows, source_label=""):
    for key, value in rows:
        clean_key = _carter_clean_cell(key)
        clean_value = _carter_clean_cell(value)
        if clean_key or clean_value:
            sheet.append([source_label, clean_key, clean_value])


def _carter_iter_payload_kv(payload):
    pdf_kv = payload.get("pdf_kv_pairs") or {}
    if not isinstance(pdf_kv, dict):
        return

    for page_key, items in sorted(pdf_kv.items()):
        if isinstance(items, dict):
            for key, value in items.items():
                yield page_key, key, value
        elif isinstance(items, list):
            for item in items:
                if isinstance(item, dict) and "key" in item and "value" in item:
                    yield page_key, item.get("key"), item.get("value")


def _carter_table_headers(table):
    headers = []
    for row in table:
        if not isinstance(row, dict):
            continue
        for key in row.keys():
            clean_key = _carter_clean_cell(key)
            if clean_key and clean_key not in headers:
                headers.append(clean_key)
    return headers


def _carter_append_table(sheet, title, table):
    if not isinstance(table, list) or not table:
        return

    headers = _carter_table_headers(table)
    if not headers:
        return

    sheet.append([])
    sheet.append([title])
    sheet.append(headers)
    for row in table:
        if isinstance(row, dict):
            sheet.append([_carter_clean_cell(row.get(header, "")) for header in headers])


def _carter_append_payload_tables(sheet, payload, source_label):
    table_sources = (
        ("pdf_tables", payload.get("pdf_tables") or payload.get("tables_json") or {}),
        ("excel_tables", payload.get("excel_tables") or {}),
    )
    for section, tables_by_page in table_sources:
        if not isinstance(tables_by_page, dict):
            continue
        for page_key, tables in sorted(tables_by_page.items()):
            if not isinstance(tables, list):
                continue
            for index, table in enumerate(tables, start=1):
                _carter_append_table(
                    sheet,
                    f"{source_label} / {section} / {page_key} / table_{index}",
                    table,
                )


def _build_carter_simple_workbook(run):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Carter Data"

    export_columns = [
        {"field": "po_raw"},
    ] + CARTER_MACRO_COLUMNS + [
        {"field": "#Zoom#PO"},
        {"field": "#Zoom#COLOR"},
    ]

    summary = run.summary or {}
    po_rows = summary.get("po_rows") or []
    rows = []
    for po in po_rows:
        size_rows = po.get("style_size_rows") or [{}]
        fibre_rows = _carter_parse_fibre_rows(po.get("#Zoom#FIBRE CONTENT", ""))

        row_count = max(len(size_rows), len(fibre_rows), 1)
        for size_index in range(row_count):
            size_row = size_rows[size_index] if size_index < len(size_rows) else {}
            fibre = fibre_rows[size_index] if size_index < len(fibre_rows) else {}
            po_values = {}
            if size_index == 0:
                po_values = {
                    "po_raw": po.get("po_raw"),
                    "#Line# Item": po.get("#Line# Item"),
                    "Avery%": po.get("Avery%"),
                    "Part#": po.get("Part#"),
                    "#Line# QTY": po.get("#Line# QTY"),
                    "#Line# PO# 2#": po.get("#Line# PO# 2#"),
                    "#Zoom#SBU": po.get("#Zoom#SBU"),
                    "#Zoom#PROGRAM": po.get("#Zoom#PROGRAM"),
                    "#Zoom#SEASON YEAR": po.get("#Zoom#SEASON YEAR"),
                    "#Zoom#VIN NUMBER": po.get("#Zoom#VIN NUMBER"),
                    "#Zoom#QUARTER": po.get("#Zoom#QUARTER"),
                    "#Zoom#QUARTER YEAR": po.get("#Zoom#QUARTER YEAR"),
                    "#Zoom#PO": po.get("#Zoom#PO"),
                    "#Zoom#COLOR": po.get("#Zoom#COLOR"),
                    "#Zoom#COO": po.get("#Zoom#COUNTRY OF ORIGIN"),
                    "SHIPPING ONLY NOTE #3": po.get("SHIPPING ONLY NOTE #3"),
                    
                }

            size_values = {
                "#Zoom# QTY": size_row.get("#Zoom# QTY"),
                "SIZE": size_row.get("SIZE"),
                "STYLE": size_row.get("STYLE"),
                "UPC": size_row.get("UPC"),
                "EAN": size_row.get("EAN"),
                "#Zoom#Fibre Percentage": fibre.get("percentage"),
                "#Zoom#Fibre Value": fibre.get("value"),
            }
            rows.append([
                _carter_clean_cell(po_values.get(column["field"], size_values.get(column["field"], "")))
                for column in export_columns
            ])

    keep_indexes = [
        index for index, _column in enumerate(export_columns)
        if _column["field"] == "po_raw" or any(row[index] for row in rows)
    ]
    if not keep_indexes:
        keep_indexes = list(range(len(export_columns)))

    sheet.append([
        CARTER_EXPORT_HEADER_LABELS.get(export_columns[index]["field"], export_columns[index]["field"])
        for index in keep_indexes
    ])
    for row in rows:
        sheet.append([row[index] for index in keep_indexes])

    for cell in sheet[1]:
        cell.font = Font(bold=True)
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    for row in sheet.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    column_widths = {
        "A": 14, "B": 16, "C": 14, "D": 16, "E": 14, "F": 14, "G": 12, "H": 28,
        "I": 14, "J": 26, "K": 18, "L": 18, "M": 15, "N": 18, "O": 18,
        "AA": 12, "AB": 12, "AC": 14, "AD": 18, "AE": 18, "AF": 18, "AG": 18,
        "AH": 28, "AI": 16, "AJ": 16, "AK": 24, "AL": 22,
    }
    for col_idx in range(1, len(keep_indexes) + 1):
        letter = get_column_letter(col_idx)
        sheet.column_dimensions[letter].width = column_widths.get(letter, 17)

    sheet.freeze_panes = "A2"

    return workbook


def _load_carter_payload_from_db(source_file):
    """
    Read extraction result for source_file entirely from ExtractionPage DB rows,
    then apply the same KV normalisation used by the compare pipeline.

    For Excel files the extractor saves pages on the source file itself.
    If that's empty (pipeline created a derived PDF), fall back to the derived child.

    Raises ValueError when no extraction data exists.
    """
    data = _build_payload_from_pages(source_file)

    # Excel fallback — derived PDF child
    if not data and source_file.file_type == "excel":
        derived = (
            UploadedFile.objects
            .filter(derived_from=source_file, file_type="pdf")
            .order_by("-uploaded_at")
            .first()
        )
        if derived:
            data = _build_payload_from_pages(derived)

    if not data:
        raise ValueError(
            f"No extraction data found in DB for '{source_file.original_name}'. "
            "Extraction may have failed — check the errors list."
        )

    data = _normalize_pdf_kv_payload(data, getattr(source_file, "file_path", None))
    return data


def _resolve_pdf_source_files(job, process_result):
    """Return list of all PDF UploadedFile objects from the job."""
    source_ids = [
        item["id"] for item in process_result.get("files", [])
        if item.get("id") is not None
    ]
    qs = UploadedFile.objects.filter(job=job, id__in=source_ids, file_type="pdf")
    files = list(qs)
    if not files:
        raise ValueError("No PDF source files were saved correctly.")
    return files


def _resolve_excel_source_file(job, process_result):
    """Return the single Excel UploadedFile object from the job."""
    source_ids = [
        item["id"] for item in process_result.get("files", [])
        if item.get("id") is not None
    ]
    qs = UploadedFile.objects.filter(job=job, id__in=source_ids, file_type="excel")
    file = qs.first()
    if not file:
        raise ValueError("Excel source file was not saved correctly.")
    return file


def _merge_pdf_payloads(files_a):
    """
    Load and merge extraction payloads from multiple PDF files.
    Later files win on duplicate keys.
    """
    merged = {}
    for f in files_a:
        data = _load_carter_payload_from_db(f)
        # Merge pdf_kv_pairs with offset page keys to avoid collisions
        src_kv = data.get("pdf_kv_pairs") or {}
        dst_kv = merged.get("pdf_kv_pairs") or {}
        offset = len(dst_kv)
        for page_key, kv in src_kv.items():
            dst_kv[f"{page_key}_f{offset}"] = kv
        merged["pdf_kv_pairs"] = dst_kv

        # Merge pdf_tables similarly
        src_tables = data.get("pdf_tables") or {}
        dst_tables = merged.get("pdf_tables") or {}
        for page_key, tables in src_tables.items():
            dst_tables[f"{page_key}_f{offset}"] = tables
        merged["pdf_tables"] = dst_tables

    return merged


def _build_carter_macro_workbook(run):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Carter Macro"

    sheet.append(["Sort_Number"] + [column["sort"] for column in CARTER_MACRO_COLUMNS[1:]])
    sheet.append(["Length_Limit"] + [column["limit"] for column in CARTER_MACRO_COLUMNS[1:]])
    sheet.append([column["condition"] for column in CARTER_MACRO_COLUMNS])
    sheet.append([column["field"] for column in CARTER_MACRO_COLUMNS])

    cyan_fill = PatternFill("solid", fgColor="00D9E6")
    thin_side = Side(style="thin", color="000000")
    border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)
    header_alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    body_alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    for row_idx in range(1, 5):
        sheet.row_dimensions[row_idx].height = 24 if row_idx < 4 else 44
        for col_idx in range(1, len(CARTER_MACRO_COLUMNS) + 1):
            cell = sheet.cell(row=row_idx, column=col_idx)
            cell.fill = cyan_fill
            cell.border = border
            cell.alignment = header_alignment
            cell.font = Font(name="Arial", size=8, bold=(row_idx == 4))

    next_row = 5
    for po in (run.summary or {}).get("po_rows", []) or []:
        size_rows = po.get("style_size_rows") or [{}]
        fibre_rows = _carter_parse_fibre_rows(po.get("#Zoom#FIBRE CONTENT", ""))

        for size_index, size_row in enumerate(size_rows):
            fibre = fibre_rows[size_index] if size_index < len(fibre_rows) else {}
            po_values = {}
            if size_index == 0:
                po_values = {
                    "#Line# Item": po.get("#Line# Item"),
                    "Avery%": po.get("Avery%"),
                    "Part#": po.get("Part#"),
                    "#Line# QTY": po.get("#Line# QTY"),
                    "#Line# PO# 2#": po.get("#Line# PO# 2#"),
                    "#Zoom#SBU": po.get("#Zoom#SBU"),
                    "#Zoom#PROGRAM": po.get("#Zoom#PROGRAM"),
                    "#Zoom#SEASON YEAR": po.get("#Zoom#SEASON YEAR"),
                    "#Zoom#VIN NUMBER": po.get("#Zoom#VIN NUMBER"),
                    "#Zoom#QUARTER": po.get("#Zoom#QUARTER"),
                    "#Zoom#QUARTER YEAR": po.get("#Zoom#QUARTER YEAR"),
                    "#Zoom#COO": po.get("#Zoom#COUNTRY OF ORIGIN"),
                    "SHIPPING ONLY NOTE #3": po.get("SHIPPING ONLY NOTE #3"),
                }

            size_values = {
                "#Zoom# QTY": size_row.get("#Zoom# QTY"),
                "SIZE": size_row.get("SIZE"),
                "STYLE": size_row.get("STYLE"),
                "UPC": size_row.get("UPC"),
                "EAN": size_row.get("EAN"),
                "#Zoom#Fibre Percentage": fibre.get("percentage"),
                "#Zoom#Fibre Value": fibre.get("value"),
            }
            sheet.append([
                _carter_clean_cell(po_values.get(column["field"], size_values.get(column["field"], "")))
                for column in CARTER_MACRO_COLUMNS
            ])
            next_row += 1

    max_row = max(next_row - 1, 5)
    for row in sheet.iter_rows(min_row=5, max_row=max_row, max_col=len(CARTER_MACRO_COLUMNS)):
        for cell in row:
            cell.border = border
            cell.alignment = body_alignment
            cell.font = Font(name="Arial", size=8)

    column_widths = {
        "A": 14, "B": 16, "C": 14, "D": 16, "E": 14, "F": 14, "G": 12, "H": 28,
        "I": 14, "J": 26, "K": 18, "L": 18, "M": 15, "N": 18, "O": 18,
        "AA": 12, "AB": 12, "AC": 14, "AD": 18, "AE": 18, "AF": 18, "AG": 18,
        "AH": 28, "AI": 16, "AJ": 16, "AK": 24, "AL": 22,
    }
    for col_idx in range(1, len(CARTER_MACRO_COLUMNS) + 1):
        letter = get_column_letter(col_idx)
        sheet.column_dimensions[letter].width = column_widths.get(letter, 17)

    sheet.freeze_panes = "A5"
    return workbook


# ─────────────────────────────────────────────────────────────────────────────
# CARTER — VIEWS
# ─────────────────────────────────────────────────────────────────────────────

@login_required
@never_cache
def carter_macro_download(request, run_id):
    run = get_object_or_404(
        CarterRun.objects.select_related("source_file_a", "source_file_b"),
        id=run_id,
        user=request.user,
    )
    workbook = _build_carter_simple_workbook(run)

    output = BytesIO()
    workbook.save(output)
    output.seek(0)

    base_name = os.path.splitext(run.source_file_b.original_name or f"carter_run_{run.id}")[0]
    filename = re.sub(r'[^A-Za-z0-9._ -]+', "_", f"{base_name}_carter_data.xlsx").strip()
    response = HttpResponse(
        output.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = f'attachment; filename="{filename or "carter_data.xlsx"}"'
    return response


@login_required
@never_cache
def carter_dashboard(request):
    """List recent Carter runs + two-file upload form."""
    page_number = request.GET.get("page", 1)
    per_page = int(request.GET.get("per_page", 5))
    if per_page not in (5, 10, 25):
        per_page = 5

    recent_runs_qs = (
        CarterRun.objects
        .filter(user=request.user)
        .select_related("source_file_a", "source_file_b")
        .only(
            "id",
            "title",
            "created_at",
            "source_file_a__id",
            "source_file_a__original_name",
            "source_file_b__id",
            "source_file_b__original_name",
        )
        .order_by("-id")
    )

    recent_count = recent_runs_qs.count()
    paginator    = Paginator(recent_runs_qs, per_page)
    recent_runs  = paginator.get_page(page_number)

    return render(request, "carter_dashboard.html", {
        "recent_runs":  recent_runs,
        "recent_count": recent_count,
        "per_page":     per_page,
    })


@login_required
@require_POST
def carter_process(request):
    uploaded_files = request.FILES.getlist("files")

    # Validate
    if len(uploaded_files) < 2:
        messages.error(request, "Please upload at least one PDF and one Excel file.")
        return redirect("carter_dashboard")

    for uf in uploaded_files:
        if uf.name.lower().endswith(".zip"):
            messages.error(request, "ZIP files are not allowed.")
            return redirect("carter_dashboard")

    # Split: all PDFs go to file_a list, last Excel goes to file_b
    pdf_files   = [f for f in uploaded_files if f.name.lower().endswith(".pdf")]
    excel_files = [f for f in uploaded_files if f.name.lower().endswith((".xls", ".xlsx", ".xlsb"))]
    if not pdf_files:
        messages.error(request, "Please upload at least one PDF file.")
        return redirect("carter_dashboard")

    if len(excel_files) != 1:
        messages.error(request, "Please upload exactly one Excel file.")
        return redirect("carter_dashboard")

    run_title = request.POST.get("title", "").strip() or "Carter Run"

    # Extract all files
    process_result = process_uploaded_inputs(
        user=request.user,
        uploaded_files=uploaded_files,
        job_title=run_title,
    )

    if process_result.get("errors"):
        messages.error(
            request,
            "One or more files failed during extraction. "
            "Please check the file format and try again.",
        )
        return redirect("carter_dashboard")

    job_id = process_result.get("job_id")
    job    = get_object_or_404(UploadJob, id=job_id, user=request.user)

    # Resolve uploaded file objects from DB
    try:
        file_b = _resolve_excel_source_file(job, process_result)
    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect("carter_dashboard")

    try:
        files_a = _resolve_pdf_source_files(job, process_result)
    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect("carter_dashboard")

    # Merge all PDF payloads, load Excel payload
    try:
        merged_payload_a = _merge_pdf_payloads(files_a)
        payload_b        = _load_carter_payload_from_db(file_b)
    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect("carter_dashboard")

    # Run mapping
    mapping_result = run_carter_mapping(merged_payload_a, payload_b)

    # Persist CarterRun (source_file_a = first PDF)
    carter_run = CarterRun.objects.create(
        user           = request.user,
        job            = job,
        source_file_a  = files_a[0],
        source_file_b  = file_b,
        title          = run_title,
        summary        = mapping_result["summary"],
        field_rows     = mapping_result["field_rows"],
        table_rows     = mapping_result["table_rows"],
        unmapped_pdf   = mapping_result["unmapped_pdf"],
        unmapped_excel = mapping_result["unmapped_excel"],
    )

    return redirect("carter_detail", run_id=carter_run.id)


@login_required
@never_cache
def carter_detail(request, run_id):
    """Display mapping results for a Carter run."""
    run = get_object_or_404(
        CarterRun.objects.select_related(
            "job",
            "source_file_a",
            "source_file_b",
        ),
        id=run_id,
        user=request.user,
    )

    raw_po_rows = (run.summary or {}).get("po_rows", [])
    po_rows = []
    for row in raw_po_rows:
        excel_po_full = row.get("excel_po_full", "") or row.get("#Line# PO# 2#", "")
        po_rows.append({
            "pdf_po": row.get("po_number", ""),
            "pdf_po_raw": row.get("po_raw", ""),
            "excel_po_full": excel_po_full,
            "excel_fields": [
                {"label": "PO# (Full)",   "value": row.get("#Line# PO# 2#", "")},
                {"label": "Item",         "value": row.get("#Line# Item", "")},
                {"label": "Avery%",       "value": row.get("Avery%", "")},
                {"label": "Part#",        "value": row.get("Part#", "")},
                {"label": "QTY",          "value": row.get("#Line# QTY", "")},
                {"label": "SBU",          "value": row.get("#Zoom#SBU", "")},
                {"label": "Program",      "value": row.get("#Zoom#PROGRAM", "")},
                {"label": "Season Year",  "value": row.get("#Zoom#SEASON YEAR", "")},
                {"label": "VIN Number",   "value": row.get("#Zoom#VIN NUMBER", "")},
                {"label": "Quarter",      "value": row.get("#Zoom#QUARTER", "")},
                {"label": "Quarter Year", "value": row.get("#Zoom#QUARTER YEAR", "")},
                {"label": "Fibre Content",     "value": row.get("#Zoom#FIBRE CONTENT", "")},
                {"label": "Country of Origin", "value": row.get("#Zoom#COUNTRY OF ORIGIN", "")},
                {"label": "Shipping Note",     "value": row.get("SHIPPING ONLY NOTE #3", "")},
                {"label": "PO",                "value": row.get("#Zoom#PO", "")},
                {"label": "Color",             "value": row.get("#Zoom#COLOR", "")},
                {"label": "Note",              "value": row.get("NOTE", "")},
            ],
            "style_size_rows": [
                {
                    "style": sr.get("STYLE", ""),
                    "size":  sr.get("SIZE", ""),
                    "qty":   sr.get("#Zoom# QTY", ""),
                    "upc":   sr.get("UPC", ""),
                    "ean":   sr.get("EAN", ""),
                }
                for sr in row.get("style_size_rows", [])
            ],
        })

    pdf_count = UploadedFile.objects.filter(job=run.job, file_type="pdf").count()

    return render(request, "carter_detail.html", {
        "run":            run,
        "summary":        run.summary,
        "po_rows":        po_rows,
        "pdf_count":      pdf_count,
        "field_rows":     run.field_rows,
        "table_rows":     run.table_rows,
        "unmapped_pdf":   run.unmapped_pdf,
        "unmapped_excel": run.unmapped_excel,
    })



