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
OLD="35ec6de0e04acb434a95d62f16055e6d215ae192"
NEW="c72ed61652543b5961255b11db650cee48965440"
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
            print("NEWS_RECEIPT_FIX_ALREADY_ACTIVE");return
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
        dest=Path(tempfile.mkdtemp(prefix="news-receiptfix-",dir=BASE))/"source"
        shutil.copytree(source,dest,ignore=shutil.ignore_patterns("__pycache__","*.pyc"))
        (dest/FILE).write_bytes(c.git("show",NEW+":"+FILE))
        compile((dest/FILE).read_bytes(),FILE,"exec")
        # Run the exact production caption function with SQLite Row input and
        # mocked media/publish adapters; no provider request or live DB changes.
        code=r'''
from unittest.mock import patch
from pathlib import Path
from tempfile import TemporaryDirectory
from datetime import datetime,timezone
import sqlite3,hashlib
import ct_v14_news_publish as n
with TemporaryDirectory() as d:
    root=Path(d)
    db=n._connect(root/"news.sqlite")
    link="https://example.invalid/news"
    now=datetime.now(timezone.utc);stamp=now.isoformat()
    db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?)",(link,"instagram_reel","pending",stamp,stamp,None,None))
    db.commit()
    row={"platform":"instagram_reel","source_link":link,"headline":"Example","prior_status":"pending"}
    journal=root/"journal.sqlite"
    with sqlite3.connect(journal) as j:
        j.execute("CREATE TABLE deliveries(platform,draft_id,story_url,status,remote_id)")
        draft=hashlib.sha256(("instagram_reel"+"\n"+link).encode()).hexdigest()[:24]
        j.execute("INSERT INTO deliveries VALUES (?,?,?,?,?)",("instagram_reel",draft,link,"published","12345"))
    with patch.object(n,"render_bulletin",side_effect=AssertionError("duplicate render")),patch.object(n,"publish_verified_video",side_effect=AssertionError("duplicate send")):
        assert n._deliver_job(db,row,now,root,journal)=="published"
    result={"published":True,"remote_id":"12345","news_media":{"format":"mock","photo_origin":"original_editorial_graphic","photo_host":None,"music_mood":"calm"}}
    with patch.object(n,"_publish_one",return_value=result):
        assert n._deliver_job(db,row,now,root,journal)=="published"
        assert db.execute("SELECT photo_host FROM post_media").fetchone()[0]==""
        db.execute("CREATE TRIGGER mock_failure BEFORE INSERT ON post_media BEGIN SELECT RAISE(ABORT,'mock'); END;")
        assert n._deliver_job(db,row,now,root,journal)=="published"
        assert tuple(db.execute("SELECT status,remote_id FROM jobs").fetchone())==("published","12345")
print("ORACLE_NEWS_RECEIPT_REGRESSION_PASS")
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
        print("NEWS_RECEIPT_FIX_LIVE; next existing scheduler run uses corrected code")
if __name__=="__main__":main()
