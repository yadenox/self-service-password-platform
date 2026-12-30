from django.urls import path

from apps.password_manager.contacts import contacts_page


urlpatterns = [
    path('security/contacts', contacts_page, name='personal_recovery_contacts'),
]
