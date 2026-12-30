from django.urls import path

from apps.control.audit import audit_export, audit_index


urlpatterns = [
    path("audit/", audit_index, name="console_audit"),
    path("audit/export/", audit_export, name="console_audit_export"),
]
