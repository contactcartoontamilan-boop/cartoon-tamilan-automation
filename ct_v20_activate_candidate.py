"""Switch the existing scheduler cron to a pinned, tested candidate.
Keep live Git files, credentials, data and queues in place. Cleanup preview only.
"""
import argparse
from contextlib import ExitStack
from datetime import datetime,timezone
import fcntl
import hashlib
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
COMMIT="3d7a0ce8e81aea9037f00ca3a17a5a995031a2f1"
REQUIRED=("syntax","resources","software_inventory","animated_news_smoke","tamil_news_rules","narrated_news_smoke","full_episode_repair","migration_candidate")
FLAGS={"ENABLE_AI_MEDIA_API":"false","CT_V15_AUTO_LOCAL_SCENES":"true",
       "CT_V15_RENDER_PROFILE":"fullhd_mastered","CT_V15_VISUAL_PROFILE":"editorial",
       "CT_V15_MOOD_AUDIO":"true","CT_V15_NEWS_MOTION":"true","CT_V15_TAMIL_NEWS":"true",
       "CT_V15_VERIFIED_CLEANUP":"true","CT_V15_VERIFIED_CLEANUP_APPLY":"false"}
MARKER="ct-v20-live-scheduler.py"

def sha(data):return hashlib.sha256(data).hexdigest()
def git(*args):return subprocess.check_output(["git","-C",str(LIVE),*args],timeout=90)
def cron():return subprocess.check_output(["crontab","-l"],text=True,timeout=15)
def active(text):return [x for x in text.splitlines() if x.strip() and not x.lstrip().startswith("#")]
def atomic(path,value):
    tmp=path.with_name(path.name+".tmp")
    tmp.write_text(value,encoding="utf-8")
    tmp.replace(path)

def rewrite(text,wrapper):
    lines=text.splitlines(keepends=True)
    matches=[i for i,l in enumerate(lines) if l.strip() and not l.lstrip().startswith("#") and "ct_v14_scheduler" in l]
    if len(matches)!=1:raise ValueError("Expected exactly one original scheduler entry")
    i=matches[0];line=lines[i]
    if not re.search(r"--poll-seconds(?:=|\s+)0(?:\s|['\"]|$)",line):
        raise ValueError("Existing scheduler is not an explicit one-shot invocation")
    if not re.match(r"^\s*(?:\S+\s+){5}",line):raise ValueError("Unsupported cron entry")
    # Only replace a literal Python script path, preserving shell, environment,
    # flock, arguments, timing and log redirection of the existing entry.
    pattern=r"(?<![\w./$-])(?:[A-Za-z0-9_./~-]*/)?ct_v14_scheduler\.py(?![\w./-])"
    if len(re.findall(pattern,line))!=1:raise ValueError("Unsupported scheduler command")
    if not re.search(r"(?:python(?:3(?:\.\d+)?)?)(?:['\"])?\s+['\"]?(?:[A-Za-z0-9_./~-]*/)?ct_v14_scheduler\.py",line):
        raise ValueError("Scheduler invocation does not match Python script")
    if not re.fullmatch(r"[A-Za-z0-9_./-]+",str(wrapper)):raise ValueError("Unsafe wrapper path")
    lines[i]=re.sub(pattern,str(wrapper),line)
    return "".join(lines)

def scheduler_running():
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit() or int(proc.name)==os.getpid():continue
        try:args=(proc/"cmdline").read_bytes().split(b"\0")
        except (OSError,PermissionError):continue
        if any(a.rsplit(b"/",1)[-1] in (b"ct_v14_scheduler.py",MARKER.encode()) for a in args):
            return True
    return False

def files(root):
    result={}
    for p in root.rglob("*"):
        if p.is_symlink():raise ValueError("Unexpected source symlink")
        if p.is_file():result[str(p.relative_to(root))]=sha(p.read_bytes())
    return result

