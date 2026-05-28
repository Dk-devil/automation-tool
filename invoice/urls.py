# invoice/urls.py
from django.contrib import admin
from django.urls import path, include
from django.conf import settings
from django.conf.urls.static import static
from extraction_model import views as extraction_views

urlpatterns = [
    path("admin/", admin.site.urls),
    path(
        "api/jobs/<int:job_id>/files/<int:file_id>/extraction/",
        extraction_views.api_job_file_extraction,
        name="api_job_file_extraction_direct",
    ),
    path("", include("extraction_model.urls")),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
