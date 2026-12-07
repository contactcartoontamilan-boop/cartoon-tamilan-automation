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
    updated = original.splitlines()
    if MARKER not in updated:
        updated = [line for line in updated if not (
            (assignment := re.match(r"^\s*(?:export\s+)?(\w+)=", line)) and assignment[1] in FLAGS)]
        updated.extend([MARKER, *(f"{name}={value}" for name, value in FLAGS.items())])
    if not any(re.match(r"^\s*(?:export\s+)?CT_V14_NEWS_AUTOPUBLISH=", line) for line in updated):
        updated.append("CT_V14_NEWS_AUTOPUBLISH=true")
    if updated == original.splitlines():
        return
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False, encoding="utf-8") as file:
        file.write("\n".join(updated) + "\n")
        file.flush()
        os.fsync(file.fileno())
    Path(file.name).replace(path)


def install(root):
    configure_flags(root / ".env")
    # The original deployment workflow also calls this installer when a release is rolled forward.
    if not Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc").is_file():
        subprocess.run(["sudo", "-n", "apt-get", "update", "-qq"], check=True)
        subprocess.run(["sudo", "-n", "apt-get", "install", "-y", "--no-install-recommends",
                        "fonts-noto-cjk", "fonts-noto-core"], check=True)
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
