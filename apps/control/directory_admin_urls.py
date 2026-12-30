from django.urls import path

from .directory_admin_views import directory_admin


urlpatterns = [path('roles/directory/', directory_admin, name='console_directory_roles')]
