# D - new
# final checking

import os
import re
import time
import zipfile
import shutil
import math
import pdfplumber

from django.conf import settings

from extraction_model.models import UploadJob, UploadedFile, ExtractionPage
from image import extract_invoice_key_values
from pdf import extract_invoice_key_values_from_pdf

from extraction_model.file_conversion import file_conversion, SAVE_DIR
from extraction_model.invoice_extraction import extract_invoice
from extraction_model.native_excel_extraction import extract_native_excel, is_native_excel
from extraction_model.excel_sheet_router import process_excel_by_sheet_type  # ← ADDED

RF_MODEL_PATH = os.path.join(settings.BASE_DIR, "rf_key_predictor.pkl")

EXCEL_EXTS = (".xlsx", ".xls", ".xlsb")
IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".bmp", ".tiff", ".gif", ".webp")
ZIP_EXTS = (".zip",)

CLEANUP_INTERVAL = 300  # 5 minutes

def cleanup_old_jobs(base_dir=SAVE_DIR, older_than_seconds=CLEANUP_INTERVAL, exclude_job_id=None):
    now = time.time()

    if not os.path.exists(base_dir):
        return

    for name in os.listdir(base_dir):
        if exclude_job_id and name == f"job_{exclude_job_id}":
            continue

        path = os.path.join(base_dir, name)

        try:
            if now - os.path.getmtime(path) > older_than_seconds:
                if os.path.isdir(path):
                    shutil.rmtree(path, ignore_errors=True)
                else:
                    os.remove(path)

        except Exception as e:
            pass

# HELPERS
def get_unique_filename(directory, filename):
    base, ext = os.path.splitext(filename)
    counter = 1
    unique_filename = filename
    while os.path.exists(os.path.join(directory, unique_filename)):
        unique_filename = f"{base}_{counter}{ext}"
        counter += 1
    return unique_filename

def detect_file_type(path: str) -> str:
    low = path.lower()
    if low.endswith(ZIP_EXTS):
        return "zip"
    if low.endswith(EXCEL_EXTS):
        return "excel"
    if low.endswith(IMAGE_EXTS):
        return "image"
    if low.endswith(".pdf"):
        return "pdf"
    return "other"

def save_uploaded_file(uploaded_file, out_dir: str) -> str:
    os.makedirs(out_dir, exist_ok=True)
    filename = get_unique_filename(out_dir, uploaded_file.name)
    out_path = os.path.join(out_dir, filename)

    with open(out_path, "wb") as f:
        for chunk in uploaded_file.chunks():
            f.write(chunk)

    return out_path

def safe_extract_zip(zip_path: str, out_dir: str) -> str:
    extracted_dir = os.path.join(out_dir, "extracted")
    os.makedirs(extracted_dir, exist_ok=True)

    with zipfile.ZipFile(zip_path, "r") as z:
        for member in z.namelist():
            member_path = os.path.normpath(os.path.join(extracted_dir, member))
            if not os.path.abspath(member_path).startswith(os.path.abspath(extracted_dir)):
                continue
            z.extract(member, extracted_dir)

    return extracted_dir

def iter_all_files(root_dir: str):
    for root, _, files in os.walk(root_dir):
        for name in files:
            yield os.path.join(root, name)

