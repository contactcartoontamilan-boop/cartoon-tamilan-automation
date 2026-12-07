"""Validate replacement Google OAuth credentials and save them privately on Oracle."""
from getpass import getpass
import os
from pathlib import Path
import re
import shlex
import sys
from tempfile import NamedTemporaryFile

from ct_v14_video_publish import refresh_youtube_credentials

KEYS = ("YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN")
UPLOAD_SCOPES = {"https://www.googleapis.com/auth/" + scope for scope in
                 ("youtube", "youtube.upload", "youtube.force-ssl", "youtubepartner")}


def replace_credentials(path, values):
    if set(values) != set(KEYS) or any(not v or any(c in v for c in "\r\n\0") for v in values.values()):
        raise ValueError("Enter all three values as single lines")
    result = refresh_youtube_credentials(values)
    if result.get("scope") and UPLOAD_SCOPES.isdisjoint(result["scope"].split()):
        raise ValueError("This grant lacks the YouTube upload scope")
    lines = path.read_text(encoding="utf-8").splitlines()
    kept = []
    for line in lines:
        assignment = re.match(r"^\s*(?:export\s+)?(\w+)=", line)
        if not assignment or assignment[1] not in KEYS:
            kept.append(line)
    kept.extend(f"{name}={shlex.quote(values[name])}" for name in KEYS)
    with NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as temp:
        try:
            temp.write("\n".join(kept) + "\n")
            temp.flush()
            os.fsync(temp.fileno())
            os.replace(temp.name, path)
        finally:
            Path(temp.name).unlink(missing_ok=True)


if __name__ == "__main__":
    if not sys.stdin.isatty():
        raise SystemExit("Open this command in your interactive Oracle terminal")
    print("Use a fresh offline grant for the Cartoon Tamilan Official channel. Input is hidden.")
    try:
        replace_credentials(Path(__file__).resolve().with_name(".env"),
                            {name: getpass(name + ": ").strip() for name in KEYS})
    except (KeyError, OSError, ValueError, RuntimeError) as exc:
        raise SystemExit(str(exc))
    print("Google accepted the new refresh token. Saved for the next scheduler run.")
