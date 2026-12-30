site_error() {
    printf '%s\n' "$1" >&2
    exit 1
}

validate_port() {
    case "$2" in
        ''|*[!0-9]*) site_error "$1 must be a valid port." ;;
    esac
    [ "$2" -ge "$3" ] && [ "$2" -le 65535 ] || site_error "$1 must be a valid port."
}

ENABLE_HTTPS=${ENABLE_HTTPS:-true}
case "$ENABLE_HTTPS" in
    true|false) ;;
    *) site_error "ENABLE_HTTPS must be true or false." ;;
esac
[ -n "${HOME_URL:-}" ] || site_error "HOME_URL must be set."

case "${HOME_URL:-}" in
    http://*) [ "$ENABLE_HTTPS" = false ] || site_error "HOME_URL must use HTTPS when ENABLE_HTTPS=true." ;;
    https://*) [ "$ENABLE_HTTPS" = true ] || site_error "HOME_URL must use HTTP when ENABLE_HTTPS=false." ;;
    *://*) site_error "HOME_URL must use HTTP or HTTPS." ;;
esac

SITE_AUTHORITY=${HOME_URL#*://}
SITE_AUTHORITY=${SITE_AUTHORITY%/}
printf '%s\n' "$SITE_AUTHORITY" | grep -Eq '^([A-Za-z0-9][A-Za-z0-9.-]*|\[[0-9A-Fa-f:.]+\])(:[0-9]+)?$' \
    || site_error "HOME_URL must contain a single host and an optional port."
case "$SITE_AUTHORITY" in
    *[[:space:]]*) site_error "HOME_URL must contain a single host and an optional port." ;;
esac
SITE_HOST=$(printf '%s\n' "$SITE_AUTHORITY" | sed -E 's/:[0-9]+$//')

DJANGO_PORT=${DJANGO_PORT:-9000}
NGINX_HTTP_PORT=${NGINX_HTTP_PORT:-8001}
NGINX_HTTPS_PORT=${NGINX_HTTPS_PORT:-8443}
validate_port DJANGO_PORT "$DJANGO_PORT" 1024
validate_port NGINX_HTTP_PORT "$NGINX_HTTP_PORT" 1024
if [ "$ENABLE_HTTPS" = true ]; then
    validate_port NGINX_HTTPS_PORT "$NGINX_HTTPS_PORT" 1024
    [ "$NGINX_HTTP_PORT" -ne "$NGINX_HTTPS_PORT" ] || site_error "Nginx HTTP and HTTPS ports must differ."
fi

[ "${PROXY_MODE:-direct}" = direct ] || site_error "Only direct proxy mode is supported."
[ "${APP_UPSTREAM_MODE:-compose}" = compose ] || site_error "Only the Compose upstream is supported."
APP_UPSTREAM="password-self-service:$DJANGO_PORT resolve"
APP_RESOLVER="resolver 127.0.0.11 valid=10s;"
export SITE_HOST SITE_AUTHORITY NGINX_HTTP_PORT NGINX_HTTPS_PORT
export APP_UPSTREAM APP_RESOLVER
