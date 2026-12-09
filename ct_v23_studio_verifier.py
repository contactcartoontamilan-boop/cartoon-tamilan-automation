"""V23 independent studio verifier: read-only queue inspection and bounded poster drafts.
Never uploads, requeues uncertain jobs, changes live source, or deletes media.
"""
import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone, timedelta
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile

BASE=Path.home()/"ct-ai/v15-master"
LIVE=Path.home()/"cartoon-tamilan-v14-social-test"
MARK="# CT-V23-studio-verification"
REPORT="studio-verification.json"
def utc():return datetime.now(timezone.utc)
def read(p):
    try:
        if p.stat().st_size>16*1024**2:return {}
        q=json.loads(p.read_text(encoding="utf-8"))
        return q if isinstance(q,dict) else {}
    except (OSError,ValueError):return {}
def save(p,obj):
    fd,tmp=tempfile.mkstemp(prefix=p.name+".",dir=p.parent)
    try:
        with os.fdopen(fd,"w",encoding="utf-8") as f:
            json.dump(obj,f,ensure_ascii=False,indent=2);f.write("\n")
        os.replace(tmp,p)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)
def query(p,sql,args=()):
    try:
        with closing(sqlite3.connect(p.resolve().as_uri()+"?mode=ro",uri=True,timeout=5)) as db:
            return {"available":True,"rows":db.execute(sql,args).fetchall()}
    except sqlite3.Error as exc:return {"available":False,"rows":[],"error_type":type(exc).__name__}
def fresh(stamp,now,hours=2):
    try:return timedelta(0)<=now-datetime.fromisoformat(stamp)<timedelta(hours=hours)
    except (TypeError,ValueError):return False
def audit(base,root,now=None):
    now=now or utc()
    a=read(base/"activation-report.json");live=read(base/"live-test-report.json")
    ctl=read(base/"production-controller-status.json");sup=read(base/"supervisor-status.json")
    policy=read(base/"production-policy.json")
    active=a.get("integrated_release");stamp=a.get("integrated_at")
    current=bool(active and live.get("commit")==active and live.get("activated_at")==stamp and fresh(live.get("checked_at"),now))
    receipts=[r for r in live.get("provider_receipts",[]) if isinstance(r,dict) and r.get("provider_verified") is True] if current and fresh(live.get("provider_checked_at"),now) else []
    q=query(root/"data/v14_scheduler.sqlite3","SELECT status,count(*) FROM jobs GROUP BY status")
    n=query(root/"data/v14_news.sqlite3","SELECT platform,status,count(*) FROM jobs GROUP BY platform,status")
    errors=query(root/"data/v14_scheduler.sqlite3","SELECT count(*) FROM preparation WHERE message IS NOT NULL AND julianday(attempted_at)>=julianday(?)",( (now-timedelta(hours=24)).isoformat(),))
    evidence=query(root/"data/v14_cleanup_verification.sqlite3","SELECT platform,count(*) FROM verified GROUP BY platform")
    translation=read(base.parent/"free-stack/translation/translation-report.json")
    metrics=read(root/"output/v20_audience_report.json")
    ops=read(base/"operations-report.json")
    disk=shutil.disk_usage(base)
    findings=[]
    def add(name,state,detail=None):
        findings.append(dict(module=name,state=state,evidence=detail))
    add("live_scheduler","observed" if current and live.get("scheduler_result")=="returned" else "hold_no_fresh_live_evidence",live.get("scheduler_result") if current else None)
    for kind,plat in (("news","instagram_reel"),("news","facebook_reel"),("news","youtube_short"),("story","instagram_reel"),("story","facebook_reel"),("story","youtube_short"),("story","youtube_full_episode")):
        count=sum(r.get("platform")==plat and r.get("content_type")==kind for r in receipts)
        add(kind+"_"+plat,"provider_verified" if count else "hold_not_verified",count)
    add("story_preparation","observed_errors" if errors["rows"] and errors["rows"][0][0] else "no_recent_error_record" if errors["available"] else "hold_db_unavailable",errors["rows"][0][0] if errors["rows"] else None)
    add("automatic_deployment","observed_switch" if ctl.get("active_commit")==active and ctl.get("status")=="live_candidate_switched" else "configured" if active else "hold",{"active":active,"candidate":sup.get("candidate_commit"),"controller_status":ctl.get("status"),"candidate_status":sup.get("status")})
    add("translation","technical_only" if translation.get("status")=="technical_smoke_pass" else "hold",translation.get("status","no_report"))
    add("audience_analytics","observed" if metrics.get("status")=="observed_data" and metrics.get("rows") and fresh(metrics.get("checked_at"),now,12) else "hold_no_fresh_metrics",len(metrics.get("rows",[])))
    add("website_growth","observed" if ops.get("traffic",{}).get("last_observed_pageviews") is not None else "hold_no_analytics",ops.get("traffic",{}).get("last_observed_pageviews"))
    add("verified_cleanup","enabled_guarded" if policy.get("cleanup_apply") is True and policy.get("commit")==active and policy.get("activated_at")==stamp else "preview_or_hold",evidence)
    add("storage","hold" if disk.free<8*1024**3 or disk.used/disk.total>=.75 else "observed_ok",{"free_GiB":round(disk.free/1024**3,2),"used_percent":round(100*disk.used/disk.total,1)})
    for name in ("natural_voice_subjective_quality","character_identity_consistency","real_trending_music_permissions","controlled_self_learning","news_feed_publisher","carousel_publisher","x_pinterest_telegram_expansion"):
        add(name,"pending_not_certified")
    return {"checked_at":now.isoformat(),"active_commit":active,"current_run_evidence":current,
            "fresh_verified_video_receipts":receipts,"story_queue":q,"news_queue":n,
            "news_delivery_states":live.get("news_delivery_states",{}) if current else {},
            "findings":findings,"counts":dict(Counter(r["state"] for r in findings)),
            "manual_uploads":0,"deletions":0,"paid_ai_api":False}

