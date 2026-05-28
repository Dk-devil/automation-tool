from django.db import models
from django.contrib.auth.models import User


class UploadJob(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="upload_jobs")
    title = models.CharField(max_length=255, blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Job {self.id} - {self.user.username}"


class UploadedFile(models.Model):

    FILE_TYPES = (
        ("zip", "Zip"),
        ("excel", "Excel"),
        ("pdf", "PDF"),
        ("image", "Image"),
        ("other", "Other"),
    )

    job = models.ForeignKey(
        UploadJob,
        on_delete=models.CASCADE,
        related_name="files"
    )

    original_name = models.CharField(max_length=255)
    file_type = models.CharField(max_length=20, choices=FILE_TYPES, default="other")
    file_path = models.TextField(null=True, blank=True)

    derived_from = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="derived_files"
    )

    uploaded_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.original_name} ({self.file_type})"


class ExtractionPage(models.Model):
    """
    Stores extracted data for a single page of an uploaded file, split into
    full_text, kv_pairs, and tables columns.
    """
    file = models.ForeignKey(
        UploadedFile,
        on_delete=models.CASCADE,
        related_name="extraction_pages",
    )
    page_number = models.PositiveIntegerField()  # 1, 2, 3 … sorted numerically by DB
    full_text = models.JSONField(default=dict)
    kv_pairs = models.JSONField(default=list)
    cleaned_tables = models.JSONField(default=list)
    excel_tables = models.JSONField(default=list)
    grouped_sections = models.JSONField(default=list)  # stored on first page only
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["page_number"]
        unique_together = [("file", "page_number")]

    def __str__(self):
        return f"{self.file.original_name} — {self.page_number}"


class UserProfile(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="profile")
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return f"Profile({self.user.username}, active={self.is_active})"


class ComparisonRun(models.Model):
    """
    Header record for a 2-file comparison execution.
    Heavy per-pair detail lives in ComparisonPagePair (FK).
    """
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="comparison_runs")
    job = models.ForeignKey(UploadJob, on_delete=models.CASCADE, related_name="comparison_runs")

    source_file_a = models.ForeignKey(
        UploadedFile,
        on_delete=models.CASCADE,
        related_name="comparison_source_a_runs",
    )
    source_file_b = models.ForeignKey(
        UploadedFile,
        on_delete=models.CASCADE,
        related_name="comparison_source_b_runs",
    )

    extracted_file_a = models.ForeignKey(
        UploadedFile,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="comparison_extracted_a_runs",
    )
    extracted_file_b = models.ForeignKey(
        UploadedFile,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="comparison_extracted_b_runs",
    )

    # ── New header fields ──────────────────────────────────────────────────
    mode = models.CharField(max_length=60, default="anchor_page_mapping_v2")
    # {kv: {total,matched,different,...}, tables: {...}, page_mapping: {mapped_pairs,...}}
    summary = models.JSONField(default=dict)
    # [{page_a, page_b, score, confidence, matched_anchors}]  — lightweight, no kv/table rows
    page_mappings = models.JSONField(default=list)
    # {file_a: [...], file_b: [...]}
    unmapped_pages = models.JSONField(default=dict)
    # {comparison_data_version, job_id, source_file names/ids, extracted_file ids}
    meta = models.JSONField(default=dict)

    # ── Legacy blob — null for new records, kept for backward-compat migration ──
    comparison_data = models.JSONField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=["user", "id"], name="cmp_run_user_id_idx"),
        ]

    def __str__(self):
        return (
            f"ComparisonRun {self.id} "
            f"({self.source_file_a.original_name} vs {self.source_file_b.original_name})"
        )


class ComparisonPagePair(models.Model):
    """
    One matched page-pair from a ComparisonRun.
    Stores the full kv_rows + table_rows for that pair only.
    """
    run = models.ForeignKey(
        ComparisonRun,
        on_delete=models.CASCADE,
        related_name="page_pairs",
    )
    pair_index = models.PositiveIntegerField()

    page_a = models.CharField(max_length=255)
    page_b = models.CharField(max_length=255)
    score = models.IntegerField(default=0)
    confidence = models.IntegerField(default=0)

    prominent_signal = models.JSONField(default=dict)
    matched_anchors = models.JSONField(default=list)

    kv_rows = models.JSONField(default=list)
    kv_summary = models.JSONField(default=dict)
    table_rows = models.JSONField(default=list)
    table_summary = models.JSONField(default=dict)

    class Meta:
        ordering = ["pair_index"]
        indexes = [
            models.Index(fields=["run", "pair_index"], name="cmp_pair_run_idx_idx"),
        ]

    def __str__(self):
        return f"Pair {self.pair_index}: {self.page_a} <-> {self.page_b} (Run #{self.run_id})"

class CarterRun(models.Model):
    """
    Header record for a Carter PDF-vs-Excel mapping execution.
    Mirrors the structure of ComparisonRun but tailored for Carter.
    """
    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="carter_runs",
    )
    job = models.ForeignKey(
        UploadJob,
        on_delete=models.CASCADE,
        related_name="carter_runs",
    )
    source_file_a = models.ForeignKey(
        UploadedFile,
        on_delete=models.CASCADE,
        related_name="carter_runs_as_a",   # the PDF
    )
    source_file_b = models.ForeignKey(
        UploadedFile,
        on_delete=models.CASCADE,
        related_name="carter_runs_as_b",   # the Excel
    )
    title = models.CharField(max_length=255, blank=True)

    # ── Mapping results ───────────────────────────────────────────────────────
    # { matched, mismatched, missing_in_pdf, missing_in_excel, total_fields, match_pct }
    summary = models.JSONField(default=dict)

    # [ { field, pdf_value, excel_value, status }, ... ]
    field_rows = models.JSONField(default=list)

    # [ { table_label, row_index, field, pdf_value, excel_value, status }, ... ]
    table_rows = models.JSONField(default=list)

    # PDF keys that had no Excel counterpart
    unmapped_pdf = models.JSONField(default=list)

    # Excel keys that had no PDF counterpart
    unmapped_excel = models.JSONField(default=list)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["user", "id"], name="carter_run_user_id_idx"),
        ]

    def __str__(self):
        return (
            f"CarterRun {self.id} "
            f"({self.source_file_a.original_name} vs {self.source_file_b.original_name})"
        )