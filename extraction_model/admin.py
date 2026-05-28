from django.contrib import admin

from .models import ComparisonRun, ExtractionPage, UploadJob, UploadedFile, UserProfile


@admin.register(UploadJob)
class UploadJobAdmin(admin.ModelAdmin):
    list_display = ("id", "user", "title", "created_at")
    search_fields = ("title", "user__username")
    list_filter = ("created_at",)


@admin.register(UploadedFile)
class UploadedFileAdmin(admin.ModelAdmin):
    list_display = ("id", "job", "original_name", "file_type", "uploaded_at")
    search_fields = ("original_name", "job__title")
    list_filter = ("file_type", "uploaded_at")


@admin.register(ExtractionPage)
class ExtractionPageAdmin(admin.ModelAdmin):
    list_display = ("id", "file", "page_number", "created_at")
    search_fields = ("file__original_name",)
    list_filter = ("created_at",)


@admin.register(UserProfile)
class UserProfileAdmin(admin.ModelAdmin):
    list_display = ("user", "is_active")
    search_fields = ("user__username", "user__email")


@admin.register(ComparisonRun)
class ComparisonRunAdmin(admin.ModelAdmin):
    list_display = ("id", "user", "source_file_a", "source_file_b", "created_at")
    search_fields = (
        "user__username",
        "source_file_a__original_name",
        "source_file_b__original_name",
    )
    list_filter = ("created_at",)