def main():
    p=argparse.ArgumentParser();p.add_argument("--apply",action="store_true");a=p.parse_args()
    os.umask(0o077)
    with ExitStack() as locks:
        for name in ("supervisor.lock","master-setup.lock","auto-release.lock","deployment-prepare.lock","activation.lock"):
            handle=locks.enter_context((BASE/name).open("a"))
            try:fcntl.flock(handle,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:raise SystemExit("HOLD: another setup is active")
        before=cron()
        lines=active(before)
        if any(MARKER in l for l in lines):
            print("ALREADY_CONFIGURED; inspect activation-report.json");return
        if any("ct-media-cleanup.py" in l or "ct-news-cleanup.py" in l for l in lines):
            raise SystemExit("HOLD: legacy cleanup active")
        if sum("v20-supervisor.py" in l for l in lines)!=1:raise SystemExit("HOLD: supervisor count")
        disk=shutil.disk_usage(LIVE)
        if disk.free<8*1024**3 or disk.used/disk.total>=.75:raise SystemExit("HOLD: storage")
        patch=git("diff","--binary","HEAD")
        head=git("rev-parse","HEAD").decode().strip()
        chosen=None
        for manifest in sorted(BASE.glob("deployment-candidate-*/manifest.json"),key=lambda p:p.stat().st_mtime,reverse=True):
            q=json.loads(manifest.read_text())
            if q.get("commit")!=COMMIT or q.get("live_head")!=head or q.get("live_patch_sha256")!=sha(patch) or q.get("cron_sha256")!=sha(before.encode()):continue
            source=manifest.parent/"source"
            report=Path(q["validated_report"])
            if not report.resolve().is_relative_to(BASE.resolve()):continue
            r=json.loads(report.read_text())
            delta=report.parent/"candidate-merged.patch"
            if r.get("commit")!=COMMIT or r.get("youtube_cooldown_mock")!="pass" or not all(r.get("stages",{}).get(k,{}).get("status")=="pass" for k in REQUIRED):continue
            if sha(delta.read_bytes())!=q["candidate_patch_sha256"] or (report.parent/"local-changes.patch").read_bytes()!=patch:continue
            chosen=(source,delta,manifest);break
        if chosen is None:raise SystemExit("HOLD: no current audited deployment package")
        source,delta,manifest=chosen
        with tempfile.TemporaryDirectory(prefix="activation-check-",dir=BASE) as d:
            with subprocess.Popen(["git","-C",str(LIVE),"archive",COMMIT],stdout=subprocess.PIPE) as proc:
                subprocess.run(["tar","-xf","-","-C",d],stdin=proc.stdout,check=True,timeout=90)
                proc.stdout.close()
                if proc.wait()!=0:raise RuntimeError("Archive failed")
            if delta.stat().st_size:subprocess.run(["git","apply",str(delta)],cwd=d,check=True,timeout=60)
            if files(Path(d))!=files(source):raise SystemExit("HOLD: deployment source differs from tested archive")
        # Import and CLI smoke check, no publishing or account calls.
        env=dict(os.environ,**FLAGS,PYTHONDONTWRITEBYTECODE="1")
        subprocess.run([str(LIVE/".venv/bin/python"),str(source/"ct_v14_scheduler.py"),"--help"],
                       cwd=LIVE,env=env,check=True,timeout=60,stdout=subprocess.DEVNULL)
        wrapper=BASE/MARKER
        after=rewrite(before,wrapper)
        code="""import os,sys,runpy,fcntl
from pathlib import Path
LIVE=Path(%r)
SOURCE=Path(%r)
os.chdir(LIVE)
os.environ.update(%r)
sys.dont_write_bytecode=True
sys.path.insert(0,str(SOURCE))
with (Path.home()/"ct-ai/v15-master/live-scheduler.lock").open("a") as lock:
    try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BlockingIOError:raise SystemExit(0)
    runpy.run_path(str(SOURCE/"ct_v14_scheduler.py"),run_name="__main__")
"""%(str(LIVE),str(source),FLAGS)
        compile(code,str(wrapper),"exec")
        if not a.apply:
            print("ACTIVATION_PREVIEW_PASS; no changes");return
        if scheduler_running():raise SystemExit("HOLD: existing scheduler process running")
        if cron()!=before or git("diff","--binary","HEAD")!=patch or git("rev-parse","HEAD").decode().strip()!=head:
            raise SystemExit("HOLD: production changed during check")
        backup=BASE/("activation-cron-backup-"+datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")+".txt")
        with backup.open("x") as f:f.write(before)
        atomic(wrapper,code)
        subprocess.run(["crontab","-"],input=after,text=True,check=True,timeout=15)
        if cron()!=after:raise RuntimeError("Cron verification mismatch; backup preserved")
        result={"commit":COMMIT,"scheduler_configured":True,"first_live_run_verified":False,
                "verified_cleanup_mode":"preview","source":str(source),"manifest":str(manifest),
                "cron_backup":str(backup),"runtime_data_unchanged":True}
        atomic(BASE/"activation-report.json",json.dumps(result,indent=2)+"\n")
        print(json.dumps(result,indent=2))
        print("LIVE_SCHEDULER_CONFIGURED; first scheduled run not yet verified")
if __name__=="__main__":main()
