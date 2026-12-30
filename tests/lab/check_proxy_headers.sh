#!/bin/sh
# Run inside the isolated proxy image, after its entrypoint rendered the site.
set -eu
sed -i 's/server password-self-service:[0-9]* resolve;/server 127.0.0.1:19000;/' /tmp/sspp-site.conf
cat >> /tmp/sspp-site.conf <<'EOF'
server {
    listen 127.0.0.1:19000;
    add_header X-Powered-By "fixture/1.2";
    add_header X-App-Version "1.2";
    add_header X-Runtime-Version "1.2";
    add_header X-Version "1.2";
    location = /unavailable { return 503; }
    location / { return 200 "fixture"; }
}
EOF
nginx -t
nginx
trap 'nginx -s quit' EXIT
check_response() {
    status=$(curl -ksS --noproxy '*' --max-time 5 -D /tmp/headers -o /tmp/body -w '%{http_code}' \
        -H 'Host: pwd.example.test' "$origin$1")
    test "$status" = "$2"
    if grep -Eiq '^(Server:.*[0-9]+\.[0-9]+|X-(Powered-By|Version|App-Version|Runtime-Version):)' /tmp/headers ||
       grep -Eiq 'nginx/[0-9]' /tmp/body; then
        echo "Unexpected software version on $1" >&2
        exit 1
    fi
}
origin=http://127.0.0.1:8088
if [ "$ENABLE_HTTPS" = true ]; then
    check_response /healthz 308
    origin=https://127.0.0.1:8444
fi
check_response /healthz 200
grep -q fixture /tmp/body
check_response /static/js/app.js 200
check_response /static/missing 404
check_response /unavailable 503
