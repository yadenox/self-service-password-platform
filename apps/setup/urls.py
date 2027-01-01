from django.urls import path

from utils.i18n.views import set_language

from . import views


urlpatterns = [
    path('', views.wizard, name='setup_wizard'),
    path('i18n/set-language/', set_language, name='set_language'),
    path('assets/setup.css', views.stylesheet, name='setup_stylesheet'),
    path('assets/setup.js', views.javascript, name='setup_javascript'),
]

handler400 = views.bad_request
handler404 = views.not_found
handler500 = views.unavailable
