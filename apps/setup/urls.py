from django.urls import path

from . import views


urlpatterns = [
    path('', views.wizard, name='setup_wizard'),
    path('assets/setup.css', views.stylesheet, name='setup_stylesheet'),
    path('assets/setup.js', views.javascript, name='setup_javascript'),
]

handler400 = views.bad_request
handler404 = views.not_found
handler500 = views.unavailable
