import re
import unicodedata

from .utils import _collapse_spaces, _stringify


CANONICAL_FIELD_ALIASES = {
    "customer_po_no": [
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
        "nike po# (optional)",
        "nike po# optional",
        "nike po#",
        "nike po",
        "Your order number",
        "p.o. #",
        "p.o.#",
        "p.o",
    ],
    
    "order_number": [
        "order number",
        "order no",
        "order #",
        "order#",
    ],
    "order_type": [
        "order type",
        "*order type",
    ],
    "web_order_number": [
        "web order #",
        "web order no",
        "web order number",
        "web confirmation no",
        "web confirmation number",
        "web confirmation #",
    ],
    "ordered_item": [
        "ordered item",
        "order item",
        "order_item",
        "item code",
        "customer item",
        "customer item #",
        "customer item number",
        "oracle part no",
        "nike im#",
        "nike im",
        "label reference",
    ],
    "item_number": [
        "item number",
        "texas xref no",
    ],
    "ad_part_number": [
        "part number",
        "avery dennison part number",
        "avery dennison rotary part number",
        "rotary part number",
        "avery dennison thermal part number",
    ],
    "line_number": [
        "line number",
        "line no",
        "line #",
        "line#",
    ],
    "date_ordered": [
        "date ordered",
        "order date",
        "order date:",
        "date :",
        "date",
    ],
    "request_ship_date": [
        "request ship date",
        "request date",
        "request date :",
        "request ship date :",
    ],
    "ordered_quantity": [
        "ordered quantity",
        "ordered qty",
        "order quantity",
        "order qty",
        "total order quantity",
        "total order qty",
        "oder quantity",
        "oder quality",
        "order quality",
        "oder qty",
        "quantity (pcs)",
    ],
    "heel_drop_type": [
        "heel drop type",
    ],
    "factory_code": [
        "factory code",
        "factory code (10 digits)",
        "factory code (mandatory,max 12 chars)",
        "factory code (mandatory, max 12 chars)",
    ],
    "factory": [
        "factory",
    ],
    "order_company": [
        "order company",
        "ordering company",
    ],
    "color": [
        "color",
        "colour",
        "color code",
        "colour code",
        "color name",
        "colour name",
    ],
    "po_remark": [
        "po remark",
        "po_remark",
        "po remarks",
        "po remarks/comments",
        "remark",
        "remarks",
    ],
    "is_no": [
        "is",
        "is#",
        "is no",
        "is number",
    ],
    "type_optional": [
        "type optional",
        "type (optional)",
    ],
    "total_quantity": [
        "total",
        "total:",
        "total quantity",
        "total qty",
    ],
    "style": [
        "style",
        "style number",
        "style no",
    ],
    "material_content": [
        "material content",
        "fibre summary",
        "fiber summary",
        "fibre summary value",
        "fiber summary value",
    ],
    "care_set": [
        "care set",
        "care set#",
        "care_set",
        "care set code",
        "care set# (im#3222-ta would only use eq15 & eq30) for emea, usa/canada,asian / call out by care set",
        "care set# (im#3222-ta would only use eq15 & eq30) for emea, usa/canada,asian",
    ],
    "class_no": [
        "class",
        "class#",
        "class no",
    ],
    "kg_no": [
        "kg",
        "kg#",
        "kg no",
    ],
    "en_code": [
        "en code",
        "encode",
    ],
    "production_date": [
        "production date",
        "for im#3111-ta & im#3222-ta production date (mm/yyyy) (mandatory)",
        "for im#3111-ta & im#3222-ta production date (mm/yyyy)",
        "production date (mm/yyyy) (mandatory)",
        "production date (mm/yyyy)",
    ],
    "season_code": [
        "season",
        "season code",
        "season and date",
    ],
    "garment_style": [
        "garment style field",
        "garment style field pls select old or new fit",
        "garment_style",
        "garment style :",
        "garment style",
    ],
    "country_of_origin": [
        "coo",
        "country of origin",
        "coo in english",
        "coo english",
        "country of origin coo",
        "country of origin coo in english",
    ],
    "coo_french": [
        "coo in french",
        "coo french",
        "coo_french",
        "coo in french :",
    ],
    "size_matrix": [
        "size matrix",
        "size matrix#",
        "sizematrix",
        "sizematrix#",
        "sizematrix #",
        "performance size matrix#",
        "performance size matrix no",
        "performance_size_matrix_no",
        "size matrix performance size matrix#",
        "size matrix performance matrix#",
    ],
    "category_logo": [
        "category logo",
        "category logos",
    ],
    "fit_system_logo": [
        "fit system logo",
        "fit system logos",
        "fit system logo optional",
        "fit system logos optional",
    ],
    "silhouette_optional": [
        "silhouette optional",
        "silhouette (optional)",
        "franchise",
    ],
    "inseam_style": [
        "inseam style",
        "inseam_style_optional",
        "inseam style optional",
        "inseam style optional regular short long tall",
        "inseam style :",
        "inseam",
    ],
    "fit_modifier": [
        "fit modifier",
        "fit modifier optional",
        "fit_modifier_optional",
        "fit name",
    ],
    "country": [
        "country",
    ],
    "size": [
        "size",
    ],
    "nike_woven_rubber_chloroprene": [
        "rubber/chloroprene rubber",
        "rubber chloroprene rubber",
        "rubber/chloroprene rubber",
    ],
    "nike_woven_polyurethane": [
        "polyurethane (pu)",
        "polyurethane pu",
        "polyurethane (pu)",
    ],
    "nike_woven_leather_content": [
        "cow/pig/goatskin/leather",
        "cow pig goatskin leather",
        "cow/pig/goatskin/leather",
    ],
    "nike_woven_leather_statement": [
        "leather statement",
        "leather statement",
        "leather statement",
    ],
    "nike_woven_nfhs_magnetic": [
        "nfhs/ncaa/magnetic",
        "nfhs ncaa magnetic",
        "nfhs/ncaa/magnetic",
    ],
    "nike_woven_ce_logo": [
        "ce logo",
        "ce logo",
        "ce logo",
    ],
}


