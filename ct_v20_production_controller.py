"""Persistent guarded production controller for the existing V20 scheduler.

One installation; existing cron remains the only publisher.
Only validated descendant releases may switch; no queue resets.
Cleanup is enabled only following a clean preview and a verified new receipt.
"""
import argparse
import ast
from contextlib import ExitStack
from datetime import datetime,timezone,timedelta
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile

BASE=Path.home()/"ct-ai/v15-master"
LIVE=Path.home()/"cartoon-tamilan-v14-social-test"
REF="refs/remotes/origin/feature/v14-verified-media-lifecycle"
MINIMUM="b2aea9e7f092f5f07f594a8bd453ff000b83b16f"
MARK="# CT-V20-production-controller"
WRAPPER=BASE/"ct-v20-live-scheduler.py"
ACT=BASE/"activation-report.json"
POLICY=BASE/"production-policy.json"
STATUS=BASE/"production-controller-status.json"
REQUIRED=("syntax","resources","software_inventory","animated_news_smoke","tamil_news_rules",
          "narrated_news_smoke","full_episode_repair","migration_candidate")
# Restrict automatic changes to the known project runtime. Workflow and installer
# changes can be candidate-tested but are not run by the live scheduler controller.
ALLOWED={"ct_v14_news_publish.py","ct_v14_operations.py","ct_v15_control_plane.py",
         "ct_v20_intelligence.py","ct_v20_audience_collect.py","ct_v20_youtube_recovery.py",
         "ct_v20_local_translation.py","ct_v20_live_audit.py","ct_v15_tamil_news.py",
         "ct_v14_hourly_media.py","ct_v15_auto_scenes.py","ct_v15_editorial.py",
         "ct_v15_visual.py","ct_v15_music_library.py","ct_v14_news_media.py",
         "ct_v15_news_motion.py","ct_v15_sound.py","ct_v22_official_visuals.py"}

def utc():return datetime.now(timezone.utc)
def read(p):
    try:
        q=json.loads(p.read_text())
        return q if isinstance(q,dict) else {}
    except (OSError,ValueError):return {}
def atomic(p,data):
    fd,tmp=tempfile.mkstemp(prefix=p.name+".",dir=p.parent)
    try:
        with os.fdopen(fd,"wb") as f:
            f.write(data);f.flush();os.fsync(f.fileno())
        os.replace(tmp,p)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)
def save(p,v):atomic(p,(json.dumps(v,ensure_ascii=False,indent=2)+"\n").encode())
def git(*a):
    return subprocess.check_output(["git","-C",str(LIVE),*a],timeout=90,
                                    env=dict(os.environ,GIT_TERMINAL_PROMPT="0"))
def cron():
    return subprocess.check_output(["crontab","-l"],text=True,timeout=15)
def active(c):return [l for l in c.splitlines() if l.strip() and not l.lstrip().startswith("#")]
def validate_cron(c):
    lines=active(c)
    if sum(WRAPPER.name in l for l in lines)!=1 or any("ct-media-cleanup.py" in l or "ct-news-cleanup.py" in l for l in lines):
        raise ValueError("Unexpected scheduler or legacy cleanup cron")
def locks(stack,names):
    for name in names:
        h=stack.enter_context((BASE/name).open("a"))
        fcntl.flock(h,fcntl.LOCK_EX|fcntl.LOCK_NB)
def source_of(a):
    p=Path(a["source"]).resolve(strict=True)
    if not p.is_relative_to(BASE.resolve()) or p.name!="source" or p.is_symlink():
        raise ValueError("Unexpected source")
    return p
def release(a):return a.get("integrated_release") or a.get("commit")
def stamp(a):return a.get("integrated_at") or a.get("news_hotfix_at")
def ci_pass(sha):
    spec=importlib.util.spec_from_file_location("existing_supervisor",BASE/"v20-supervisor.py")
    m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
    return m.ci_pass(sha)
