ARG PYTHON_IMAGE=python:3.12-slim-bookworm
ARG NGINX_IMAGE=nginx:1.30.7

FROM ${NGINX_IMAGE} AS proxy
COPY LICENSE /usr/share/licenses/self-service-password-platform/LICENSE
COPY run/nginx/nginx.conf /etc/nginx/nginx.conf
COPY run/nginx/conf.d/*.template /etc/nginx/site-templates/
COPY run/nginx/proxy.conf /etc/nginx/sspp-proxy.conf
COPY run/nginx/entrypoint.sh run/nginx/healthcheck.sh /usr/local/bin/
COPY run/site-env.sh /usr/local/lib/sspp/site-env.sh
COPY static/ /opt/project/static/
RUN chmod 755 /usr/local/bin/entrypoint.sh /usr/local/bin/healthcheck.sh \
    && chmod -R u=rwX,go=rX /opt/project/static
USER 101:101
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["nginx", "-g", "daemon off;"]
HEALTHCHECK --interval=15s --timeout=5s --start-period=15s CMD ["/usr/local/bin/healthcheck.sh"]

FROM ${PYTHON_IMAGE} AS app
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DJANGO_SETTINGS_MODULE=config.settings

WORKDIR /opt/project
COPY requirements.txt .
RUN python -m pip install --no-cache-dir -r requirements.txt \
    && groupadd --gid 10001 sspp \
    && useradd --uid 10001 --gid 10001 --no-create-home sspp \
    && install -d -m 0700 -o 10001 -g 10001 /var/lib/sspp

COPY LICENSE /usr/share/licenses/self-service-password-platform/LICENSE
COPY manage.py .
COPY apps/ apps/
COPY config/ config/
COPY conf/logging_config.yaml conf/config.yaml.example conf/config.en.yaml.example conf/config.schema.json conf/
COPY conf/schemas/ conf/schemas/
COPY plugins/ plugins/
COPY utils/ utils/
COPY templates/ templates/
COPY static/ static/
COPY run/gunicorn_conf.py run/healthcheck.py run/
COPY entrypoint.sh /usr/local/bin/
RUN chmod 755 /usr/local/bin/entrypoint.sh \
    && chmod -R u=rwX,go=rX /opt/project

USER 10001:10001
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["python", "-m", "gunicorn", "--config", "run/gunicorn_conf.py"]
HEALTHCHECK --interval=15s --timeout=5s --start-period=30s CMD ["python", "run/healthcheck.py"]