FIELD_LABELS = {
    "customer_po_no": "Customer PO No",
    "order_number": "Order Number",
    "order_type": "Order Type",
    "web_order_number": "Web Order Number",
    "ad_part_number": "AD Part Number",
    "ordered_item": "Customer Item Number / Ordered Item",
    "item_number": "Item Number",
    "line_number": "Line Number",
    "style": "Style",
    "material_content": "Material Content",
    "care_set": "Care Set",
    "class_no": "Class",
    "kg_no": "KG",
    "en_code": "EN Code",
    "production_date": "Production Date",
    "season_code": "Season Code",
    "ordered_quantity": "Total Quantity",
    "heel_drop_type": "Heel Drop Type",
    "factory_code": "Factory Code",
    "factory": "Factory",
    "order_company": "Order Company",
    "color": "Color",
    "po_remark": "PO Remark",
    "is_no": "IS No",
    "type_optional": "Type Optional",
    "total_quantity": "Total",
    "date_ordered": "Date Ordered",
    "request_ship_date": "Request Ship Date",
    "country": "Country",
    "size": "Size",
    "garment_style": "Garment Style",
    "country_of_origin": "Country of Origin",
    "coo_french": "COO French",
    "size_matrix": "Size Matrix",
    "category_logo": "Category Logo",
    "fit_system_logo": "Fit System Logo",
    "silhouette_optional": "Silhouette (optional)",
    "inseam_style": "Inseam Style",
    "fit_modifier": "Fit Modifier",
    "nike_woven_rubber_chloroprene": "IM#3111/3222 Rubber/Chloroprene",
    "nike_woven_polyurethane": "IM#3111/3222 Polyurethane",
    "nike_woven_leather_content": "IM#3111/3222 Leather Content",
    "nike_woven_leather_statement": "IM#3111/3222 Leather Statement",
    "nike_woven_nfhs_magnetic": "IM#3111 NFHS/NCAA/Magnetic",
    "nike_woven_ce_logo": "IM#3111 CE Logo",
    "nike_cnc_production_date":       "Production Date",
    "nike_cnc_country_of_origin":     "Country of Origin (COO)",
    "nike_cnc_factory_code":          "Factory Code",
    "nike_cnc_care_set":              "Care Set",
    "nike_cnc_fiber_polyester":       "Fibre – Polyester %",
    "nike_cnc_fiber_spandex":         "Fibre – Spandex %",
    "nike_cnc_fiber_polystyrene":     "Fibre – Polystyrene %",
    "nike_cnc_fiber_polyethylene_pe": "Fibre – Polyethylene (PE) %",
}


