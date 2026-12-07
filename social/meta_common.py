import os
import re
import requests

GRAPH_VERSION = os.getenv("META_GRAPH_VERSION", "v26.0")
BASE = f"https://graph.facebook.com/{GRAPH_VERSION}"
TIMEOUT = 40


class MetaAPIError(RuntimeError):
    pass


def provider_diagnostic(message):
    """Return only public error codes and known categories from provider messages."""
    text = str(message)
    detail = {}
    for field, pattern in (
            ("http", r"HTTP[ =:]+(\d{3})"),
            ("code", r"(?:Meta API error |\bcode[=: ]+|\(#)(\d+)"),
            ("subcode", r"\berror_subcode[=: ]+(\d+)")):
        match = re.search(pattern, text, re.I)
        if match:
            detail[field] = int(match.group(1))
    terms = ("permission", "expired", "access token", "not ready", "not available",
             "aspect ratio", "duration", "download", "format", "rate limit", "size",
             "unsupported", "missing", "invalid parameter", "too many", "timed out",
             "processing", "upload session", "upload host", "offset", "file_size",
             "upload_phase", "video_state", "is_ai_generated", "title", "caption",
             "hashtag", "content-type", "timeout", "copyright")
    issues = [term for term in terms if term in text.lower()]
    if issues:
        detail["categories"] = issues
    return detail


def _check(response):
    try:
        payload = response.json()
    except ValueError:
        raise MetaAPIError(f"Meta returned non-JSON response: HTTP {response.status_code}")
    if not response.ok or "error" in payload:
        err = payload.get("error", {})
        message = err.get("message", response.text[:500])
        code = err.get("code", "unknown")
        subcode = err.get("error_subcode", 0)
        raise MetaAPIError(f"Meta API error {code}: {message} (HTTP {response.status_code}, error_subcode={subcode})")
    return payload


def graph_get(path, token, params=None):
    params = dict(params or {})
    params["access_token"] = token
    response = requests.get(f"{BASE}/{path.lstrip(chr(47))}", params=params, timeout=TIMEOUT)
    return _check(response)


def graph_post(path, token, data=None):
    data = dict(data or {})
    data["access_token"] = token
    response = requests.post(f"{BASE}/{path.lstrip(chr(47))}", data=data, timeout=TIMEOUT)
    return _check(response)


def required_env(*names):
    missing = [name for name in names if not os.getenv(name, "").strip()]
    if missing:
        raise MetaAPIError("Missing environment variables: " + ", ".join(missing))
