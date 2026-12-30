#!/bin/sh
set -eu

. /usr/local/lib/sspp/site-env.sh

scheme=http
port=$NGINX_HTTP_PORT
if [ "$ENABLE_HTTPS" = true ]; then
    scheme=https
    port=$NGINX_HTTPS_PORT
fi

status=$(curl --noproxy '*' --silent --show-error --insecure --max-time 3 \
    --output /dev/null --write-out '%{http_code}' --header "Host: $SITE_AUTHORITY" \
    --header 'X-Forwarded-Proto: https' \
    "$scheme://127.0.0.1:$port/healthz")
[ "$status" = 200 ]