PRIORITY_KV_FIELDS = [
    "ordered_item",
    "season_code",
    "garment_style",
    "country_of_origin",
    "coo_french",
    "size_matrix",
    "category_logo",
    "fit_system_logo",
    "silhouette_optional",
    "inseam_style",
    "fit_modifier",
    "heel_drop_type",
    "is_no",
    "type_optional",
    "factory_code",
    "material_content",
    "care_set",
    "class_no",
    "kg_no",
    "en_code",
    "production_date",
    "ordered_quantity",
    "order_type",
    "nike_woven_rubber_chloroprene",
    "nike_woven_polyurethane",
    "nike_woven_leather_content",
    "nike_woven_leather_statement",
    "nike_woven_nfhs_magnetic",
    "nike_woven_ce_logo",
]


ANCHOR_WEIGHTS = {
    "customer_po_no": 5,
    "order_number": 5,
    "web_order_number": 5,
    "ad_part_number": 4,
    "ordered_item": 4,
    "item_number": 4,
    "line_number": 3,
    "season_code": 2,
    "size_matrix": 4,
    "style": 2,
    "ordered_quantity": 2,
    "order_type": 1,
    "heel_drop_type": 1,
    "is_no": 1,
    "type_optional": 1,
    "factory_code": 1,
    "factory": 1,
    "order_company": 1,
    "color": 1,
    "material_content": 1,
    "care_set": 1,
    "production_date": 1,
}


ROW_KEY_FIELDS = [
    "ordered_item",
    "line_number",
    "item_number",
    "style",
    "size",
    "material_content",
    "care_set",
    "class_no",
    "kg_no",
    "en_code",
    "production_date",
    "season_code",
    "heel_drop_type",
    "is_no",
    "type_optional",
    "factory_code",
    "factory",
    "po_remark",
    "ordered_quantity",
    "order_type",
]


TABLE_META_LABELS = {
    "customer_po_no": "Customer PO No",
    "item_number": "Item Number",
    "ordered_item": "Item Code",
    "ordered_quantity": "Total",
    "order_type": "Order Type",
    "total_quantity": "Total",
    "season_code": "Season Code",
    "garment_style": "Garment Style",
    "size_matrix": "Size Matrix",
    "category_logo": "Category Logo",
    "fit_system_logo": "Fit System Logo",
    "silhouette_optional": "Silhouette (optional)",
    "fit_modifier": "Fit Modifier",
    "inseam_style": "Inseam Style",
    "country_of_origin": "Country Of Origin",
    "coo_french": "COO French",
    "material_content": "Material Content",
    "care_set": "Care Set",
    "class_no": "Class",
    "kg_no": "KG",
    "en_code": "EN Code",
    "production_date": "Production Date",
    "heel_drop_type": "Heel Drop Type",
    "factory_code": "Factory Code",
    "factory": "Factory",
    "order_company": "Order Company",
    "color": "Color",
    "po_remark": "PO Remark",
    "is_no": "IS No",
    "type_optional": "Type Optional",
    "nike_woven_rubber_chloroprene": "Rubber/Chloroprene",
    "nike_woven_polyurethane": "Polyurethane",
    "nike_woven_leather_content": "Leather Content",
    "nike_woven_leather_statement": "Leather Statement",
    "nike_woven_nfhs_magnetic": "NFHS/NCAA/Magnetic",
    "nike_woven_ce_logo": "CE Logo",
}


