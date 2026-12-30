import http.client
import os
from urllib.parse import urlsplit


def main():
    origin = os.getenv("HOME_URL", "localhost")
    host = urlsplit(origin if "://" in origin else f"//{origin}").netloc
    scheme = "https" if os.getenv("ENABLE_HTTPS", "true") == "true" else "http"
    connection = http.client.HTTPConnection("127.0.0.1", int(os.getenv("DJANGO_PORT", "9000")), timeout=3)
    try:
        connection.request("GET", "/healthz", headers={"Host": host, "X-Forwarded-Proto": scheme})
        return 0 if connection.getresponse().status == 200 else 1
    except (OSError, http.client.HTTPException):
        return 1
    finally:
        connection.close()


if __name__ == "__main__":
    raise SystemExit(main())
