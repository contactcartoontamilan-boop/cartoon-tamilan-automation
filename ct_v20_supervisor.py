#!/usr/bin/env python3
"""Persistent candidate-update and health-report supervisor, not a live deployer.

Runs only CI-passed descendant commits from the project's trusted branch.
The existing scheduler, queues, credentials, and cleanup policy are untouched.
One cron entry; bounded, serialized setup attempts; no paid inference.
"""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from urllib.request import Request, urlopen

LIVE=Path.home()/"cartoon-tamilan-v14-social-test"
BASE=Path.home()/"ct-ai/v15-master"
REPO="contactcartoontamilan-boop/cartoon-tamilan-automation"
BRANCH="feature/v14-verified-media-lifecycle"
REF="refs/remotes/origin/"+BRANCH
BASELINE="3a4ec621a532bd0638a99f3a9edba817b17b54b2"
MARKER="# CartoonTamilan-V20-candidate-supervisor"

def utc():
    return datetime.now(timezone.utc).isoformat()

def save(path,data):
    tmp=path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    tmp.replace(path)

def read(path):
    try:
        value=json.loads(path.read_text())
        return value if isinstance(value,dict) else {}
    except (OSError,ValueError):
        return {}

def git(*args):
    env=dict(os.environ,GIT_TERMINAL_PROMPT="0")
    return subprocess.check_output(["git","-C",str(LIVE),*args],env=env,
        text=True,stderr=subprocess.DEVNULL,timeout=120).strip()

def busy(path):
    with path.open("a") as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            return False
        except BlockingIOError:
            return True

def ci_pass(sha):
    # Public repository API: no account token or private data is sent.
    url=f"https://api.github.com/repos/{REPO}/actions/workflows/v15-offline-quality.yml/runs?head_sha={sha}&event=push&per_page=10"
    req=Request(url,headers={"User-Agent":"CartoonTamilan-Release-Check","Accept":"application/vnd.github+json"})
    with urlopen(req,timeout=20) as response:
        data=json.loads(response.read(2*1024*1024))
    return any(r.get("head_sha")==sha and r.get("head_branch")==BRANCH
               and r.get("status")=="completed" and r.get("conclusion")=="success"
               for r in data.get("workflow_runs",[]))

def archive(sha,folder):
    # Checked ancestor and CI gate precede extraction. Do not archive .env or
    # runtime files; only Git-tracked source from the approved commit.
    with subprocess.Popen(["git","-C",str(LIVE),"archive",sha],stdout=subprocess.PIPE) as p:
        subprocess.run(["tar","-x","-C",str(folder)],stdin=p.stdout,check=True,timeout=120)
        p.stdout.close()
        if p.wait(timeout=30):raise RuntimeError("git archive failed")

def run_setup(source,sha,log):
    env=dict(os.environ,ENABLE_AI_MEDIA_API="false",DRY_RUN="true",
             HF_HUB_OFFLINE="1",TRANSFORMERS_OFFLINE="1")
    with log.open("wb") as out:
        p=subprocess.Popen(["nice","-n","15","bash",str(source/"ct_v15_master_setup.sh"),sha],
            cwd=source,env=env,stdout=out,stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,start_new_session=True)
        try:
            return p.wait(timeout=21600)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid,signal.SIGTERM)
            try:p.wait(timeout=30)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid,signal.SIGKILL);p.wait()
            return 124

def report_for(sha):
    candidates=[]
    for path in BASE.glob("auto-release-*/report.json"):
        q=read(path)
        if q.get("commit")==sha:candidates.append((path.stat().st_mtime,path,q))
    return max(candidates,key=lambda x:x[0])[1:] if candidates else (None,{})