ATTRIBUTE_TABLE_FIELDS = [
    "customer_po_no",
    "item_number",
    "ordered_item",
    "season_code",
    "garment_style",
    "country_of_origin",
    "material_content",
    "care_set",
    "class_no",
    "kg_no",
    "en_code",
    "production_date",
    "size_matrix",
    "inseam_style",
    "fit_modifier",
    "heel_drop_type",
    "is_no",
    "type_optional",
    "factory_code",
    "factory",
    "po_remark",
    "ordered_quantity",
    "order_type",
    "material_content",
    "care_set",
    "class_no",
    "kg_no",
    "en_code",
    "production_date",
    "nike_woven_rubber_chloroprene",
    "nike_woven_polyurethane",
    "nike_woven_leather_content",
    "nike_woven_leather_statement",
    "nike_woven_nfhs_magnetic",
    "nike_woven_ce_logo",
]


SKIP_TOP_LEVEL_KEYS = {
    "full_text",
    "pdf_full_text",
    "grouped_sections",
    "page_wise",
    "pdf_kv_pairs",
    "tables_json",
    "pdf_tables",
    "excel_tables",
}


SUMMARY_KEYS = (
    "total",
    "matched",
    "different",
    "missing_in_a",
    "missing_in_b",
    "cross_key_matched",
)


SPLIT_PLUGIN_VALID_SIZES = {
    "XXS",
    "XS",
    "S",
    "M",
    "L",
    "XL",
    "XXL",
    "XXXL",
    "2XL",
    "3XL",
    "4XL",
    "5XL",
}

SPLIT_PLUGIN_SIZE_ORDER = [
    "XXS",
    "XS",
    "S",
    "M",
    "L",
    "XL",
    "XXL",
    "XXXL",
    "2XL",
    "3XL",
    "4XL",
    "5XL",
]

SPLIT_PLUGIN_SIZE_RANK = {
    size: idx for idx, size in enumerate(SPLIT_PLUGIN_SIZE_ORDER)
}

