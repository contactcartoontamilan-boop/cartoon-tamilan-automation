"""Enable CartoonTamilan's hourly feeds and three daily episode releases on Oracle."""
import os
import re
import shlex
import subprocess
import tempfile
from pathlib import Path

FLAGS = {
    "CT_V14_AUTO_SCHEDULE_QUEUE": "true",
    "CT_V14_LIVE_PUBLISH": "YES_I_APPROVE_V14",
    "DRY_RUN": "false",
    "CT_V14_ENABLE_INSTAGRAM": "true",
    "CT_V14_ENABLE_FACEBOOK": "true",
    "CT_V14_ENABLE_INSTAGRAM_REELS": "true",
    "CT_V14_ENABLE_FACEBOOK_REELS": "true",
    "CT_V14_ENABLE_YOUTUBE_SHORTS": "true",
    "CT_V14_ENABLE_YOUTUBE_LONG_VIDEO": "true",
    "CT_V14_HOURLY_MEDIA_ENABLED": "true",
    "CT_V14_LOCAL_VIDEO_ENABLED": "true",
    "CT_V14_LOCAL_VOICE_ENABLED": "true",
    "ENABLE_AI_MEDIA_API": "false",
}
MARKER = "# V14 hourly feeds and daily episodes configured"


def configure_flags(path):
    original = path.read_text(encoding="utf-8")
    if MARKER in original.splitlines():
        return  # Preserve later operator changes on subsequent deployments.
    updated = []
    for line in original.splitlines():
        assignment = re.match(r"^\s*(?:export\s+)?(\w+)=", line)
        if not assignment or assignment[1] not in FLAGS:
            updated.append(line)
    updated.extend([MARKER, *(f"{name}={value}" for name, value in FLAGS.items())])
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False, encoding="utf-8") as file:
        file.write("\n".join(updated) + "\n")
        file.flush()
        os.fsync(file.fileno())
    Path(file.name).replace(path)


def install(root):
    configure_flags(root / ".env")
    (root / "logs").mkdir(exist_ok=True)
    current = subprocess.run(["crontab", "-l"], capture_output=True, text=True)
    if current.returncode and "no crontab" not in current.stderr.lower():
        raise RuntimeError("Could not read the Ubuntu user's existing crontab")
    line = (f"* * * * * cd {shlex.quote(str(root))} && set -a && . ./.env && set +a && "
            ".venv/bin/python ct_v14_scheduler.py --poll-seconds 0 >> logs/v14_scheduler.log 2>&1")
    entries = current.stdout.splitlines()
    ours = [entry for entry in entries if not entry.lstrip().startswith("#")
            and str(root) in entry and "ct_v14_scheduler.py" in entry]
    if ours != [line]:
        keep = [entry for entry in entries if entry not in ours]
        subprocess.run(["crontab", "-"], input="\n".join([*keep, line]) + "\n",
                       text=True, check=True)
    print("Oracle hourly feed and daily episode cron installed")


if __name__ == "__main__":
    install(Path(__file__).resolve().parent)