def tick():
    with (BASE/"supervisor.lock").open("a") as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:return 75
        state=read(BASE/"supervisor-state.json")
        status={"checked_at":utc(),"production_activated":False,"paid_ai_api":False,
                "mode":"candidate_validation_and_read_only_health","status":"checking"}
        def emit(value,**kwargs):
            status.update(status=value,**kwargs)
            save(BASE/"supervisor-status.json",status)
            print(value,flush=True)
        try:
            if busy(BASE/"master-setup.lock") or busy(BASE/"auto-release.lock"):
                emit("existing_setup_busy");return 0
            remote=git("remote","get-url","origin")
            if remote not in (f"https://github.com/{REPO}",f"https://github.com/{REPO}.git",f"git@github.com:{REPO}.git"):
                raise ValueError("Unrecognized repository origin")
            git("fetch","--no-tags","origin",f"refs/heads/{BRANCH}:{REF}")
            sha=git("rev-parse",REF)
            if not re.fullmatch(r"[0-9a-f]{40}",sha):raise ValueError("Invalid commit")
            git("merge-base","--is-ancestor",BASELINE,sha)
            previous=state.get("last_ci_passed")
            if previous:git("merge-base","--is-ancestor",previous,sha)
            status["candidate_commit"]=sha
            if not ci_pass(sha):
                emit("waiting_for_ci");return 0
            state["last_ci_passed"]=sha
            save(BASE/"supervisor-state.json",state)
            disk=shutil.disk_usage(BASE)
            status["storage"]={"free_GiB":round(disk.free/1024**3,2),"used_percent":round(disk.used/disk.total*100,1)}
            if disk.free<8*1024**3 or disk.used/disk.total>=.75:
                emit("storage_hold");return 0
            with tempfile.TemporaryDirectory(prefix="supervisor-source-",dir=BASE) as d:
                source=Path(d)
                archive(sha,source)
                operations=subprocess.check_output([str(LIVE/".venv/bin/python"),
                    str(source/"ct_v15_control_plane.py"),"--root",str(LIVE)],cwd=source,timeout=90)
                save(BASE/"operations-report.json",json.loads(operations))
                path,release=report_for(sha)
                if release.get("ready_for_deployment_review") is True:
                    emit("candidate_validated",report=str(path),activation="not_performed")
                    return 0
                if state.get("last_attempt")==sha:
                    emit("candidate_hold",report=str(path) if path else None,
                         last_exit=state.get("last_exit"),reason="New revision or blocker resolution required; no repeated expensive rendering")
                    return 0
                # Mark the attempt before execution to avoid an endless retry
                # after interruption. Existing setup exit 75 is safe to retry.
                state.update(last_attempt=sha,last_exit=None)
                save(BASE/"supervisor-state.json",state)
                emit("candidate_setup_running")
                rc=run_setup(source,sha,BASE/"supervisor-setup.log")
                state["last_exit"]=rc
                if rc==75:state.pop("last_attempt",None)
                save(BASE/"supervisor-state.json",state)
                path,release=report_for(sha)
                emit("candidate_validated" if rc==0 and release.get("ready_for_deployment_review") is True
                     else "candidate_hold",last_exit=rc,report=str(path) if path else None,
                     stages={k:v.get("status") for k,v in release.get("stages",{}).items()},
                     legacy_cleanup_entries=release.get("legacy_cleanup_entries"),activation="not_performed")
                return 0
        except (OSError,ValueError,RuntimeError,subprocess.SubprocessError,KeyError) as exc:
            emit("supervisor_hold",error_type=type(exc).__name__)
            return 1

def install(remove=False):
    cron=subprocess.run(["crontab","-l"],capture_output=True,text=True,timeout=15)
    if cron.returncode not in (0,1) or (cron.returncode==1 and "no crontab" not in cron.stderr.lower()):
        raise RuntimeError("Cannot safely read current crontab")
    lines=[line for line in cron.stdout.splitlines() if not line.endswith(MARKER)]
    if not remove:
        command=shlex.join([str(LIVE/".venv/bin/python"),str(Path(__file__).resolve()),"--tick"])
        if "%" in command:raise ValueError("Unsupported cron path")
        lines.append("*/30 * * * * "+command+" >/dev/null 2>&1 "+MARKER)
    backup=BASE/("crontab-supervisor-before-"+datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")+".txt")
    backup.write_text(cron.stdout,encoding="utf-8")
    subprocess.run(["crontab","-"],input="\n".join(lines)+"\n",text=True,check=True,timeout=15)
    print("SUPERVISOR_REMOVED" if remove else "SUPERVISOR_INSTALLED",flush=True)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    group=p.add_mutually_exclusive_group(required=True)
    group.add_argument("--install",action="store_true")
    group.add_argument("--uninstall",action="store_true")
    group.add_argument("--tick",action="store_true")
    a=p.parse_args()
    os.umask(0o077);BASE.mkdir(parents=True,exist_ok=True)
    if a.install or a.uninstall:install(remove=a.uninstall);return 0
    return tick()

if __name__=="__main__":raise SystemExit(main())