SPLIT_PLUGIN_ORDER_HEADERS = [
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


PROMINENT_PAIR_SIGNAL_FIELDS = (
    "line_number",
    "goes_order_line",
    "sales_order_line",
    "order_line",
    "line_no",
    "line",
)


_EXACT_KEY_CANONICAL_OVERRIDES = {
    "item number": "item_number",
    "texas xref no": "item_number",
    "part number": "ad_part_number",
    "season": "season_code",
    "ordered item": "ordered_item",
    "order item": "ordered_item",
    "item code": "ordered_item",
    "style number": "style",
    "material content": "material_content",
    "coo": "country_of_origin",
    "care set": "care_set",
    "class": "class_no",
    "kg": "kg_no",
    "en code": "en_code",
    "production date": "production_date",
}

ALWAYS_SHOW_FIELDS = {
    "ordered_item",
    "ordered_quantity",
    "customer_po_no",
    "date_ordered",
    "production_date",
    "material_content",
    "care_set",
    "class_no",
    "kg_no",
    "en_code",
    "item_number",
    "order_type",
    "factory",
    "po_remark",
    "order_company",
    "color",
    "nike_woven_rubber_chloroprene",
    "nike_woven_polyurethane",
    "nike_woven_leather_content",
    "nike_woven_leather_statement",
    "nike_woven_nfhs_magnetic",
    "nike_woven_ce_logo",
}

CONDITIONAL_FIELDS = {"ordered_item", "item_number", "size", "date_ordered"}
SKIP_IF_ONE_SIDE_MISSING_FIELDS = {"ordered_item", "item_number", "order_type", "date_ordered"}
_PLACEHOLDER_DISPLAY_VALUES = {"-", "--", "—"}
_ITEM_PLACEHOLDER_VALUES = {"total", "total:", "qty", "quantity"}
_TABLE_ROW_KV_TARGETS = {
    "ordered_item",
    "season_code",
    "garment_style",
    "country_of_origin",
    "coo_french",
    "size_matrix",
    "inseam_style",
    "fit_modifier",
    "ordered_quantity",
    "order_type",
    "heel_drop_type",
    "is_no",
    "type_optional",
    "factory_code",
    "factory",
    "order_company",
    "color",
    "po_remark",
    "material_content",
    "care_set",
    "class_no",
    "kg_no",
    "en_code",
    "production_date",
}
_DISPLAY_PRESERVE_FIELDS = {"ordered_item", "item_number"}
_ROW_VALUE_SKIP_TOKENS = {"total", "total:", "qty", "quantity", "-", "--", "—"}


_COUNTRY_OF_ORIGIN_PREFIX_RE = re.compile(
    r"^(made\s+in|fabrique\s+en|fabrique\s+au|fabrique\s+a|coo\s+in\s+english|country\s+of\s+origin)\s*:?\s*",
    re.IGNORECASE,
)
_COUNTRY_OF_ORIGIN_EQUIVALENTS = {
    "turkiye": "turkey",
}

_MONTH_MAP = {
    "jan": "01",
    "feb": "02",
    "mar": "03",
    "apr": "04",
    "may": "05",
    "jun": "06",
    "jul": "07",
    "aug": "08",
    "sep": "09",
    "oct": "10",
    "nov": "11",
    "dec": "12",
}


def _ascii_fold(value):
    return unicodedata.normalize("NFKD", _stringify(value)).encode("ascii", "ignore").decode("ascii")


def _normalize_key_text(key):
    key = _collapse_spaces(key).lower()
    return re.sub(r"[^a-z0-9]+", " ", key).strip()


def _normalize_country_of_origin(value):
    text = _collapse_spaces(_ascii_fold(value)).lower()
    if not text:
        return ""

    parts = []
    for raw_part in re.split(r"\s*[/|;,]\s*", text):
        part = raw_part.strip()
        while part:
            stripped = _COUNTRY_OF_ORIGIN_PREFIX_RE.sub("", part).strip()
            if stripped == part:
                break
            part = stripped
        part = re.sub(r"[^a-z ]+", " ", part)
        part = re.sub(r"\s+", " ", part).strip()
        part = _COUNTRY_OF_ORIGIN_EQUIVALENTS.get(part, part)
        if part and part not in parts:
            parts.append(part)

    if parts:
        return parts[0]

    fallback = _COUNTRY_OF_ORIGIN_PREFIX_RE.sub("", text).strip()
    fallback = re.sub(r"[^a-z ]+", " ", fallback)
    return re.sub(r"\s+", " ", fallback).strip()


def _normalize_date_value(text):
    raw = _collapse_spaces(text).upper()
    if not raw:
        return ""

    raw = raw.replace("\u2212", "-").replace("\u2013", "-").replace("\u2014", "-")

    match = re.match(r"^(\d{1,2})[-/]([A-Z]{3})[-/](\d{2,4})$", raw)
    if match:
        day, mon, year = match.group(1).zfill(2), match.group(2).lower(), match.group(3)
        month_num = _MONTH_MAP.get(mon, "")
        if not month_num:
            return ""
        if len(year) == 2:
            year = "20" + year
        return f"{year}{month_num}{day}"

    match = re.match(r"^(\d{1,2})[-/](\d{1,2})[-/](\d{4})$", raw)
    if match:
        return f"{match.group(3)}{match.group(1).zfill(2)}{match.group(2).zfill(2)}"

    match = re.match(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})$", raw)
    if match:
        return f"{match.group(1)}{match.group(2).zfill(2)}{match.group(3).zfill(2)}"

    return ""


