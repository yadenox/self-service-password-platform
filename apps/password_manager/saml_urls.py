from django.urls import path

from . import saml


urlpatterns = [
    path('<slug:realm>/acs', saml.assertion_consumer, name='saml_acs'),
    path('<slug:realm>/metadata', saml.metadata, name='saml_metadata'),
    path('complete', saml.complete, name='saml_complete'),
]
