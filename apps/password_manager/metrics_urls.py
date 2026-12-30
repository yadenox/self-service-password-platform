from django.urls import path

from apps.password_manager.metrics import metrics_view


urlpatterns = [path("metrics", metrics_view, name="metrics")]
