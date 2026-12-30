#!/bin/sh
set -eu
umask 077

. /usr/local/lib/sspp/site-env.sh

template=site_http.conf.template
if [ "$ENABLE_HTTPS" = true ]; then
    CERT_FILE_NAME=${CERT_FILE_NAME:-server.crt}
    KEY_FILE_NAME=${KEY_FILE_NAME:-server.key}
    for filename in "$CERT_FILE_NAME" "$KEY_FILE_NAME"; do
        case "$filename" in
            .*|*[!a-zA-Z0-9_.-]*) site_error "TLS filenames must be simple basenames." ;;
        esac
        [ -f "/run/sspp/tls/$filename" ] && [ -r "/run/sspp/tls/$filename" ] \
            || site_error "The TLS certificate and key must be readable by the proxy user."
    done
    export CERT_FILE_NAME KEY_FILE_NAME
    template=site_https.conf.template
fi

envsubst '${SITE_HOST} ${SITE_AUTHORITY} ${APP_UPSTREAM} ${APP_RESOLVER} ${NGINX_HTTP_PORT} ${NGINX_HTTPS_PORT} ${CERT_FILE_NAME} ${KEY_FILE_NAME}' \
    < "/etc/nginx/site-templates/$template" > /tmp/sspp-site.conf
exec "$@"
