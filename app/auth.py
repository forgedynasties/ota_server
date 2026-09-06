import base64
import hashlib
import hmac
import secrets

from fastapi import HTTPException, Request

ADMIN_USERNAME = "admin"
ADMIN_PASSWORD = "admin123"

# Regenerated on every server start: restarting the server logs everyone out.
_SESSION_SECRET = secrets.token_bytes(32)
SESSION_COOKIE = "ota_session"


def make_session_token() -> str:
    return hmac.new(_SESSION_SECRET, ADMIN_USERNAME.encode(), hashlib.sha256).hexdigest()


def _session_valid(token: str) -> bool:
    return bool(token) and hmac.compare_digest(token, make_session_token())


def check_credentials(username: str, password: str) -> bool:
    return (secrets.compare_digest(username, ADMIN_USERNAME)
            and secrets.compare_digest(password, ADMIN_PASSWORD))


def _basic_auth_valid(header: str) -> bool:
    """Accept HTTP Basic auth so curl/scripts (e.g. ota-gen.py output) can hit
    the JSON API with -u admin:admin123 instead of a cookie."""
    if not header or not header.startswith("Basic "):
        return False
    try:
        decoded = base64.b64decode(header[6:]).decode()
        username, _, password = decoded.partition(":")
    except Exception:
        return False
    return check_credentials(username, password)


def require_admin(request: Request):
    if _session_valid(request.cookies.get(SESSION_COOKIE, "")):
        return
    if _basic_auth_valid(request.headers.get("Authorization", "")):
        return
    if request.headers.get("HX-Request"):
        # htmx partial request: tell htmx to do a full-page redirect to login
        raise HTTPException(status_code=401, headers={"HX-Redirect": "/admin/login"})
    if request.method == "GET":
        raise HTTPException(status_code=307, headers={"Location": "/admin/login"})
    raise HTTPException(status_code=401, detail="Not authenticated",
                        headers={"WWW-Authenticate": "Basic"})