# TABLE HELPERS
def normalize_pdf_direct(pdf_path):
    import fitz
    import pdfplumber
    import os
    from django.conf import settings

    output_dir = os.path.join(settings.MEDIA_ROOT, "processing")
    os.makedirs(output_dir, exist_ok=True)

    base_name = os.path.basename(pdf_path).replace(".pdf", "_normalized.pdf")
    output_pdf = os.path.join(output_dir, base_name)

    doc = fitz.open(pdf_path)

    with pdfplumber.open(pdf_path) as pdf:

        for page_index, page in enumerate(pdf.pages):

            words = page.extract_words(use_text_flow=True)
            if not words:
                continue

            # ── Find header row: look for "No." + "Category" + "Quantity" pattern ──
            rows_by_y = {}
            for w in words:
                y = round(w["top"] / 5) * 5
                rows_by_y.setdefault(y, []).append(w)

            header_y = None
            header_words = []
            for y, row_words in sorted(rows_by_y.items()):
                texts = [w["text"].lower() for w in row_words]
                joined = " ".join(texts)
                if "category" in joined and ("quantity" in joined or "no." in joined or "size" in joined):
                    header_y = y
                    header_words = row_words
                    break

            if header_y is None:
                continue

            # ── Find data rows below header ──
            data_words = [w for w in words if w["top"] > header_y + 5]

            if not data_words:
                continue

            # ── Table bounds ──
            all_table_words = header_words + data_words
            x0 = min(w["x0"] for w in all_table_words)
            x1 = max(w["x1"] for w in all_table_words)
            y0 = min(w["top"] for w in header_words)
            y1 = max(w["bottom"] for w in data_words)

            page_fitz = doc[page_index]

            # ── Draw outer box — start from header top, not data top ──
            y0 = min(w["top"] for w in header_words)
            page_fitz.draw_rect(fitz.Rect(x0, y0, x1, y1), color=(0, 0, 0), width=1)

            # ── Draw header bottom line ──
            header_bottom = max(w["bottom"] for w in header_words)
            page_fitz.draw_line((x0, header_bottom), (x1, header_bottom), width=1)

            header_cols = sorted(header_words, key=lambda w: w["x0"])
            col_boundaries = [x0]

            for w in header_cols:
                if w["x0"] - col_boundaries[-1] > 10:
                    col_boundaries.append(w["x0"])

            col_boundaries.append(x1)

            final_boundaries = [col_boundaries[0]]
            for x in col_boundaries[1:]:
                if x - final_boundaries[-1] > 8:
                    final_boundaries.append(x)

            for x in final_boundaries:
                page_fitz.draw_line((x, y0), (x, y1), width=0.5)

            data_rows_by_y = {}
            for w in data_words:
                y = round(w["top"] / 5) * 5
                data_rows_by_y.setdefault(y, []).append(w)

            prev_y = header_bottom
            for y in sorted(data_rows_by_y.keys()):
                if y - prev_y > 8:
                    row_words_at_y = data_rows_by_y[y]
                    row_text = " ".join(w["text"] for w in row_words_at_y).strip()
                    if re.match(r'^/\w+$', row_text):
                        continue
                    page_fitz.draw_line((x0, y), (x1, y), width=0.3)
                    prev_y = y

    doc.save(output_pdf)
    doc.close()

    return output_pdf

import pdfplumber

def is_native_pdf(pdf_path, text_threshold=50):
    """
    True  → Digital PDF
    False → Scanned PDF
    """
    try:
        with pdfplumber.open(pdf_path) as pdf:

            if len(pdf.pages) == 0:
                return False

            first_page = pdf.pages[0]
            text = first_page.extract_text()

            if not text:
                return False

            return len(text.strip()) >= text_threshold

    except Exception:
        return False

def _page_sort_key(page_number):
    m = re.search(r'(\d+)$', str(page_number))
    return int(m.group(1)) if m else 0


# SAVE EXTRACTION PAGES
def save_extraction_pages(uploaded_file_obj: UploadedFile, data: dict):
    """
    Splits the extracted JSON into per-page rows and stores them in ExtractionPage.

    Handles three data shapes:
      - Native PDF / Excel: has 'page_wise' dict keyed by page label
      - Scanned PDF:        has 'pdf_full_text', 'pdf_kv_pairs', 'pdf_tables' dicts keyed by page
      - Image / flat:       no page structure — stored as a single 'page_1' row
    """
    ExtractionPage.objects.filter(file=uploaded_file_obj).delete()

    page_wise = data.get("page_wise") or {}
    full_text_by_page = data.get("pdf_full_text") or data.get("full_text") or {}
    kv_by_page = data.get("pdf_kv_pairs") or {}
    tables_by_page = data.get("pdf_tables") or data.get("tables_json") or {}
    excel_tables_by_page = data.get("excel_tables") or {}
    grouped_sections = data.get("grouped_sections") or []

    pages = []

    if page_wise:
        # Native PDF / Excel path
        for idx, page_key in enumerate(sorted(page_wise.keys(), key=_page_sort_key)):
            page_data = page_wise[page_key]
            pages.append(ExtractionPage(
                file=uploaded_file_obj,
                page_number=_page_sort_key(page_key),
                full_text=full_text_by_page.get(page_key, ""),
                kv_pairs=kv_by_page.get(page_key, []),
                cleaned_tables=page_data.get("tables", []) if isinstance(page_data, dict) else [],
                excel_tables=excel_tables_by_page.get(page_key, []),
                grouped_sections=grouped_sections if idx == 0 else [],
            ))

    elif kv_by_page or full_text_by_page or tables_by_page:
        # Scanned PDF
        all_page_keys = sorted(
            set(list(kv_by_page.keys()) + list(full_text_by_page.keys()) + list(tables_by_page.keys())),
            key=_page_sort_key,
        )
        for idx, page_key in enumerate(all_page_keys):
            pages.append(ExtractionPage(
                file=uploaded_file_obj,
                page_number=_page_sort_key(page_key),
                full_text=full_text_by_page.get(page_key, ""),
                kv_pairs=kv_by_page.get(page_key, []),
                cleaned_tables=tables_by_page.get(page_key, []),
                excel_tables=excel_tables_by_page.get(page_key, []),
                grouped_sections=grouped_sections if idx == 0 else [],
            ))

    else:
        # Image extraction — single page
        image_kv = {
            k: v for k, v in data.items()
            if k not in ("table_data", "unpaired_keys", "unpaired_values")
        }
        pages.append(ExtractionPage(
            file=uploaded_file_obj,
            page_number=1,
            full_text="",
            kv_pairs=image_kv,
            cleaned_tables=data.get("table_data") or [],
            excel_tables=[],
            grouped_sections=[],
        ))

    if pages:
        ExtractionPage.objects.bulk_create(pages)

