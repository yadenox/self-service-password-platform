import os

bind = f"{os.getenv('DJANGO_BIND', '0.0.0.0')}:{os.getenv('DJANGO_PORT', '9000')}"
wsgi_app = "config.wsgi:application"
worker_class = "gthread"
workers = int(os.getenv("GUNICORN_WORKERS", "1"))
threads = int(os.getenv("GUNICORN_THREADS", "2"))
timeout = int(os.getenv("GUNICORN_TIMEOUT", "120"))
graceful_timeout = int(os.getenv("GRACEFUL_TIMEOUT", "30"))
keepalive = int(os.getenv("GUNICORN_KEEPALIVE", "65"))
max_requests = int(os.getenv("GUNICORN_MAX_REQUESTS", "0"))
max_requests_jitter = int(os.getenv("GUNICORN_MAX_REQUESTS_JITTER", "0"))
reload = os.getenv("APP_ENV") == "dev" and os.getenv("GUNICORN_RELOAD", "false").lower() == "true"
preload_app = not reload

# Django handles the proxy scheme when deployment configuration explicitly trusts it.
forwarded_allow_ips = ""
secure_scheme_headers = {}
control_socket_disable = True
accesslog = "-"
access_log_format = '%(h)s %(t)s "%(m)s %(U)s" %(s)s %(B)s %(D)s'
errorlog = "-"
loglevel = os.getenv("GUNICORN_LOG_LEVEL", "info")


def on_starting(server):
    from django.conf import settings

    backend = settings.CACHES["default"]["BACKEND"]
    if backend == "django.core.cache.backends.locmem.LocMemCache" and server.cfg.workers != 1:
        raise RuntimeError("The memory cache requires exactly one Gunicorn worker.")