def poster_draft(base,root):
    # At most one approved news draft per tick; no social publisher is imported.
    a=read(base/"activation-report.json")
    source=Path(a.get("source","")).resolve()
    if not source.is_relative_to(base.resolve()) or source.name!="source" or not source.is_dir():return {"status":"hold_source"}
    if not (source/"ct_v22_official_visuals.py").is_file():return {"status":"hold_v22_required"}
    if shutil.disk_usage(base).free<8*1024**3:return {"status":"hold_storage"}
    os.chdir(root);sys.path.insert(0,str(source))
    from ct_v22_official_visuals import official_records,permitted_photos,official_plan,POSTER
    from ct_v15_tamil_news import script
    from ct_v15_visual import block,faces
    from ct_v14_news_photos import SourcePhotoUnavailable
    from PIL import Image,ImageOps,ImageEnhance,ImageFilter,ImageDraw
    p=root/"data/v14_news.sqlite3"
    with closing(sqlite3.connect(p.resolve().as_uri()+"?mode=ro",uri=True,timeout=5)) as db:
        db.row_factory=sqlite3.Row
        rows=db.execute("SELECT i.* FROM items i WHERE julianday(published_at)>=julianday(?) ORDER BY published_at DESC LIMIT 24",((utc()-timedelta(days=3)).isoformat(),)).fetchall()
    drafts=base/"studio-poster-drafts";drafts.mkdir(exist_ok=True)
    # Bound disk use; no unreviewed deletion.
    if len(list(drafts.glob("*/manifest.json")))>=60:return {"status":"hold_draft_cap"}
    for row in rows:
        item=dict(row)
        try:item["tamil_script"]=script(item)
        except (ValueError,TypeError,KeyError):continue
        registered=official_records(item)
        if not any(r["role"] in POSTER for r in registered):continue
        key=hashlib.sha256((item["source_link"]+"|v23-poster").encode()).hexdigest()[:24]
        folder=drafts/key
        if (folder/"manifest.json").exists():continue
        try:
            plan=official_plan(permitted_photos(item,[]))
        except SourcePhotoUnavailable:continue
        folder.mkdir(exist_ok=True)
        # Poster-first, same approved source image; preserve character face and credit.
        art,meta=plan[0]
        w,h=1080,1350
        bg=ImageOps.fit(art,(w,h)).filter(ImageFilter.GaussianBlur(24))
        bg=ImageEnhance.Brightness(bg).enhance(.38).convert("RGBA")
        hero=ImageOps.contain(art,(w,850),Image.Resampling.LANCZOS)
        bg.paste(hero,((w-hero.width)//2,max(0,(850-hero.height)//3)))
        theme=int(key[:2],16)%3
        accent=("#62e8df","#ffd068","#c4adff")[theme]
        overlay=Image.new("RGBA",(w,h));d=ImageDraw.Draw(overlay)
        for y in range(670,h):
            opacity=int(255*min(1,(y-670)/290))
            d.line((0,y,w,y),fill=(9,15,27,opacity))
        bg=Image.alpha_composite(bg,overlay)
        draw=ImageDraw.Draw(bg);draw.rectangle((66,865,225,874),fill=accent)
        heading=item["tamil_script"]["heading"]
        text,_,_=block(heading,faces(False),940,275,76,4,color="white",min_pts=30)
        bg.alpha_composite(text,(66,900))
        footer,_,_=block("CARTOON TAMILAN  /  "+str(meta["credit"]),faces(False),940,85,28,2,color=accent,min_pts=18)
        bg.alpha_composite(footer,(66,1250))
        image=folder/"instagram-feed.jpg"
        bg.convert("RGB").save(image,quality=94,subsampling=0)
        with Image.open(image) as check:assert check.size==(1080,1350)
        proof={"status":"draft_rendered","source_link":item["source_link"],"image":str(image),
               "sha256":hashlib.sha256(image.read_bytes()).hexdigest(),"official_asset":meta["url"],
               "permission_reference":meta["permission"],"published":False,"visual_quality_approved":False}
        save(folder/"manifest.json",proof)
        return {"status":"draft_rendered","image":str(image),"published":False}
    return {"status":"hold_no_approved_recent_assets_or_all_drafted"}

def tick():
    with (BASE/"studio-verifier.lock").open("a") as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:return 75
        report=audit(BASE,LIVE)
        try:report["poster_studio"]=poster_draft(BASE,LIVE)
        except Exception as exc:report["poster_studio"]={"status":"hold","error_type":type(exc).__name__}
        save(BASE/REPORT,report)
        print(json.dumps({"status":"STUDIO_VERIFICATION_RECORDED","counts":report["counts"],"poster_studio":report["poster_studio"]},ensure_ascii=False))
        return 0
def install():
    path=Path(__file__).resolve()
    if not path.is_relative_to(BASE.resolve()):raise ValueError("Install in master directory")
    # Scope the existing controller change to recognizing this non-runtime utility.
    # Reject unknown controller versions; do not weaken runtime validation.
    controller=BASE/"production-controller.py"
    expected=subprocess.check_output(["git","-C",str(LIVE),"show","ae16984f16f429fa4c0702444ece6bc8f63e05be:ct_v20_production_controller.py"],timeout=30)
    desired=subprocess.check_output(["git","-C",str(LIVE),"show","fa6bc089cce4704027a63db78ee0ba1d53d43405:ct_v20_production_controller.py"],timeout=30)
    old=controller.read_bytes()
    marker=b'"ct_v21_creative_controller.py","ct_v22_live_controller.py"}'
    if old!=desired:
        if old!=expected or expected.count(marker)!=1 or expected.replace(marker,b'"ct_v21_creative_controller.py","ct_v22_live_controller.py","ct_v23_studio_verifier.py"}',1)!=desired:
            raise ValueError("Unexpected controller revision; no cron changes")
        compile(desired,str(controller),"exec")
        with (BASE/"production-controller.lock").open("a") as ctl:
            fcntl.flock(ctl,fcntl.LOCK_EX|fcntl.LOCK_NB)
            if controller.read_bytes()!=old:raise ValueError("Concurrent controller change")
            backup=BASE/("studio-controller-backup-"+utc().strftime("%Y%m%dT%H%M%S%fZ")+".py")
            backup.write_bytes(old)
            fd,tmp=tempfile.mkstemp(prefix="studio-controller-",dir=BASE)
            try:
                with os.fdopen(fd,"wb") as out:out.write(desired)
                os.replace(tmp,controller)
            finally:
                if os.path.exists(tmp):os.unlink(tmp)
    before=subprocess.check_output(["crontab","-l"],text=True,timeout=15)
    lines=[l for l in before.splitlines() if l.strip() and not l.lstrip().startswith("#")]
    if sum("ct-v20-live-scheduler.py" in l for l in lines)!=1:raise ValueError("Expected one live publisher")
    line="7,37 * * * * "+shlex.join([sys.executable,str(path),"--tick"])+" >> "+shlex.quote(str(BASE/"studio-verifier.log"))+" 2>&1 "+MARK
    if "%" in line:raise ValueError("Unsupported cron path")
    updated="\n".join([l for l in before.splitlines() if not l.endswith(MARK)]+[line])+"\n"
    if subprocess.check_output(["crontab","-l"],text=True,timeout=15)!=before:raise ValueError("Concurrent cron change")
    backup=BASE/("studio-cron-backup-"+utc().strftime("%Y%m%dT%H%M%S%fZ")+".txt")
    backup.write_text(before)
    subprocess.run(["crontab","-"],input=updated,text=True,check=True,timeout=15)
    print("STUDIO_VERIFIER_INSTALLED; no extra publisher")
def self_test():
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp);base=root/"master";base.mkdir()
        now=utc();stamp=now.isoformat()
        save(base/"activation-report.json",{"integrated_release":"test","integrated_at":stamp})
        save(base/"live-test-report.json",{"commit":"test","activated_at":stamp,"checked_at":stamp,"provider_checked_at":stamp,"scheduler_result":"returned","provider_receipts":[{"platform":"instagram_reel","content_type":"news","provider_verified":True}]})
        result=audit(base,root,now)
        assert result["current_run_evidence"] and len(result["fresh_verified_video_receipts"])==1
        assert result["deletions"]==0
        assert not audit(base,root,now+timedelta(hours=3))["fresh_verified_video_receipts"]
        assert next(x for x in result["findings"] if x["module"]=="story_youtube_full_episode")["state"]=="hold_not_verified"
    print("STUDIO_EVIDENCE_GUARDS_PASS")
if __name__=="__main__":
    os.umask(0o077)
    p=argparse.ArgumentParser();g=p.add_mutually_exclusive_group(required=True)
    g.add_argument("--install",action="store_true");g.add_argument("--tick",action="store_true");g.add_argument("--self-test",action="store_true")
    a=p.parse_args()
    if a.self_test:self_test()
    elif a.install:install()
    else:raise SystemExit(tick())