def _extract_embedded_customer_po(text):
    raw = _collapse_spaces(text)
    if not raw:
        return ""

    match = re.search(
        r"customer\s*p\s*o\s*(?:no|number|#)?\s*[:#]?\s*([A-Za-z0-9-]{4,40})",
        raw,
        re.IGNORECASE,
    )
    if not match:
        return ""

    candidate = re.sub(r"[^A-Za-z0-9-]+", "", match.group(1) or "").strip()
    if not candidate:
        return ""
    if candidate.isdigit():
        return ""
    return candidate


def _normalize_quantity_value(text):
    raw = _collapse_spaces(text).lower()
    if not raw:
        return ""

    raw = re.sub(
        r"^(?:ordered\s+)?(?:total\s+)?(?:qty|quantity)\s*:?\s*",
        "",
        raw,
    )
    raw = re.sub(r"(?<=\d)\s*(?:pcs?|pieces?|units?)\.?\s*$", "", raw).strip()
    if not raw or re.search(r"[a-z]", raw):
        return ""

    compact = re.sub(r"[\s,]+", "", raw)
    if not re.fullmatch(r"\d+(?:\.0+)?", compact):
        return ""

    return compact.split(".", 1)[0]


def _normalize_field_value(field, value):
    text = _collapse_spaces(value)
    if not text:
        return ""

    lower = text.lower()
    lower = lower.replace("\u2212", "-").replace("\u2013", "-").replace("\u2014", "-")

    if field in {"date_ordered", "request_ship_date", "production_date"}:
        normalized = _normalize_date_value(text)
        return normalized if normalized else re.sub(r"[^a-z0-9/\-]", "", lower)

    if field == "ordered_item":
        clean = re.sub(r"[^a-z0-9]+", "", lower)
        if re.match(r"^im\d", clean):
            clean = clean[2:]
        return clean

    if field in {"category_logo", "fit_system_logo", "silhouette_optional"}:
        clean = re.sub(r"[^a-z0-9]+", "", lower)
        if re.match(r"^im\d", clean):
            clean = clean[2:]
        return clean

    if field == "customer_po_no":
        embedded = _extract_embedded_customer_po(text)
        if embedded:
            embedded = embedded.lower().replace("\u2212", "-").replace("\u2013", "-").replace("\u2014", "-")
            return re.sub(r"[^a-z0-9-]+", "", embedded)
        return re.sub(r"[^a-z0-9-]+", "", lower)

    if field in {"item_number", "order_number"}:
        return re.sub(r"[^a-z0-9]+", "", lower)

    if field == "season_code":
        compact = re.sub(r"[^a-z0-9]+", "", lower)
        match = re.match(r"^([a-z]{1,2}\d{2,4})", compact)
        if match:
            return match.group(1)
        return compact

    if field == "country_of_origin":
        return _normalize_country_of_origin(text)

    if field == "coo_french":
        return re.sub(r"\s+", " ", lower).strip()

    if field == "line_number":
        return re.sub(r"[^0-9.]+", "", lower)

    if field in {"ordered_quantity", "total_quantity"}:
        return _normalize_quantity_value(text)

    if field == "heel_drop_type":
        return re.sub(r"[^a-z0-9+]+", "", lower)

    if field in {"factory_code", "factory", "is_no", "care_set", "class_no", "kg_no", "en_code"}:
        return re.sub(r"[^a-z0-9]+", "", lower)

    if field in {"po_remark", "order_company", "color"}:
        return re.sub(r"\s+", " ", lower).strip()

    if field == "type_optional":
        return re.sub(r"\s+", " ", lower).strip()

    if field in {"style", "country", "garment_style", "material_content"}:
        return re.sub(r"\s+", " ", lower).strip()

    if field == "size_matrix":
        digits = re.sub(r"[^0-9]+", "", lower)
        return digits or lower

    if field == "inseam_style":
        return lower.strip()
    
    if field in {"item_number", "order_number", "season_code"}:
        # Extract leading season code token before any parenthetical noise
        match = re.match(r"^([a-z]{1,2}\d{2,4})", re.sub(r"[^a-z0-9]+", "", lower))
        if match:
            return match.group(1)
        return re.sub(r"[^a-z0-9]+", "", lower)

    if field == "fit_modifier":
        cleaned = re.sub(r"\s+", " ", lower).strip()
        compact = re.sub(r"[^a-z0-9]+", "", cleaned)
        bare = re.sub(r"[^a-z]+", "", cleaned)
        if bare == "optional":
            return ""
        if re.fullmatch(r"\d*(fitname|descriptionline\d*)order", compact):
            return ""
        return cleaned

    return lower


