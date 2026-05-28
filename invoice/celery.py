import os
from celery import Celery

print("Starting Celery configuration")

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "invoice.settings")

print("DJANGO_SETTINGS_MODULE set to:", os.environ.get("DJANGO_SETTINGS_MODULE"))

app = Celery("invoice")

print("Celery app created with name: invoice")

app.config_from_object("django.conf:settings", namespace="CELERY")

print("Celery config loaded from Django settings")

app.autodiscover_tasks()

print("Celery autodiscover_tasks completed")