"""Pause exactly the legacy cleanup cron entries after a passing candidate audit.
Does not enable deletion, publish, edit queues, or deploy production code.
"""
import argparse
from datetime import datetime,timezone
import json
import os
from pathlib import Path
import re
import subprocess

NAMES=("ct-media-cleanup.py","ct-news-cleanup.py")
PREFIX="# CT paused legacy cleanup: "
def plan(text):
    lines=text.splitlines(keepends=True)
    found=[]
    for i,line in enumerate(lines):
        if not line.strip() or line.lstrip().startswith("#"):continue
        hits=[n for n in NAMES if n in line]
        if not hits:continue
        if len(hits)!=1 or not re.match(r"^\s*(?:\S+\s+){5}.+",line) or "=" in line.split()[0]:
            raise ValueError("Unrecognized cleanup entry; no changes")
        # Refuse combined commands that might also run a scheduler or publisher.
        if re.search(r"\b(?:ct_v14_scheduler|v20-supervisor|publish|systemctl|reboot)\b",line,re.I):
            raise ValueError("Combined cleanup entry; no changes")
        found.append((i,hits[0]))
    if not found:return text,0
    if sorted(name for _,name in found)!=sorted(NAMES):
        raise ValueError("Expected exactly one entry for each legacy cleanup")
    for i,_ in found:lines[i]=PREFIX+lines[i]
    return "".join(lines),len(found)

def cron():
    r=subprocess.run(["crontab","-l"],capture_output=True,text=True,timeout=15)
    if r.returncode!=0:raise RuntimeError("Cannot read current crontab")
    return r.stdout

def main():
    p=argparse.ArgumentParser();p.add_argument("--apply",action="store_true");a=p.parse_args()
    os.umask(0o077)
    base=Path.home()/"ct-ai/v15-master"
    expected="3d7a0ce8e81aea9037f00ca3a17a5a995031a2f1"
    reports=sorted(base.glob("auto-release-*/report.json"),key=lambda p:p.stat().st_mtime,reverse=True)
    required=("syntax","resources","software_inventory","animated_news_smoke","tamil_news_rules","narrated_news_smoke","full_episode_repair","migration_candidate")
    eligible=False
    for path in reports:
        try:q=json.loads(path.read_text())
        except (OSError,ValueError):continue
        if q.get("commit")!=expected:continue
        eligible=all(q.get("stages",{}).get(n,{}).get("status")=="pass" for n in required) and q.get("youtube_cooldown_mock")=="pass"
        break
    if not eligible:raise RuntimeError("Required candidate audit missing")
    before=cron();after,count=plan(before)
    if not a.apply or not count:
        print(json.dumps({"mode":"apply" if a.apply else "preview","legacy_entries_to_pause":count,"deleted":0}));return
    backup=base/("legacy-cron-backup-"+datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")+".txt")
    with backup.open("x") as f:f.write(before)
    if cron()!=before:raise RuntimeError("Crontab changed concurrently; retry later")
    subprocess.run(["crontab","-"],input=after,text=True,check=True,timeout=15)
    if cron()!=after:raise RuntimeError("Crontab verification mismatch; backup preserved")
    print(json.dumps({"mode":"apply","legacy_entries_paused":count,"backup":str(backup),"deleted":0,"production_activated":False,"verified_cleanup_activated":False}))
if __name__=="__main__":main()