def _normalize_split_plugin_order_value(header, value):
    text = _collapse_spaces(value)
    if not text:
        return ""

    normalized = (
        text.replace("\u2013", "-")
        .replace("\u2014", "-")
        .replace("\u2212", "-")
        .upper()
    )

    if header in {"Line #", "Quantity"}:
        return re.sub(r"[^0-9]+", "", normalized)

    if header == "Size":
        return re.sub(r"[^A-Z0-9/]+", "", normalized)

    if header == "Size category":
        return re.sub(r"[^A-Z0-9]+", " ", normalized).strip()

    return re.sub(r"[^A-Z0-9]+", "", normalized)


def _is_minimum_order_quantity_key(key_norm):
    tokens = set((key_norm or "").split())
    if not tokens:
        return False
    if "moq" in tokens:
        return True
    has_minimum_marker = bool(tokens & {"min", "minimum", "mimimum"})
    has_quantity_marker = bool(tokens & {"qty", "quantity"})
    return has_minimum_marker and has_quantity_marker


def _canonical_field_for_key(raw_key, raw_value=None):
    key_norm = _normalize_key_text(raw_key)
    if not key_norm:
        return None

    if key_norm == "factory":
        return "factory"

    if key_norm == "order":
        return None

    if _is_minimum_order_quantity_key(key_norm):
        return None

    embedded_po = _extract_embedded_customer_po(
        f"{_stringify_local(raw_key)}: {_stringify_local(raw_value)}"
    )
    if embedded_po:
        return "customer_po_no"

    exact_canonical = _EXACT_KEY_CANONICAL_OVERRIDES.get(key_norm)
    if exact_canonical is not None:
        if exact_canonical == "item_number":
            value_norm = _normalize_field_value("ordered_item", raw_value or "")
            if re.match(r"^\d{6,}", value_norm):
                return "ordered_item"
            if value_norm.startswith("im") and any(ch.isdigit() for ch in value_norm):
                return "ordered_item"
            if re.match(r"^lcl\d{3,}", value_norm):
                return "ordered_item"
        return exact_canonical

    for canonical, aliases in CANONICAL_FIELD_ALIASES.items():
        for alias in aliases:
            alias_norm = _normalize_key_text(alias)
            alias_tokens = alias_norm.split()
            key_tokens = key_norm.split()
            is_match = (
                key_norm == alias_norm
                or (len(alias_tokens) > 1 and alias_norm in key_norm)
                or (len(key_tokens) > 1 and key_norm in alias_norm and len(alias_norm) <= len(key_norm) + 4)
            )
            if is_match:
                if canonical == "item_number":
                    value_norm = _normalize_field_value("ordered_item", raw_value or "")
                    if re.match(r"^\d{6,}", value_norm):
                        return "ordered_item"
                    if value_norm.startswith("im") and any(ch.isdigit() for ch in value_norm):
                        return "ordered_item"
                    if re.match(r"^lcl\d{3,}", value_norm):
                        return "ordered_item"
                return canonical
    return None


