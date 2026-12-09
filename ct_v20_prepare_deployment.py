"""Prepare the previously tested candidate; never activate production here."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import fcntl
from datetime import datetime, timezone
from contextlib import ExitStack

COMMIT="3d7a0ce8e81aea9037f00ca3a17a5a995031a2f1"
BASE=Path.home()/"ct-ai/v15-master"
LIVE=Path.home()/"cartoon-tamilan-v14-social-test"
REQUIRED=("syntax","resources","software_inventory","animated_news_smoke","tamil_news_rules","narrated_news_smoke","full_episode_repair","migration_candidate")

def git(*args):
    return subprocess.check_output(["git","-C",str(LIVE),*args],timeout=60)

def digest(data):return hashlib.sha256(data).hexdigest()

def main():
    os.umask(0o077)
    with ExitStack() as stack:
        for name in ("supervisor.lock","master-setup.lock","auto-release.lock","deployment-prepare.lock"):
            lock=stack.enter_context((BASE/name).open("a"))
            try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:raise SystemExit("HOLD: existing setup or supervisor is busy")
        cron=subprocess.check_output(["crontab","-l"],text=True,timeout=15)
        active=[x for x in cron.splitlines() if x.strip() and not x.lstrip().startswith("#")]
        if any("ct-media-cleanup.py" in x or "ct-news-cleanup.py" in x for x in active):
            raise SystemExit("HOLD: legacy cleanup still active")
        sched=[x for x in active if "ct_v14_scheduler" in x]
        if len(sched)!=1:raise SystemExit("HOLD: expected exactly one scheduler cron")
        if sum("v20-supervisor.py" in x for x in active)!=1:
            raise SystemExit("HOLD: expected exactly one supervisor cron")
        oldpatch=git("diff","--binary","HEAD")
        report=None
        for p in sorted(BASE.glob("auto-release-*/report.json"),key=lambda p:p.stat().st_mtime,reverse=True):
            q=json.loads(p.read_text())
            if q.get("commit")!=COMMIT:continue
            if not all(q.get("stages",{}).get(n,{}).get("status")=="pass" for n in REQUIRED):continue
            if q.get("youtube_cooldown_mock")!="pass":continue
            if not (p.parent/"candidate-merged.patch").is_file():continue
            if (p.parent/"local-changes.patch").read_bytes()!=oldpatch:continue
            report=p;break
        if report is None:raise SystemExit("HOLD: no passing report matching current local changes")
        dest=Path(tempfile.mkdtemp(prefix="deployment-candidate-",dir=BASE))
        source=dest/"source";source.mkdir()
        with subprocess.Popen(["git","-C",str(LIVE),"archive",COMMIT],stdout=subprocess.PIPE) as p:
            subprocess.run(["tar","-xf","-","-C",str(source)],stdin=p.stdout,check=True,timeout=120)
            p.stdout.close()
            if p.wait()!=0:raise RuntimeError("Archive failed")
        patch=report.parent/"candidate-merged.patch"
        if patch.stat().st_size:
            subprocess.run(["git","apply","--check",str(patch)],cwd=source,check=True,timeout=60)
            subprocess.run(["git","apply",str(patch)],cwd=source,check=True,timeout=60)
        for p in source.rglob("*.py"):compile(p.read_bytes(),str(p),"exec")
        subprocess.run([sys.executable,str(source/"ct_v15_youtube_migration_check.py"),str(source/"ct_v14_video_publish.py")],cwd=source,check=True,timeout=60)
        if git("diff","--binary","HEAD")!=oldpatch or subprocess.check_output(["crontab","-l"],text=True,timeout=15)!=cron:
            raise SystemExit("HOLD: live configuration changed during staging")
        manifest={"mode":"deployment_package_only","commit":COMMIT,"created_at":datetime.now(timezone.utc).isoformat(),
            "source":str(source),"validated_report":str(report),"live_head":git("rev-parse","HEAD").decode().strip(),
            "live_patch_sha256":digest(oldpatch),"candidate_patch_sha256":digest(patch.read_bytes()),
            "cron_sha256":digest(cron.encode()),"legacy_cleanup_entries":0,"scheduler_entries":1,
            "production_activated":False,"verified_cleanup_activated":False,"deleted":0}
        (dest/"manifest.json").write_text(json.dumps(manifest,indent=2)+"\n")
        print(json.dumps(manifest,indent=2))
        print("DEPLOYMENT_PACKAGE_READY; live code and queues unchanged")
if __name__=="__main__":main()
