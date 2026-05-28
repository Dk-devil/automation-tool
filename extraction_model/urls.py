from django.urls import path

from . import views


urlpatterns = [
    path("", views.login, name="home"),
    path("signup/", views.signup, name="signup"),
    path("login/", views.login, name="login"),
    path("forgot-password/", views.forgot_password, name="forgot_password"),
    path("reset-password/<uidb64>/<token>/", views.reset_password, name="reset_password"),
    path("logout/", views.logout, name="logout"),
    path("dashboard/", views.dashboard, name="dashboard"),
    path("api/dashboard/jobs/", views.api_dashboard_jobs, name="api_dashboard_jobs"),
    path("jobs/<int:job_id>/", views.job_detail, name="job_detail"),
    path("api/jobs/<int:job_id>/files/<int:file_id>/extraction/", views.api_job_file_extraction, name="api_job_file_extraction"),
    path("api/jobs/<int:job_id>/files/<int:file_id>/qc-extraction.xlsx", views.qc_job_file_extraction_download, name="qc_job_file_extraction_download"),
    path("process-upload/", views.process_upload, name="process_upload"),
    path("compare/", views.compare_dashboard, name="compare_dashboard"),
    path("compare/process/", views.process_compare, name="process_compare"),
    path("compare/<int:run_id>/", views.compare_detail, name="compare_detail"),
    path("api/compare/<int:run_id>/pairs/", views.api_compare_pairs, name="api_compare_pairs"),
    path("admin-dashboard/", views.admin_dashboard, name="admin_dashboard"),
    path("admin-po-review/", views.admin_po_review, name="admin_po_review"),
    path("api/admin/users/", views.api_admin_users, name="api_admin_users"),
    path("api/admin/po-runs/", views.api_admin_po_runs, name="api_admin_po_runs"),
    path("api/admin/users/<int:user_id>/toggle/", views.api_admin_toggle_user, name="api_admin_toggle_user"),
    path("carter/",              views.carter_dashboard, name="carter_dashboard"),
    path("carter/process/",      views.carter_process,   name="carter_process"),
    path("carter/<int:run_id>/macro.xlsx", views.carter_macro_download, name="carter_macro_download"),
    path("carter/<int:run_id>/", views.carter_detail,    name="carter_detail"),
]
