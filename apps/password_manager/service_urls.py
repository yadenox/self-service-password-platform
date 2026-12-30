from django.urls import path

from apps.password_manager.service import service_center


urlpatterns = [path('serviceCenter', service_center, name='serviceCenter')]
