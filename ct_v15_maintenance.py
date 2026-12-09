"""Hourly account-verified media retention, called by the existing scheduler.
No independent publishing process. Never remove unverified or pending media.
"""
from datetime import datetime,timezone
import json
import os
from pathlib import Path
from collections import Counter
from contextlib import closing
import sqlite3

def verified_cleanup_due(schedule,state,outdir):
    from ct_v14_verified_cleanup import (Guard,Remote,EVIDENCE,story_cleanup,news_cleanup)
    from ct_v14_scheduler import SCHEDULE,STATE,_lock
    if Path(schedule).resolve()!=SCHEDULE.resolve() or Path(state).resolve()!=STATE.resolve() or Path(outdir).resolve()!=Path("output/v14/image_posts").resolve():
        return {"status":"held_custom_paths"}
    # A legacy local-only deletion worker would bypass online verification.
    import subprocess
    cron=subprocess.run(["crontab","-l"],capture_output=True,text=True,timeout=10)
    if cron.returncode not in (0,1):
        return {"status":"held_crontab_unreadable"}
    if any("ct-media-cleanup.py" in s or "ct-news-cleanup.py" in s for s in cron.stdout.splitlines() if not s.lstrip().startswith("#")):
        return {"status":"held_legacy_cleanup_cron"}
    stamp=Path("data/v15_verified_cleanup_last.json")
    with _lock(SCHEDULE,"verified_cleanup") as locked:
        if not locked:return {"status":"busy"}
        now=datetime.now(timezone.utc)
        try:
            last=datetime.fromisoformat(json.loads(stamp.read_text())["attempted_at"])
            if (now-last).total_seconds()<3600:return {"status":"hourly_wait"}
        except (OSError,ValueError,KeyError,TypeError):
            pass
        stamp.parent.mkdir(parents=True,exist_ok=True)
        tmp=stamp.with_suffix(".tmp")
        tmp.write_text(json.dumps({"attempted_at":now.isoformat()}))
        tmp.replace(stamp)
        counts=Counter()
        apply=os.getenv("CT_V15_VERIFIED_CLEANUP_APPLY","").lower()=="true"
        EVIDENCE.parent.mkdir(exist_ok=True)
        with closing(sqlite3.connect(EVIDENCE,timeout=10)) as db:
            guard=Guard(db,Remote(),counts)
            for worker in (story_cleanup,news_cleanup):
                try:worker(guard,apply)
                except Exception as exc:counts[worker.__name__+"_error_"+type(exc).__name__]+=1
        return {"status":"finished","mode":"apply" if apply else "preview",
                "files":counts["files"],"deleted":counts["files"] if apply else 0,
                "checks":dict(counts)}
