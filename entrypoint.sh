#!/bin/sh
set -eu

umask 077
if [ "${1:-} ${2:-} ${3:-}" = "python -m gunicorn" ]; then
    PROMETHEUS_MULTIPROC_DIR=$(mktemp -d /tmp/sspp-prometheus.XXXXXX)
    export PROMETHEUS_MULTIPROC_DIR
fi
exec "$@"