def _canonical_table_meta_field(label):
    key = _normalize_key_text(label)
    if not key:
        return None

    if "season code" in key:
        return "season_code"
    if "garment style" in key or "garment style field" in key or "garment style field pls select" in key:
        return "garment_style"
    if "performance size matrix" in key or "size matrix" in key or "matrix performance" in key:
        return "size_matrix"
    if "sizematrix" in key or "size pallets" in key:
        return "size_matrix"
    if "category logo" in key or "category logos" in key:
        return "category_logo"
    if "fit system logo" in key or "fit system logos" in key:
        return "fit_system_logo"
    if "silhouette" in key or key == "franchise":
        return "silhouette_optional"
    if "fit modifier" in key:
        return "fit_modifier"
    if "heel drop type" in key:
        return "heel_drop_type"
    if "factory code" in key:
        return "factory_code"
    if key in {"is", "is no", "is number"} or key.startswith("is no"):
        return "is_no"
    if "type optional" in key:
        return "type_optional"
    if "inseam style" in key or key == "inseam":
        return "inseam_style"
    if "country of origin" in key or "coo in english" in key:
        return "country_of_origin"
    if "coo french" in key or "coo in french" in key:
        return "coo_french"
    return None


PRIORITY_FIELD_VALIDATORS = {
    "customer_po_no": lambda v: (
        bool(re.match(r"^[a-z0-9-]{5,40}$", v))
        and not v.startswith("px")
        and (
            (v.isdigit() and 5 <= len(v) <= 12)
            or (not v.isdigit() and any(ch.isalpha() for ch in v))
        )
    ),
    "ordered_item": lambda v: (
        (
            bool(re.match(r"^\d{6,}$", v))
            or bool(re.match(r"^[a-z0-9][a-z0-9_\-]{3,39}$", v))
        )
        and v.strip() not in {
            "total",
            "total:",
            "qty",
            "quantity",
            "item",
            "itemcode",
            "code",
            "description",
            "na",
            "none",
            "null",
            "select",
            "optional",
            "size",
            "style",
            "season",
            "country",
        }
        and not v.startswith("*")
        and len(v) <= 40
    ),
    "season_code": lambda v: bool(re.match(r"^[a-z]{1,2}\d{2,4}$", v)),
    "garment_style": lambda v: v.strip() in {"new fit", "old fit", "newfit", "oldfit"},
    "size_matrix": lambda v: bool(re.match(r"^\d{4,6}$", v)),
    "inseam_style": lambda v: v.strip() in {"regular", "short", "long", "tall"},
    "country_of_origin": lambda v: (
        len(v) >= 4
        and re.match(r"^[a-z ]+$", v) is not None
        and not any(c.isdigit() for c in v)
        and len(v) <= 60
    ),
    "coo_french": lambda v: len(v) >= 10 and " " in v,
    "fit_modifier": lambda v: (
        2 <= len(v) <= 100
        and v.strip() not in {"optional", "(optional)"}
        and not v.startswith("(fa20")
        and not v.startswith("fa20")
    ),
    "ad_part_number": lambda v: (
        bool(re.match(r"^[a-z0-9][a-z0-9_\-]{3,39}$", v))
        and v not in {"na", "none", "null", "tbd"}
    ),
    "ordered_quantity": lambda v: (
        v.isdigit()
        and 1 <= int(v) <= 9_999_999
    ),
    "total_quantity": lambda v: (
        v.isdigit()
        and 1 <= int(v) <= 9_999_999
    ),
    "date_ordered": lambda v: bool(re.match(r"^\d{8}$", v)) or bool(re.match(r"^\d{1,2}[/\-][a-z]{3}$", v)),
}

PRIORITY_FIELDS_SET = set(PRIORITY_FIELD_VALIDATORS.keys())


def _is_valid_priority_value(field, normalized_value):
    validator = PRIORITY_FIELD_VALIDATORS.get(field)
    if validator is None:
        return True
    try:
        return validator(normalized_value)
    except Exception:
        return False


def _stringify_local(value):
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return str(value)