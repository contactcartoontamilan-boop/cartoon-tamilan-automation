"""Apply only the reviewed news rules/publisher hotfix to the active candidate.

Preserve the original candidate, cron, credentials, queue, and merged local fixes.
No manual upload, cleanup, or full rerender.
"""
import argparse
import ast
from contextlib import ExitStack
from datetime import datetime,timezone
import fcntl
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile

BASE=Path.home()/"ct-ai/v15-master"
LIVE=Path.home()/"cartoon-tamilan-v14-social-test"
OLD="3d7a0ce8e81aea9037f00ca3a17a5a995031a2f1"
NEW="b96bd5ecb4f73fcc701a95943de6757a426be0ee"
FILES=("ct_v15_tamil_news.py","ct_v14_news_publish.py")

def git(*args):
    return subprocess.check_output(["git","-C",str(LIVE),*args],timeout=60)

def atomic(path,data):
    fd,tmp=tempfile.mkstemp(prefix=path.name+".",dir=path.parent)
    try:
        with os.fdopen(fd,"wb") as f:
            f.write(data);f.flush();os.fsync(f.fileno())
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)

def main():
    os.umask(0o077)
    with ExitStack() as locks:
        for name in ("activation.lock","live-scheduler.lock"):
            h=locks.enter_context((BASE/name).open("a"))
            try:fcntl.flock(h,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:raise SystemExit("HOLD: live scheduler busy; no changes")
        report=BASE/"activation-report.json"
        prior=report.read_bytes()
        a=json.loads(prior)
        if a.get("news_hotfix_commit")==NEW:
            print("NEWS_HOTFIX_ALREADY_CONFIGURED");return
        if a.get("commit")!=OLD or a.get("scheduler_configured") is not True:
            raise SystemExit("HOLD: different production version")
        source=Path(a["source"]).resolve(strict=True)
        if not source.is_relative_to(BASE.resolve()) or source.name!="source":
            raise SystemExit("HOLD: unexpected active source")
        wrapper=BASE/"ct-v20-live-scheduler.py"
        previous=wrapper.read_bytes()
        assignment=("SOURCE=Path("+repr(str(source))+")").encode()
        if previous.count(assignment)!=1:raise SystemExit("HOLD: wrapper mismatch")
        cron=subprocess.check_output(["crontab","-l"],text=True,timeout=15)
        lines=[l for l in cron.splitlines() if l.strip() and not l.lstrip().startswith("#")]
        if sum(wrapper.name in l for l in lines)!=1 or any("ct-media-cleanup.py" in l or "ct-news-cleanup.py" in l for l in lines):
            raise SystemExit("HOLD: cron mismatch")
        for filename in FILES:
            if (source/filename).read_bytes()!=git("show",OLD+":"+filename):
                raise SystemExit("HOLD: unexpected local edit in "+filename)
        disk=shutil.disk_usage(BASE)
        if disk.free<8*1024**3 or disk.used/disk.total>=.75:raise SystemExit("HOLD: storage guard")
        # Validate the exact hotfix commit's successful offline workflow.
        import importlib.util
        spec=importlib.util.spec_from_file_location("installed_supervisor",BASE/"v20-supervisor.py")
        sup=importlib.util.module_from_spec(spec);spec.loader.exec_module(sup)
        if not sup.ci_pass(NEW):raise SystemExit("HOLD: hotfix CI has not passed")
        for p in source.rglob("*"):
            if p.is_symlink():raise SystemExit("HOLD: unexpected source symlink")
        dest=Path(tempfile.mkdtemp(prefix="news-hotfix-",dir=BASE))/"source"
        try:
            shutil.copytree(source,dest,ignore=shutil.ignore_patterns("__pycache__","*.pyc"))
            for filename in FILES:
                (dest/filename).write_bytes(git("show",NEW+":"+filename))
            for filename in FILES:compile((dest/filename).read_bytes(),filename,"exec")
            env=dict(os.environ,PYTHONDONTWRITEBYTECODE="1",DRY_RUN="true",ENABLE_AI_MEDIA_API="false")
            subprocess.run([sys.executable,str(dest/FILES[0])],cwd=dest,env=env,check=True,timeout=30)
            subprocess.run([sys.executable,str(dest/"ct_v14_scheduler.py"),"--help"],cwd=LIVE,env=env,check=True,timeout=60,stdout=subprocess.DEVNULL)
            # Check actual failed headlines without changing their durable state.
            sys.path.insert(0,str(dest))
            from ct_v15_tamil_news import script
            passed=held=0
            dbpath=LIVE/"data/v14_news.sqlite3"
            with sqlite3.connect(dbpath.resolve().as_uri()+"?mode=ro",uri=True,timeout=5) as db:
                db.row_factory=sqlite3.Row
                for row in db.execute("SELECT DISTINCT i.* FROM jobs j JOIN items i USING(source_link) WHERE j.status='preparation_failed' LIMIT 100"):
                    try:script(dict(row));passed+=1
                    except (ValueError,KeyError,TypeError):held+=1
            updated=previous.replace(assignment,("SOURCE=Path("+repr(str(dest))+")").encode(),1)
            compile(updated,str(wrapper),"exec")
            if wrapper.read_bytes()!=previous or report.read_bytes()!=prior or subprocess.check_output(["crontab","-l"],text=True,timeout=15)!=cron:
                raise RuntimeError("Live configuration changed during check")
            backup=dest.parent/"previous-wrapper.py";backup.write_bytes(previous)
            (dest.parent/"previous-activation.json").write_bytes(prior)
            a.update(source=str(dest),news_hotfix_commit=NEW,news_hotfix_at=datetime.now(timezone.utc).isoformat(),
                     first_live_run_verified=False,news_hotfix_supported_failed_headlines=passed,news_hotfix_held_headlines=held)
            atomic(wrapper,updated)
            try:atomic(report,(json.dumps(a,indent=2)+"\n").encode())
            except Exception:
                atomic(wrapper,previous);raise
        except Exception:
            # Retain the candidate for diagnostics; never delete live media.
            raise
        print(json.dumps({"status":"NEWS_HOTFIX_CONFIGURED","supported_failed_headlines":passed,"held_headlines":held,
                          "queue_changed":False,"uploads":0,"cleanup_mode":a.get("verified_cleanup_mode")}))
if __name__=="__main__":main()
