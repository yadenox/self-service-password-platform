from django.urls import path

from apps.control import notice_views


urlpatterns = [
    path('notifications/', notice_views.notices, name='console_notices'),
    path('notifications/preview/', notice_views.preview, name='console_notice_preview'),
    path('notifications/test/prepare/', notice_views.prepare_test, name='console_notice_test_prepare'),
    path('notifications/test/send/', notice_views.test_send, name='console_notice_test'),
    path('notifications/deliveries/', notice_views.deliveries, name='console_notice_deliveries'),
    path('notifications/jobs/', notice_views.jobs, name='console_notice_jobs'),
    path('notifications/links/', notice_views.office_links, name='console_notice_links'),
    path('notifications/links/<int:link_id>/revoke/', notice_views.revoke_link, name='console_notice_revoke'),
]
