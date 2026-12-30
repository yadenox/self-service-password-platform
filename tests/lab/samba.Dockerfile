ARG UBUNTU_IMAGE=ubuntu:24.04
ARG APP_IMAGE=sspp-app:samba-lab-deps
FROM ${APP_IMAGE} AS app
FROM ${UBUNTU_IMAGE}

RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        ca-certificates openssl python3-venv samba-ad-dc samba-ad-provision \
    && rm -rf /var/lib/apt/lists/*

RUN python3 -m venv --system-site-packages --without-pip /opt/sspp-tests
COPY --from=app /usr/local/lib/python3.12/site-packages/ /opt/sspp-tests/lib/python3.12/site-packages/

WORKDIR /workspace
ENV PATH="/opt/sspp-tests/bin:${PATH}" PYTHONDONTWRITEBYTECODE=1
CMD ["python", "-m", "django", "test", "tests.lab.samba_integration", "--settings=tests.settings", "--verbosity=2"]
