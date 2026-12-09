#!/usr/bin/env python3
"""Single local release run: resume only unfinished work and stage migration.
No production publishing, cron mutation, queue edits, paid APIs or blind deployment.
"""
import argparse
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--live",type=Path,required=True)
    p.add_argument("--commit",required=True)
    a=p.parse_args()
    live=a.live.resolve(strict=True)
    src=Path(__file__).resolve().parent
    root=Path.home()/"ct-ai/v15-master"
    root.mkdir(parents=True,exist_ok=True)
    os.umask(0o077)
    lock=(root/"auto-release.lock").open("a")
    try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BlockingIOError:
        print("RELEASE_ALREADY_RUNNING",flush=True);return 75
    out=Path(tempfile.mkdtemp(prefix="auto-release-",dir=root))
    report={"mode":"isolated_release","activated":False,"published":False,"deleted":False,
            "commit":a.commit,"stages":{}}
    def save():
        tmp=out/"report.tmp"
        tmp.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n")
        tmp.replace(out/"report.json")
    def stage(name,fn):
        try:report["stages"][name]={"status":"pass","detail":fn()}
        except Exception as e:report["stages"][name]={"status":"hold","error_type":type(e).__name__}
        save()
        print(name+": "+report["stages"][name]["status"].upper(),flush=True)
    def command(cmd,log,timeout=180,cwd=src,env=None):
        with (out/log).open("wb") as f:
            r=subprocess.run([str(x) for x in cmd],cwd=cwd,env=env,stdout=f,stderr=subprocess.STDOUT,timeout=timeout)
        if r.returncode:raise RuntimeError("Stage failed; see private stage log")
    print("RELEASE_REPORT:",out/"report.json",flush=True)
    def syntax():
        n=0
        for f in src.rglob("*.py"):
            if any(x.startswith(".") for x in f.relative_to(src).parts):continue
            compile(f.read_bytes(),str(f),"exec");n+=1
        return n
    stage("syntax",syntax)
    def resources():
        from ct_v15_auto_scenes import disk_guard
        disk_guard(root)
        d=shutil.disk_usage(root)
        return {"free_GiB":round(d.free/1024**3,2),"used_pct":round(d.used/d.total*100,1)}
    stage("resources",resources)
    def inventory():
        return {"python_packages":{n:importlib.util.find_spec(n) is not None for n in
                    ("PIL","numpy","moviepy","onnxruntime","torch","cv2","realesrgan","gfpgan")},
                "executables":{n:bool(shutil.which(n)) for n in ("ffmpeg","ffprobe","blender","node","fc-query")},
                "note":"Detection only; no claim of compatibility or integration."}
    stage("software_inventory",inventory)
    def news():
        from ct_v14_news_media import render_bulletin
        item={"headline":"Cinematic animation editorial smoke test",
              "source":"Local test","source_link":"https://example.invalid/local-test",
              "category":"animation","studio_video":False,
              "published_at":"2026-01-01T00:00:00+00:00","photo_candidates":[]}
        # Intentionally no news network or permission claims during the test.
        env=os.environ
        for name in ("CT_V15_NEWS_MOTION","CT_V15_VISUAL_PROFILE"):
            if env.get(name)!={"CT_V15_NEWS_MOTION":"true","CT_V15_VISUAL_PROFILE":"editorial"}[name]:
                raise ValueError("Missing release environment")
        with tempfile.TemporaryDirectory(dir=out) as d:
            movie=render_bulletin(item,Path(d))
            q=json.loads((movie.parent/"media.json").read_text())
            if q.get("slide_count")!=4 or q.get("licensed_photo_count")!=0 or not q.get("motion_text"):
                raise ValueError("News smoke failed")
            return {"slides":4,"licensed_images":0,"motion_text":True,"synthetic_test":True}
    # Disable permission libraries during this synthetic smoke test.
    os.environ.update(CT_V15_NEWS_MOTION="true",CT_V15_VISUAL_PROFILE="editorial",
        CT_V15_NEWS_PHOTO_RIGHTS=str(out/"empty-rights.json"),
        CT_V15_MUSIC_LIBRARY=str(out/"empty-music"),ENABLE_AI_MEDIA_API="false",
        HF_HUB_OFFLINE="1",TRANSFORMERS_OFFLINE="1",DRY_RUN="true",CT_V15_TAMIL_NEWS="false")
    stage("animated_news_smoke",news)
    def tamil_news_rules():
        command([sys.executable,src/"ct_v15_tamil_news.py"],"tamil-news-rules.log",30)
        return {"scope":"supported headline patterns only; no general translation or voice approval"}
    stage("tamil_news_rules",tamil_news_rules)
    def narrated_news():
        # Fresh process: module-level profile flags are read at import time.
        env=os.environ.copy()
        env.update(CT_V15_TAMIL_NEWS="true",CT_V14_REEL_VOICE="indic_tiny",
            CT_V15_AUTO_LOCAL_SCENES="true",CT_TAMIL_VOICE_SPEED="1.3")
        code="""import json, sys
from pathlib import Path
from ct_v15_master_pilot import tamil_model
import os
os.environ["CT_TAMIL_MODEL_DIR"]=str(tamil_model(Path(sys.argv[1])))
from ct_v14_news_media import render_bulletin, bulletin_text
item={"headline":"Example Anime Premieres on December 27, 2026, Will Stream on Example Service",
      "source":"Synthetic test","source_link":"https://example.invalid/narrated-test",
      "category":"anime","studio_video":False,
      "published_at":"2026-01-01T00:00:00+00:00","photo_candidates":[]}
movie=render_bulletin(item,Path(sys.argv[2]))
q=json.loads((movie.parent/"media.json").read_text())
assert q["audio"]=="tamil_narration_with_music" and q["slide_count"]==4
assert q["licensed_photo_count"]==0 and len(q["narration_boundaries"])==5
assert "27 டிசம்பர் 2026" in bulletin_text(item)[2]
print("NARRATED_NEWS_TECHNICAL_SMOKE_PASS")
"""
        command([sys.executable,"-c",code,live,out/"narrated-news"],"narrated-news.log",900,env=env)
        return {"synthetic_test":True,"scope":"render, voice track, dates, metadata; not pronunciation or factual approval"}
    if report["stages"]["resources"]["status"]=="pass":
        stage("narrated_news_smoke",narrated_news)
    else:
        report["stages"]["narrated_news_smoke"]={"status":"hold","detail":"storage guard"}
        save()

    def repair():
        files=sorted((root/"runs").glob("*/report.json"),reverse=True)
        if not files:raise ValueError("Missing previous pilot")
        q=json.loads(files[0].read_text())
        gate=q.get("stages",{}).get("full_episode_qa",{}).get("result",{})
        if gate.get("technical_gate")!="pass":
            command([sys.executable,src/"ct_v15_repair_full.py","--run",files[0].parent],
                    "full-repair.log",5400)
        q=json.loads(files[0].read_text())
        if q.get("technical_holds")!=[]:raise ValueError("Pilot holds remain")
        return {"report":str(files[0]),"existing_narration_reused":True}
    if report["stages"]["resources"]["status"]=="pass":
        stage("full_episode_repair",repair)
    else:
        report["stages"]["full_episode_repair"]={"status":"hold","detail":"storage guard"}
        save()
    def migration():
        allowed={"ct_v14_news_media.py","ct_v14_scheduler.py","ct_v14_video_publish.py"}
        modified=set(subprocess.check_output(["git","-C",str(live),"diff","HEAD","--name-only"],text=True,timeout=15).splitlines())
        if not modified.issubset(allowed):raise ValueError("Unexpected local changes")
        patch=out/"local-changes.patch"
        patch.write_bytes(subprocess.check_output(["git","-C",str(live),"diff","--binary","HEAD"],timeout=30))
        # Record legacy cleanup even if patch validation later fails.
        cron=subprocess.run(["crontab","-l"],capture_output=True,text=True,timeout=10)
        if cron.returncode not in (0,1) or (cron.returncode==1 and "no crontab" not in cron.stderr.lower()):
            raise RuntimeError("Cannot read cron")
        entries=sum("ct-media-cleanup.py" in x or "ct-news-cleanup.py" in x for x in cron.stdout.splitlines() if not x.lstrip().startswith("#"))
        report["legacy_cleanup_entries"]=entries
        save()
        dest=out/"candidate"
        outcomes={}
        report["migration_files"]=outcomes
        try:
            command(["git","-C",live,"worktree","add","--detach",dest,a.commit],"migration.log",120)
            # Check each local patch independently. Some fixes may already exist
            # in the candidate; never apply them twice or discard unknown edits.
            for filename in sorted(modified):
                local_patch=out/(filename+".patch")
                local_patch.write_bytes(subprocess.check_output(["git","-C",str(live),"diff","--binary","HEAD","--",filename],timeout=30))
                if not local_patch.stat().st_size:
                    outcomes[filename]="empty";continue
                if filename=="ct_v14_scheduler.py":
                    # Exact reconciliation of the four-line Oracle disk guard.
                    # Only accept if removing precisely that block reconstructs
                    # the original HEAD bytes, and both candidate guards remain.
                    from ct_v15_migration_guard import scheduler_guard_reconciled
                    original=subprocess.check_output(["git","-C",str(live),"show","HEAD:"+filename],timeout=30)
                    if scheduler_guard_reconciled(original,(live/filename).read_bytes(),(dest/filename).read_bytes()):
                        outcomes[filename]="known_disk_guard_preserved"
                        save()
                        continue
                reverse=subprocess.run(["git","-C",str(dest),"apply","--reverse","--check",str(local_patch)],
                    capture_output=True,timeout=60)
                if reverse.returncode==0:
                    outcomes[filename]="already_present"
                    save()
                    continue
                try:
                    command(["git","-C",dest,"apply","--3way","--index",local_patch],filename+".apply.log",120)
                    outcomes[filename]="merged"
                except (RuntimeError,subprocess.SubprocessError):
                    outcomes[filename]="conflict_or_apply_error"
                    # Keep exact stage logs and the local patch private. The
                    # original production tree remains unchanged.
                    save()
                    raise RuntimeError("Local patch needs reconciliation")
                save()
            command(["git","-C",dest,"diff","--cached","--check"],"migration-check.log")
            command([sys.executable,src/"ct_v15_youtube_migration_check.py",dest/"ct_v14_video_publish.py"],"youtube-cooldown-test.log",60)
            report["youtube_cooldown_mock"]="pass"
            # Preserve the merged candidate delta privately for a later deployment
            # transaction; do not replace any production file here.
            (out/"candidate-merged.patch").write_bytes(subprocess.check_output(
                ["git","-C",str(dest),"diff","--cached","--binary"],timeout=30))
            save()
            for f in dest.rglob("*.py"):
                compile(f.read_bytes(),str(f),"exec")
        finally:
            if dest.exists():
                subprocess.run(["git","-C",str(live),"worktree","remove","--force",str(dest)],capture_output=True,timeout=120)
        return {"local_changes_preserved":len(modified),"patch_compatible":True,"live_unchanged":True,"files":outcomes}
    stage("migration_candidate",migration)
    report["ready_for_deployment_review"]=all(s["status"]=="pass" for s in report["stages"].values()) and report.get("legacy_cleanup_entries")==0
    report["finished_at"]=datetime.now(timezone.utc).isoformat()
    report["remaining"]=["Production migration and verified-cleanup activation",
        "Semantic story/voice/character/rights validation","Actual licensed music inventory and verified trend data",
        "Local language model and advanced editor compatibility","Marketing analytics integration",
        "Tamil news narration end-to-end QA and broad multilingual article translation",
        "Independent YouTube Shorts end-to-end QA and news-platform routing"]
    save()
    print(json.dumps(report,ensure_ascii=False,indent=2),flush=True)
    return 0 if report["ready_for_deployment_review"] else 1
if __name__=="__main__":
    raise SystemExit(main())
