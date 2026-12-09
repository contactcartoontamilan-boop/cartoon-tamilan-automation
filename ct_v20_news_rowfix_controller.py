"""Explicit one-time scoped hotfix for the real SQLite Row news regression.
No manual publishing, queue resets, or media deletion."""
import importlib.util
from contextlib import ExitStack
from datetime import datetime,timezone
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile

BASE=Path.home()/"ct-ai/v15-master"
OLD="7115b2af5bcdc73472c8a98f5a3495230dcc1b1b"
NEW="35ec6de0e04acb434a95d62f16055e6d215ae192"
FILE="ct_v14_news_publish.py"

def main():
    os.umask(0o077)
    spec=importlib.util.spec_from_file_location("controller",BASE/"production-controller.py")
    c=importlib.util.module_from_spec(spec);spec.loader.exec_module(c)
    with ExitStack() as stack:
        try:c.locks(stack,("activation.lock","production-controller.lock","live-scheduler.lock"))
        except BlockingIOError:raise SystemExit("HOLD: scheduler busy; no changes")
        a=c.read(c.ACT);old=c.release(a)
        if old==NEW or c.is_ancestor(NEW,old):
            print("NEWS_ROWFIX_ALREADY_ACTIVE");return
        if old!=OLD:raise SystemExit("HOLD: unexpected active revision")
        before=c.cron();c.validate_cron(before)
        if b"production-policy.json" not in c.WRAPPER.read_bytes():
            raise SystemExit("HOLD: stable controller not installed")
        if not c.ci_pass(NEW):raise SystemExit("HOLD: exact news fix CI not passed")
        source=c.source_of(a)
        if (source/FILE).read_bytes()!=c.git("show",OLD+":"+FILE):
            raise SystemExit("HOLD: unexpected live file changes")
        if any(p.is_symlink() for p in source.rglob("*")):raise SystemExit("HOLD: symlink")
        disk=shutil.disk_usage(BASE)
        if disk.free<8*1024**3 or disk.used/disk.total>=.75:raise SystemExit("HOLD: storage")
        dest=Path(tempfile.mkdtemp(prefix="news-rowfix-",dir=BASE))/"source"
        shutil.copytree(source,dest,ignore=shutil.ignore_patterns("__pycache__","*.pyc"))
        (dest/FILE).write_bytes(c.git("show",NEW+":"+FILE))
        compile((dest/FILE).read_bytes(),FILE,"exec")
        # Run the exact production caption function with SQLite Row input and
        # mocked media/publish adapters; no provider request or live DB changes.
        code=r'''
from unittest.mock import patch
from pathlib import Path
from tempfile import TemporaryDirectory
import sqlite3,json
import ct_v14_news_publish as n
from ct_v15_tamil_news import script
db=sqlite3.connect(":memory:")
db.row_factory=sqlite3.Row
row=db.execute("SELECT 'https://example.invalid/news' AS source_link,'youtube_short' AS platform,'Example Gets Tamil Dub' AS headline,'Example' AS source,'anime' AS category,'pending' AS prior_status").fetchone()
with TemporaryDirectory() as d:
    p=Path(d)/"bulletin.mp4";p.write_bytes(b"mock")
    p.with_name("media.json").write_text(json.dumps({"photo_credit":""}))
    with patch.object(n,"render_bulletin",return_value=p),patch.object(n,"publish_verified_video",return_value={"published":True,"remote_id":"abcdefghijk"}) as send:
        assert n._publish_one(row,Path(d),None)["published"]
        assert "தமிழ்" in send.call_args.args[0]["caption"]
print("ORACLE_SQLITE_ROW_REGRESSION_PASS")
'''
        env=dict(os.environ,DRY_RUN="true",ENABLE_AI_MEDIA_API="false",CT_V15_NEWS_MOTION="true",CT_V15_TAMIL_NEWS="true",PYTHONDONTWRITEBYTECODE="1")
        subprocess.run([sys.executable,"-c",code],cwd=dest,env=env,check=True,timeout=60)
        subprocess.run([sys.executable,str(dest/"ct_v14_scheduler.py"),"--help"],cwd=c.LIVE,env=env,check=True,timeout=60,stdout=subprocess.DEVNULL)
        if c.cron()!=before or c.read(c.ACT)!=a:raise SystemExit("HOLD: concurrent configuration change")
        (dest.parent/"previous-activation.json").write_bytes(c.ACT.read_bytes())
        (dest.parent/"previous-policy.json").write_bytes(c.POLICY.read_bytes())
        stamp=datetime.now(timezone.utc).isoformat()
        c.save(c.POLICY,{"commit":NEW,"activated_at":stamp,"cleanup_apply":False})
        c.save(c.ACT,dict(a,source=str(dest),integrated_release=NEW,integrated_at=stamp,first_live_run_verified=False,verified_cleanup_mode="preview"))
        print("NEWS_ROWFIX_LIVE; next existing scheduler run uses corrected code")
if __name__=="__main__":main()