def is_ancestor(a,b):
    return subprocess.run(["git","-C",str(LIVE),"merge-base","--is-ancestor",a,b],
                          timeout=30,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode==0
def candidate_report(sha):
    for p in sorted(BASE.glob("auto-release-*/report.json"),key=lambda x:x.stat().st_mtime,reverse=True):
        r=read(p)
        if r.get("commit")!=sha:continue
        if (r.get("ready_for_deployment_review") is True and r.get("youtube_cooldown_mock")=="pass"
             and r.get("legacy_cleanup_entries")==0 and all(r.get("stages",{}).get(k,{}).get("status")=="pass" for k in REQUIRED)):
            return p
    return None
def changed_runtime(old,new):
    result=[]
    raw=git("diff","--name-status","--no-renames",old,new).decode()
    for line in raw.splitlines():
        kind,name=line.split("\t",1)
        # Reject changes outside reviewed runtime and known candidate tooling.
        if name=="ctos/pipeline.py":
            # Explicitly reviewed optional renderer switch, not a directory-wide allowlist.
            # Future changes to this path still require explicit review.
            if (kind!="M" or
                git("rev-parse",old+":"+name).decode().strip()!="43e87846cb559d71f9c7727ba8cb2128e8429b57" or
                git("rev-parse",new+":"+name).decode().strip()!="f61011a9f6b0e3e52ed36bddcc75348ae38acb33"):
                raise ValueError("New ctos pipeline revision requires explicit review")
            result.append((kind,name))
        elif name in ALLOWED:
            if kind not in {"A","M"}:raise ValueError("Runtime deletion or rename")
            result.append((kind,name))
        elif name.startswith(".github/") or name.startswith("ct_v20_") and name.endswith(("_install.sh","_controller.py")) or name in {"ct_v15_master_setup.sh","ct_v20_integrate_live.py","ct_v21_creative_controller.py","ct_v22_live_controller.py","ct_v23_studio_verifier.py","ct_v30_studio_master.py"}:
            continue
        else:
            raise ValueError("New runtime path requires explicit review: "+name)
    return result
def cleanup_ready(a,report,evidence):
    if report.get("commit")!=release(a) or report.get("activated_at")!=stamp(a):
        return False
    if report.get("scheduler_result")!="returned" or not report.get("provider_verified_count",0):
        return False
    if evidence.get("commit")!=release(a) or evidence.get("activated_at")!=stamp(a):
        return False
    if evidence.get("status")!="finished" or evidence.get("mode")!="preview":return False
    checks=evidence.get("checks")
    if not isinstance(checks,dict) or not checks.get("verified_for_cleanup",0):return False
    if any(("error" in k or "busy" in k) and v for k,v in checks.items()):return False
    try:
        now=utc()
        return all(timedelta(0)<=now-datetime.fromisoformat(t)<timedelta(hours=24)
                   for t in (evidence["observed_at"],report["provider_checked_at"]))
    except (KeyError,ValueError,TypeError):return False

# Stable launcher reads one atomic source pointer. Flags come from the existing
# activated wrapper, and the cleanup gate is always fail closed.
def launcher(flags):
    return '''import os,sys,json,fcntl
from pathlib import Path
from datetime import datetime,timezone
BASE=Path(%r)
LIVE=Path(%r)
os.chdir(LIVE)
sys.dont_write_bytecode=True
with (BASE/"live-scheduler.lock").open("a") as lock:
    try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BlockingIOError:raise SystemExit(0)
    a=json.loads((BASE/"activation-report.json").read_text())
    SOURCE=Path(a["source"]).resolve(strict=True)
    if not SOURCE.is_relative_to(BASE.resolve()) or SOURCE.name!="source":raise SystemExit("Unsafe active source")
    commit=a["integrated_release"]
    since=a["integrated_at"]
    os.environ.update(%r)
    os.environ["CT_V15_VERIFIED_CLEANUP_APPLY"]="false"
    try:
        policy=json.loads((BASE/"production-policy.json").read_text())
        if policy.get("cleanup_apply") is True and policy.get("commit")==commit and policy.get("activated_at")==since:
            os.environ["CT_V15_VERIFIED_CLEANUP_APPLY"]="true"
    except (OSError,ValueError):pass
    sys.path.insert(0,str(SOURCE))
    import ct_v14_scheduler as scheduler
    import ct_v20_live_audit as audit
    original=scheduler.process_due
    def observed(*args,**kwargs):
        try:result=original(*args,**kwargs)
        except Exception as exc:
            try:audit.failed(exc,commit,since)
            except Exception:pass
            raise
        try:
            report=audit.record(result,commit,since)
            q=result.get("verified_cleanup",{})
            if q.get("status")=="finished" and q.get("mode")=="preview":
                audit.save(BASE/"cleanup-preview-evidence.json",dict(q,commit=commit,activated_at=since,observed_at=datetime.now(timezone.utc).isoformat()))
        except Exception as exc:print("LIVE_AUDIT_ERROR:",type(exc).__name__,flush=True)
        return result
    scheduler.process_due=observed
    raise SystemExit(scheduler.main())
'''%(str(BASE),str(LIVE),flags)

def current_flags(raw):
    tree=ast.parse(raw)
    values=[]
    for node in ast.walk(tree):
        if isinstance(node,ast.Call) and ast.unparse(node.func)=="os.environ.update" and len(node.args)==1:
            values.append(ast.literal_eval(node.args[0]))
    if len(values)!=1 or not isinstance(values[0],dict):raise ValueError("Cannot preserve scheduler flags")
    flags=values[0]
    if flags.get("ENABLE_AI_MEDIA_API")!="false" or flags.get("CT_V15_VERIFIED_CLEANUP")!="true":
        raise ValueError("Unexpected existing creative policy")
    flags["CT_V15_VERIFIED_CLEANUP_APPLY"]="false"
    return flags
def install():
    with ExitStack() as stack:
        locks(stack,("activation.lock","live-scheduler.lock","production-controller.lock"))
        a=read(ACT)
        if a.get("scheduler_configured") is not True or not a.get("integrated_release") or not a.get("integrated_at"):
            raise ValueError("Integrated release required")
        source_of(a)
        before=cron();validate_cron(before)
        path=Path(__file__).resolve()
        if not path.is_relative_to(BASE.resolve()):raise ValueError("Install stable controller under master directory")
        old=WRAPPER.read_bytes()
        if b'production-policy.json' not in old:
            new=launcher(current_flags(old))
            compile(new,str(WRAPPER),"exec")
            backup=Path(tempfile.mkdtemp(prefix="controller-backup-",dir=BASE))
            (backup/"wrapper.py").write_bytes(old)
            (backup/"crontab.txt").write_text(before)
            (backup/"activation.json").write_bytes(ACT.read_bytes())
            save(POLICY,{"commit":release(a),"activated_at":stamp(a),"cleanup_apply":False})
            atomic(WRAPPER,new.encode())
        line="*/15 * * * * "+shlex.join([sys.executable,str(path),"--tick"])+" >> "+shlex.quote(str(BASE/"production-controller.log"))+" 2>&1 "+MARK
        if "%" in line.replace("*/15",""):raise ValueError("Unsupported cron path")
        after="\n".join([l for l in before.splitlines() if not l.endswith(MARK)]+[line])+"\n"
        if cron()!=before:raise ValueError("Concurrent cron change")
        subprocess.run(["crontab","-"],input=after,text=True,check=True,timeout=15)
        print("PRODUCTION_CONTROLLER_INSTALLED; existing scheduler remains sole publisher",flush=True)

def stage(a,sha,report):
    old=release(a)
    original=source_of(a)
    # Match the exact local patch used during candidate tests.
    if (report.parent/"local-changes.patch").read_bytes()!=git("diff","--binary","HEAD"):
        raise ValueError("Local production patch changed after validation")
    changes=changed_runtime(old,sha)
    if not changes:return None
    for kind,name in changes:
        if kind=="M" and (original/name).read_bytes()!=git("show",old+":"+name):
            raise ValueError("Active file has merged/local changes; review required: "+name)
        if kind=="A" and (original/name).exists():raise ValueError("Active path collision")
    if any(p.is_symlink() for p in original.rglob("*")):raise ValueError("Unexpected source symlink")
    dest=Path(tempfile.mkdtemp(prefix="auto-live-",dir=BASE))/"source"
    shutil.copytree(original,dest,ignore=shutil.ignore_patterns("__pycache__","*.pyc"))
    for _,name in changes:(dest/name).write_bytes(git("show",sha+":"+name))
    for f in dest.rglob("*.py"):compile(f.read_bytes(),str(f),"exec")
    env=dict(os.environ,PYTHONDONTWRITEBYTECODE="1",DRY_RUN="true",ENABLE_AI_MEDIA_API="false")
    for file,args in (("ct_v15_tamil_news.py",[]),("ct_v20_youtube_recovery.py",["--self-test"]),
                      ("ct_v20_audience_collect.py",["--self-test"]),("ct_v20_local_translation.py",["--self-test"]),
                      ("ct_v15_youtube_migration_check.py",[str(dest/"ct_v14_video_publish.py")])):
        subprocess.run([sys.executable,str(dest/file),*args],cwd=dest,env=env,check=True,timeout=90)
    subprocess.run([sys.executable,str(dest/"ct_v14_scheduler.py"),"--help"],cwd=LIVE,env=env,
                   check=True,timeout=60,stdout=subprocess.DEVNULL)
    return dest
def tick():
    status={"checked_at":utc().isoformat(),"manual_uploads":0,"paid_ai_api":False}
    def done(s,**kw):
        status.update(status=s,**kw);save(STATUS,status);print(s,flush=True)
    with ExitStack() as stack:
        try:locks(stack,("activation.lock","production-controller.lock","live-scheduler.lock"))
        except BlockingIOError:return 75
        try:
            before=cron();validate_cron(before)
            a=read(ACT);old=release(a);source_of(a)
            audit=read(BASE/"live-test-report.json")
            policy=read(POLICY)
            ready=cleanup_ready(a,audit,read(BASE/"cleanup-preview-evidence.json"))
            if ready and not policy.get("cleanup_apply"):
                save(POLICY,{"commit":old,"activated_at":stamp(a),"cleanup_apply":True,"approved_at":utc().isoformat()})
            status["active_commit"]=old
            status["cleanup_apply"]=bool(read(POLICY).get("cleanup_apply"))
            status["provider_verified_count"]=audit.get("provider_verified_count")
            disk=shutil.disk_usage(BASE)
            if disk.free<8*1024**3 or disk.used/disk.total>=.75:
                done("storage_hold");return 0
            sha=git("rev-parse",REF).decode().strip()
            if sha==old or not is_ancestor(MINIMUM,sha) or not is_ancestor(old,sha):
                done("active_release_retained");return 0
            # Never replace a release until a successful scheduled return is observed.
            if audit.get("commit")!=old or audit.get("activated_at")!=stamp(a) or audit.get("scheduler_result")!="returned":
                done("awaiting_live_run_evidence",candidate=sha);return 0
            report=candidate_report(sha)
            if not report or not ci_pass(sha):
                done("awaiting_candidate_validation",candidate=sha);return 0
            dest=stage(a,sha,report)
            if dest is None:
                done("no_live_runtime_changes",candidate=sha);return 0
            if cron()!=before or read(ACT)!=a:raise ValueError("Live configuration changed")
            (dest.parent/"previous-activation.json").write_bytes(ACT.read_bytes())
            # A new release always re-enters preview mode.
            next_a=dict(a,source=str(dest),integrated_release=sha,integrated_at=utc().isoformat(),
                        first_live_run_verified=False,verified_cleanup_mode="preview")
            save(POLICY,{"commit":sha,"activated_at":stamp(next_a),"cleanup_apply":False})
            save(ACT,next_a)
            done("live_candidate_switched",active_commit=sha,cleanup_apply=False,first_live_run_verified=False)
            return 0
        except Exception as exc:
            done("hold",error_type=type(exc).__name__)
            return 1
def main():
    os.umask(0o077)
    p=argparse.ArgumentParser();g=p.add_mutually_exclusive_group(required=True)
    g.add_argument("--install",action="store_true");g.add_argument("--tick",action="store_true")
    a=p.parse_args()
    if a.install:install();return 0
    return tick()
if __name__=="__main__":raise SystemExit(main())
