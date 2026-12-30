from django.urls import path

from apps.password_manager.approvals import api_approvals


urlpatterns = [path('api/approvals', api_approvals, name='api_approvals')]