# MAIN ENTRY: PROCESS UPLOADS
def process_uploaded_inputs(*, user, uploaded_files, job_title: str | None = None):
    job = UploadJob.objects.create(user=user, title=job_title or "")
    job_dir = os.path.join(SAVE_DIR, f"job_{job.id}")
    os.makedirs(job_dir, exist_ok=True)

    response = {
        "job_id": job.id,
        "created_at": job.created_at.isoformat(),
        "files": [],
        "excel_results": [],
        "image_results": [],
        "pdf_results": [],
        "errors": [],
    }

    # 1) Save uploads
    saved_paths = []
    uploaded_file_objs = []

    for uf in uploaded_files:
        try:
            disk_path = save_uploaded_file(uf, job_dir)
            ftype = detect_file_type(disk_path)

            db_file = UploadedFile.objects.create(
                job=job,
                original_name=uf.name,
                file_type=ftype,
                file_path=disk_path
            )

            uploaded_file_objs.append(db_file)
            saved_paths.append(disk_path)
            response["files"].append({"id": db_file.id, "name": db_file.original_name, "type": db_file.file_type})
        except Exception as e:
            response["errors"].append({"file": getattr(uf, "name", "unknown"), "error": str(e)})

    # 2) Extract zips
    scan_roots = [job_dir]
    discovered_file_objs = []

    for path in list(saved_paths):
        if path.lower().endswith(".zip"):
            try:
                extracted_root = safe_extract_zip(path, job_dir)
                scan_roots.append(extracted_root)
            except Exception as e:
                response["errors"].append({"file": os.path.basename(path), "error": f"zip extract failed: {e}"})

    # 3) Collect and save extracted files
    seen = set()
    excel_paths = []
    image_paths = []
    pdf_paths = []

    for root in scan_roots:
        for fp in iter_all_files(root):
            if fp in seen:
                continue
            seen.add(fp)

            ftype = detect_file_type(fp)
            if ftype == "excel":
                excel_paths.append(fp)
            elif ftype == "image":
                image_paths.append(fp)
            elif ftype == "pdf":
                pdf_paths.append(fp)

            if fp not in saved_paths:
                try:
                    db_file = UploadedFile.objects.create(
                        job=job,
                        original_name=os.path.basename(fp),
                        file_type=ftype,
                        file_path=fp
                    )

                    discovered_file_objs.append(db_file)
                    response["files"].append({"id": db_file.id, "name": db_file.original_name, "type": db_file.file_type})
                except Exception as e:
                    response["errors"].append({"file": os.path.basename(fp), "error": f"db save failed: {e}"})

    def find_uploaded_obj_for_path(p: str):
        bn = os.path.basename(p)
        for obj in (uploaded_file_objs + discovered_file_objs):
            if obj.original_name == bn or os.path.basename(obj.file_path or "") == bn:
                return obj
        return None

    # 4) IMAGE EXTRACTION
    for img_path in image_paths:
        try:
            img_obj = find_uploaded_obj_for_path(img_path)
            if img_obj is None:
                img_obj = UploadedFile.objects.create(
                    job=job,
                    original_name=os.path.basename(img_path),
                    file_type="image",
                    file_path=img_path
                )

            result_tuple = extract_invoice_key_values(img_path)
            (
                invoice_info, company_info, contact_info, financial_info,
                item_info, shipping_info, payment_info, signature_info,
                table_data, other_extracted_data, unpaired_keys, unpaired_values
            ) = result_tuple

            image_json = {
                "invoice_info": invoice_info,
                "company_info": company_info,
                "contact_info": contact_info,
                "financial_info": financial_info,
                "item_info": item_info,
                "shipping_info": shipping_info,
                "payment_info": payment_info,
                "signature_info": signature_info,
                "table_data": table_data,
                "other_extracted_data": other_extracted_data,
                "unpaired_keys": unpaired_keys,
                "unpaired_values": unpaired_values,
            }

            save_extraction_pages(img_obj, image_json)
            response["image_results"].append({"file_id": img_obj.id, "file": img_obj.original_name, "data": image_json})

        except Exception as e:
            response["errors"].append({"file": os.path.basename(img_path), "error": str(e)})

    # 4.5) PDF PROCESSING
    for pdf_path in pdf_paths:
        try:
            print(f"\n🔹 Processing PDF: {pdf_path}")

            pdf_obj = find_uploaded_obj_for_path(pdf_path)
            print(f"➡️ Existing PDF Object: {pdf_obj}")

            if pdf_obj is None:
                print("🆕 Creating new UploadedFile object...")
                pdf_obj = UploadedFile.objects.create(
                    job=job,
                    original_name=os.path.basename(pdf_path),
                    file_type="pdf",
                    file_path=pdf_path
                )
            else:
                print(f"✅ Found existing UploadedFile ID: {pdf_obj.id}")

            # Skip derived PDFs
            if pdf_obj.derived_from_id:
                print(f"⏭️ Skipping derived PDF (ID: {pdf_obj.id})")
                continue

            print("🔍 Checking if PDF is native or scanned...")

            if is_native_pdf(pdf_path):
                print("📄 PDF Type: NATIVE")

                try:
                    print("⚙️ Normalizing PDF...")
                    normalized_pdf = normalize_pdf_direct(pdf_path)

                    print("🧾 Extracting invoice from normalized PDF...")
                    extracted_json = extract_invoice(normalized_pdf)

                    print("✅ Extraction completed (native).")

                except Exception as e:
                    import traceback
                    print(f"❌ FULL TRACEBACK:")
                    traceback.print_exc()
                    print(f"❌ Error during native processing: {str(e)}")
                    raise

            else:
                print("🖼️ PDF Type: SCANNED (OCR flow)")

                print("⚙️ Running OCR extraction...")
                raw = extract_invoice_key_values_from_pdf(pdf_path)

                print("📦 OCR Raw Output Keys:", raw.keys())

                extracted_json = {
                    "pdf_type": "scanned",
                    "pdf_kv_pairs": raw.get("key_value_pairs") or {},
                    "pdf_tables": raw.get("tables") or {},
                    "pdf_full_text": raw.get("full_text") or {},
                }

                print("✅ Extraction completed (scanned).")

            print("💾 Saving extraction result...")
            save_extraction_pages(pdf_obj, extracted_json)

            print(f"✅ Saved successfully for PDF ID: {pdf_obj.id}")

            response.setdefault("pdf_results", []).append({
                "pdf_file_id": pdf_obj.id,
                "pdf_file": pdf_obj.original_name,
                "data": extracted_json,
            })

            print("📤 Added result to response.")

        except Exception as e:
            print(f"🔥 ERROR processing {pdf_path}: {str(e)}")

            response["errors"].append({
                "file": os.path.basename(pdf_path),
                "error": str(e)
            })

    # 5) EXCEL — route each sheet to the right pipeline
    for excel_path in excel_paths:
        try:
            excel_obj = find_uploaded_obj_for_path(excel_path)
            if excel_obj is None:
                excel_obj = UploadedFile.objects.create(
                    job=job,
                    original_name=os.path.basename(excel_path),
                    file_type="excel",
                    file_path=excel_path
                )

            print(f"\nRouting Excel by sheet type: {excel_path}")
            extracted_json = process_excel_by_sheet_type(excel_path)
            save_extraction_pages(excel_obj, extracted_json)

            response["excel_results"].append({
                "excel_file_id": excel_obj.id,
                "excel_file":    excel_obj.original_name,
                "excel_type":    extracted_json.get("excel_type", "mixed"),
                "pdf_file_id":   None,
                "pdf_file":      None,
                "data":          extracted_json,
            })

        except Exception as e:
            response["errors"].append({
                "file":  os.path.basename(excel_path),
                "error": str(e),
            })

    cleanup_old_jobs(exclude_job_id=job.id)
    return response