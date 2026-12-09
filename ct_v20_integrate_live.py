"""Deploy the reviewed analytics/recovery/audit bundle to the existing live scheduler.
Preserve all runtime data, merged local fixes, original cron, and rollback source.
The existing scheduler handles publishing. Cleanup remains preview-only.
"""
from contextlib import ExitStack
from datetime import datetime,timezone
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

BASE=Path.home()/"ct-ai/v15-master"
LIVE=Path.home()/"cartoon-tamilan-v14-social-test"
OLD="b96bd5ecb4f73fcc701a95943de6757a426be0ee"
NEW="b2aea9e7f092f5f07f594a8bd453ff000b83b16f"
MODIFIED=("ct_v14_news_publish.py","ct_v14_operations.py","ct_v15_control_plane.py","ct_v20_intelligence.py")
ADDED=("ct_v20_audience_collect.py","ct_v20_youtube_recovery.py","ct_v20_local_translation.py","ct_v20_live_audit.py")

def git(*args):
    return subprocess.check_output(["git","-C",str(LIVE),*args],timeout=90)

def atomic(path,data):
    fd,tmp=tempfile.mkstemp(prefix=path.name+".",dir=path.parent)
    try:
        with os.fdopen(fd,"wb") as f:
            f.write(data);f.flush();os.fsync(f.fileno())
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)

def cron():
    return subprocess.check_output(["crontab","-l"],text=True,timeout=15)

def main():
    os.umask(0o077)
    with ExitStack() as locks:
        for name in ("activation.lock","live-scheduler.lock"):
            h=locks.enter_context((BASE/name).open("a"))
            try:fcntl.flock(h,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:raise SystemExit("HOLD: scheduler busy; existing code unchanged")
        report=BASE/"activation-report.json"
        prior=report.read_bytes();a=json.loads(prior)
        if a.get("integrated_release")==NEW:
            print("LIVE_INTEGRATION_ALREADY_CONFIGURED");return
        if a.get("news_hotfix_commit")!=OLD or a.get("scheduler_configured") is not True:
            raise SystemExit("HOLD: expected active news hotfix")
        source=Path(a["source"]).resolve(strict=True)
        if not source.is_relative_to(BASE.resolve()) or source.name!="source":
            raise SystemExit("HOLD: unexpected active source")
        wrapper=BASE/"ct-v20-live-scheduler.py"
        previous=wrapper.read_bytes()
        assignment=("SOURCE=Path("+repr(str(source))+")").encode()
        entry=b'    runpy.run_path(str(SOURCE/"ct_v14_scheduler.py"),run_name="__main__")'
        if previous.count(assignment)!=1 or previous.count(entry)!=1:
            raise SystemExit("HOLD: existing scheduler wrapper differs")
        before=cron()
        active=[l for l in before.splitlines() if l.strip() and not l.lstrip().startswith("#")]
        if sum(wrapper.name in l for l in active)!=1 or any("ct-media-cleanup.py" in l or "ct-news-cleanup.py" in l for l in active):
            raise SystemExit("HOLD: scheduler or legacy cleanup configuration")
        for name in MODIFIED:
            if (source/name).read_bytes()!=git("show",OLD+":"+name):
                raise SystemExit("HOLD: unreviewed local modification: "+name)
        for name in ADDED:
            if (source/name).exists():raise SystemExit("HOLD: unexpected existing file: "+name)
        disk=shutil.disk_usage(BASE)
        if disk.free<8*1024**3 or disk.used/disk.total>=.75:
            raise SystemExit("HOLD: storage guard")
        spec=importlib.util.spec_from_file_location("installed_supervisor",BASE/"v20-supervisor.py")
        sup=importlib.util.module_from_spec(spec);spec.loader.exec_module(sup)
        if not sup.ci_pass(NEW):raise SystemExit("HOLD: exact integration source CI not passed")
        if any(p.is_symlink() for p in source.rglob("*")):raise SystemExit("HOLD: unexpected source symlink")
        dest=Path(tempfile.mkdtemp(prefix="integrated-live-",dir=BASE))/"source"
        shutil.copytree(source,dest,ignore=shutil.ignore_patterns("__pycache__","*.pyc"))
        for name in MODIFIED+ADDED:
            (dest/name).write_bytes(git("show",NEW+":"+name))
        for f in dest.rglob("*.py"):compile(f.read_bytes(),str(f),"exec")
        env=dict(os.environ,PYTHONDONTWRITEBYTECODE="1",DRY_RUN="true",ENABLE_AI_MEDIA_API="false")
        for name,args in (("ct_v15_tamil_news.py",[]),("ct_v20_youtube_recovery.py",["--self-test"]),
                          ("ct_v20_audience_collect.py",["--self-test"]),("ct_v20_local_translation.py",["--self-test"]),
                          ("ct_v15_youtube_migration_check.py",[str(dest/"ct_v14_video_publish.py")])):
            subprocess.run([sys.executable,str(dest/name),*args],cwd=dest,env=env,check=True,timeout=60)
        subprocess.run([sys.executable,str(dest/"ct_v14_scheduler.py"),"--help"],cwd=LIVE,env=env,check=True,timeout=60,stdout=subprocess.DEVNULL)
        stamp=datetime.now(timezone.utc).isoformat()
        hook="""    import ct_v14_scheduler as scheduler
    import ct_v20_live_audit as audit
    original=scheduler.process_due
    def observed(*args,**kwargs):
        try:
            result=original(*args,**kwargs)
        except Exception as exc:
            try:audit.failed(exc,%r,%r)
            except Exception:pass
            raise
        try:audit.record(result,%r,%r)
        except Exception as exc:print("LIVE_AUDIT_ERROR:",type(exc).__name__,flush=True)
        return result
    scheduler.process_due=observed
    raise SystemExit(scheduler.main())
"""%(NEW,stamp,NEW,stamp)
        updated=previous.replace(assignment,("SOURCE=Path("+repr(str(dest))+")").encode(),1).replace(entry,hook.encode().rstrip(b"\n"),1)
        compile(updated,str(wrapper),"exec")
        if wrapper.read_bytes()!=previous or report.read_bytes()!=prior or cron()!=before:
            raise SystemExit("HOLD: live configuration changed during staging")
        (dest.parent/"previous-wrapper.py").write_bytes(previous)
        (dest.parent/"previous-activation.json").write_bytes(prior)
        a.update(source=str(dest),integrated_release=NEW,integrated_at=stamp,
                 first_live_run_verified=False,verified_cleanup_mode="preview",
                 live_audit_report=str(BASE/"live-test-report.json"))
        atomic(wrapper,updated)
        try:atomic(report,(json.dumps(a,indent=2)+"\n").encode())
        except Exception:
            atomic(wrapper,previous);raise
        print(json.dumps({"status":"LIVE_INTEGRATION_CONFIGURED","commit":NEW,
                          "live_audit":"enabled_on_existing_cron","manual_uploads":0,
                          "queue_changed":False,"verified_cleanup_mode":"preview"}))
if __name__=="__main__":main()
