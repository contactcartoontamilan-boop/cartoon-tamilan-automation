"""V24–V30 studio starter bundle. Draft rendering and evidence only.
The established production scheduler remains the sole publisher.
"""
import argparse
from array import array
from collections import Counter
from contextlib import closing
from datetime import datetime,timezone,timedelta
import fcntl
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile

BASE=Path.home()/"ct-ai/v15-master"
LIVE=Path.home()/"cartoon-tamilan-v14-social-test"
MARK="# CT-V23-studio-verification"
# Ten real layout geometries, not simply ten palette changes.
# hero bounds, headline bounds, accent, background, second-image option
LAYOUTS={
"breaking":((0,0,1080,850),(58,865,964,300),"#ffd15a","#101421",False),
"season":((0,0,1080,900),(70,920,940,245),"#66dfff","#101827",False),
"release":((0,0,1080,755),(56,790,968,225),"#ffcd69","#161521",False),
"dub":((450,75,630,1000),(50,270,400,690),"#8bf0c9","#101e24",False),
"trailer":((0,80,1080,700),(55,810,970,345),"#ff9d84","#21141e",False),
"adaptation":((0,0,1080,830),(60,870,960,285),"#c6b7ff","#1a1528",False),
"cast":((0,50,1080,690),(60,780,960,365),"#ffb4d9","#251725",False),
"episode":((0,0,1080,790),(58,820,964,335),"#8ae7ff","#0f1c29",False),
"game":((0,0,1080,760),(55,795,970,355),"#f3c47b","#242019",False),
"spotlight":((0,0,1080,700),(60,955,960,200),"#e2eaff","#101827",True),
}
def route(item):
    s=item["tamil_script"]
    heading=s["heading"]
    # Only source-grounded structured facts drive categories.
    if s.get("release_date"):kind="release"
    elif "டப்பிங்" in heading:kind="dub"
    elif "சீசன்" in heading:kind="season"
    elif "எபிசோடு" in heading:kind="episode"
    elif "குரல் கலைஞர்கள்" in heading:kind="cast"
    elif "DLC" in heading:kind="game"
    elif "அனிமே அறிவிப்பு" in heading:kind="adaptation"
    elif re.search(r"trailer|teaser|டீசர்|டிரெய்லர்",heading,re.I):kind="trailer"
    else:kind="breaking"
    major=kind in {"release","season","adaptation","trailer"}
    return {"template":kind,"feed_poster":True,"carousel_draft":major,
            "reel_candidate":major,"reel_seconds":45 if major else None,
            "character_explainer":False,"reason":"source headline classification, not observed virality"}

def render(item,plan,folder,kind=None):
    from PIL import Image,ImageOps,ImageEnhance,ImageFilter,ImageDraw
    from ct_v15_visual import block,faces
    kind=kind or route(item)["template"]
    hero,headline,accent,ink,second=LAYOUTS[kind]
    w,h=1080,1350
    art,meta=plan[0]
    bg=ImageOps.fit(art,(w,h)).filter(ImageFilter.GaussianBlur(34))
    bg=ImageEnhance.Brightness(bg).enhance(.19).convert("RGBA")
    panel=Image.new("RGBA",(w,h));draw=ImageDraw.Draw(panel)
    x,y,hw,hh=hero
    image=ImageOps.contain(art.convert("RGB"),(hw,hh),Image.Resampling.LANCZOS)
    bg.paste(image,(x+(hw-image.width)//2,y+(hh-image.height)//2))
    # Gradient is confined to lower edge; don't crop faces or overwrite title.
    for j in range(730,1210):
        if kind=="dub":break
        opacity=int(225*min(1,(j-730)/225))
        draw.line((0,j,w,j),fill=(9,14,23,opacity))
    if kind=="dub":draw.rectangle((0,0,445,1210),fill=(9,14,23,210))
    bg=Image.alpha_composite(bg,panel)
    if second:
        still=ImageOps.contain(plan[1][0].convert("RGB"),(980,220),Image.Resampling.LANCZOS)
        bg.paste(still,((w-still.width)//2,710+(220-still.height)//2))
    x,y,tw,th=headline
    d=ImageDraw.Draw(bg);d.rectangle((x,y-15,x+120,y-7),fill=accent)
    s=item["tamil_script"]
    # Put Tamil update first, with exact series title on its own line.
    head=s["heading"]
    title=s["title"]
    update=head[len(title):].lstrip(" —:-") if head.startswith(title) else head
    if not update: update=head
    # Release date uses a separate box, not duplicated headline text.
    if kind=="release":th=190
    label,_,_=block(update,faces(False),tw,th,82 if kind!="dub" else 60,4,color=accent,min_pts=32)
    bg.alpha_composite(label,(x,y))
    title_img,_,_=block(title,faces(False),tw,105,42,2,color="white",min_pts=24)
    ty=y+label.height+12
    if ty+title_img.height>1195:raise ValueError("Headline exceeds safe area")
    bg.alpha_composite(title_img,(x,ty))
    if kind=="release" and s.get("release_date"):
        date_img,_,_=block(s["release_date"],faces(False),960,115,62,2,color="white",min_pts=30)
        dy=max(1065,ty+title_img.height+8)
        if dy+date_img.height>1210:raise ValueError("Release date exceeds safe area")
        bg.alpha_composite(date_img,(60,dy))
    credit=("தொடரின் குறிப்புப் படம் / " if meta.get("role") not in {"poster","key_visual"} else "")+str(meta["credit"])
    footer,_,_=block("CARTOON TAMILAN  /  "+credit,faces(False),960,78,26,2,color="white",min_pts=18)
    bg.alpha_composite(footer,(60,1255))
    folder.mkdir(parents=True,exist_ok=True)
    image_path=folder/"instagram-feed.jpg"
    bg.convert("RGB").save(image_path,quality=94,subsampling=0)
    with Image.open(image_path) as check:
        if check.size!=(1080,1350):raise ValueError("Wrong aspect ratio")
    return {"file":str(image_path),"sha256":hashlib.sha256(image_path.read_bytes()).hexdigest(),"template":kind,
            "size":[1080,1350],"asset":meta["url"],"permission":meta["permission"],"visual_role":meta.get("role"),"design_type":"editorial_recomposition"}

def beat_probe(file):
    """Estimate beat interval from local audio PCM onset energy.
    Not a trend chart; low-confidence/no-pulse clips return HOLD."""
    result=subprocess.run(["ffmpeg","-nostdin","-v","error","-i",str(file),"-t","30","-vn","-ac","1","-ar","8000","-f","s16le","pipe:1"],
                          capture_output=True,check=True,timeout=40)
    pcm=array("h");pcm.frombytes(result.stdout)
    if sys.byteorder!="little":pcm.byteswap()
    energies=[sum(abs(v) for v in pcm[i:i+160])/160 for i in range(0,len(pcm)-159,160)]
    flux=[max(0,b-a) for a,b in zip(energies,energies[1:])]
    if len(flux)<300 or max(flux,default=0)<20:return {"status":"hold_no_clear_beat"}
    avg=sum(flux)/len(flux);vals=[v-avg for v in flux]
    power=sum(v*v for v in vals)
    if power<=0:return {"status":"hold_no_clear_beat"}
    score,lag=max((sum(a*b for a,b in zip(vals,vals[i:]))/power,i) for i in range(16,51))
    if score<.25:return {"status":"hold_low_confidence","confidence_proxy":round(score,3)}
    return {"status":"estimated","bpm":round(3000/lag,1),"beat_interval_seconds":lag*.02,
            "confidence_proxy":round(score,3),"beat_synced_render_verified":False}

def module(path,name):
    spec=importlib.util.spec_from_file_location(name,path)
    m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);return m

def draft_worker(v,base,root):
    a=v.read(base/"activation-report.json")
    source=Path(a.get("source","")).resolve()
    if not source.is_relative_to(base.resolve()) or source.name!="source" or not (source/"ct_v22_official_visuals.py").is_file():return {"status":"hold_source"}
    disk=shutil.disk_usage(base)
    if disk.free<8*1024**3 or disk.used/disk.total>=.72:return {"status":"hold_storage"}
    os.chdir(root);sys.path.insert(0,str(source))
    # Draft-only use of pinned latest reviewed HD-discovery code.
    hd=base/"studio-hd-reviewed.py"
    if hd.is_file():sys.modules["ct_v22_official_visuals"]=module(hd,"ct_v22_official_visuals")
    from ct_v22_official_visuals import official_records,permitted_photos,official_plan
    from ct_v15_tamil_news import script
    from ct_v14_news_photos import SourcePhotoUnavailable
    drafts=base/"studio-v30-drafts";drafts.mkdir(exist_ok=True)
    if len(list(drafts.glob("*/manifest.json")))>=60:return {"status":"hold_draft_cap"}
    p=root/"data/v14_news.sqlite3"
    with closing(sqlite3.connect(p.resolve().as_uri()+"?mode=ro",uri=True,timeout=5)) as db:
        db.row_factory=sqlite3.Row
        rows=db.execute("SELECT i.*,a.candidates AS photo_candidates FROM items i LEFT JOIN item_photos a USING(source_link) WHERE julianday(published_at)>=julianday(?) ORDER BY published_at DESC LIMIT 24",((datetime.now(timezone.utc)-timedelta(days=3)).isoformat(),)).fetchall()
    holds=Counter()
    discovery=None
    for row in rows:
        item=dict(row)
        try:item["tamil_script"]=script(item)
        except (ValueError,KeyError,TypeError):holds["unsupported_tamil_script"]+=1;continue
        key=hashlib.sha256((item["source_link"]+"|v30").encode()).hexdigest()[:24]
        folder=drafts/key
        if (folder/"manifest.json").exists():continue
        try:
            raw=item.get("photo_candidates") or "[]"
            candidates=json.loads(raw) if isinstance(raw,str) else raw
        except (ValueError,TypeError):candidates=[]
        if not official_records(item):
            if discovery is None:discovery=(item,candidates)
            holds["missing_registered_assets"]+=1
            continue
        try:
            photos=permitted_photos(item,candidates,poster_only=True)
            try:plan=official_plan(photos)
            except SourcePhotoUnavailable:plan=photos[:1]
        except SourcePhotoUnavailable:
            holds["official_visual_hold"]+=1
            # One discovery attempt per tick to bound network/CPU load.
            return {"status":"hold_official_visuals","holds":dict(holds),"discovery_candidates_only":True}
        decision=route(item)
        result=render(item,plan,folder)
        slides=[]
        if decision["carousel_draft"] and len(plan)>=2:
            slides.append(result)
            for i,fact in enumerate(item["tamil_script"].get("facts",[])[:2],1):
                if not isinstance(fact,str) or not fact.strip():continue
                copy=dict(item,tamil_script=dict(item["tamil_script"],heading=fact,release_date=None))
                p=plan[i]
                slides.append(render(copy,[p,plan[0]],folder/("slide-"+str(i)),kind="spotlight"))
        decision["multi_image_ready"]=len(plan)>=2
        manifest={"status":"draft_rendered","source_link":item["source_link"],"route":decision,"poster":result,"carousel":slides,
                  "subjective_quality_verified":False,"published":False}
        v.save(folder/"manifest.json",manifest)
        return manifest
    if discovery:
        try:permitted_photos(*discovery)
        except SourcePhotoUnavailable:pass
    return {"status":"hold_no_recent_eligible_draft","holds":dict(holds)}

def music_check():
    root=Path.home()/"ct-ai/music-library"
    try:rows=json.loads((root/"tracks.json").read_text())
    except (OSError,ValueError):return {"status":"hold_no_licensed_music_registry"}
    if not isinstance(rows,list):return {"status":"hold_registry_format"}
    for r in rows[:100]:
        if not isinstance(r,dict) or r.get("commercial_social_use") is not True or not r.get("permission_reference"):continue
        if not {"instagram","facebook","youtube"}.issubset(set(r.get("platforms",[]))):continue
        try:
            p=(root/r["file"]).resolve(strict=True)
            if not p.is_relative_to(root.resolve()) or not p.is_file() or p.stat().st_size>100*1024**2:continue
            with p.open("rb") as f:
                if hashlib.file_digest(f,"sha256").hexdigest()!=r.get("sha256"):continue
            return dict(beat_probe(p),trend_rank_verified=False)
        except (OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError):continue
    return {"status":"hold_no_approved_track"}

def tick():
    with (BASE/"studio-verifier.lock").open("a") as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:return 75
        v=module(BASE/"studio-verifier.py","existing_verifier")
        r=v.audit(BASE,LIVE)
        try:r["poster_studio"]=draft_worker(v,BASE,LIVE)
        except Exception as e:r["poster_studio"]={"status":"hold","error_type":type(e).__name__}
        old=v.read(BASE/"studio-v30-report.json")
        checked=old.get("music_checked_at")
        if v.fresh(checked,datetime.now(timezone.utc),24):
            r["music_analysis"]=old.get("music_analysis",{});r["music_checked_at"]=checked
        else:
            r["music_analysis"]=music_check();r["music_checked_at"]=datetime.now(timezone.utc).isoformat()
        r["release_scope"]={"v24":"ten_layouts_available_not_all_render_verified","v25":"hd_discovery_and_poster_draft_only",
            "v26":"local_beat_estimation_only","v27":"existing_voice_quality_unverified","v28":"existing_story_renderer_unverified",
            "v29":"existing_analytics_evidence_only","v30":"single_worker_install_and_report"}
        v.save(BASE/"studio-v30-report.json",r)
        v.save(BASE/"studio-verification.json",r)
        print(json.dumps({"status":"STUDIO_V30_CHECK_RECORDED","poster":r["poster_studio"]["status"],"music":r["music_analysis"]["status"],"counts":r["counts"]},ensure_ascii=False))
        return 0

def install():
    path=Path(__file__).resolve()
    if path.parent!=BASE.resolve() or not (BASE/"studio-verifier.py").is_file():raise ValueError("Existing V23 verifier required")
    before=subprocess.check_output(["crontab","-l"],text=True,timeout=15)
    lines=[l for l in before.splitlines() if l.strip() and not l.lstrip().startswith("#")]
    if sum("ct-v20-live-scheduler.py" in l for l in lines)!=1 or sum(l.endswith(MARK) for l in lines)!=1:
        raise ValueError("Expected one live scheduler and one verification worker")
    line="7,37 * * * * "+shlex.join([sys.executable,str(path),"--tick"])+" >> "+shlex.quote(str(BASE/"studio-verifier.log"))+" 2>&1 "+MARK
    if "%" in line:raise ValueError("Unexpected cron path")
    updated="\n".join([line if l.endswith(MARK) else l for l in before.splitlines()])+"\n"
    with (BASE/"studio-verifier.lock").open("a") as lock, (BASE/"production-controller.lock").open("a") as ctl:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        fcntl.flock(ctl,fcntl.LOCK_EX|fcntl.LOCK_NB)
        controller=BASE/"production-controller.py"
        def blob(rev,name):
            return subprocess.check_output(["git","-C",str(LIVE),"show",rev+":"+name],timeout=30)
        old=controller.read_bytes()
        expected=blob("fa6bc089cce4704027a63db78ee0ba1d53d43405","ct_v20_production_controller.py")
        desired=blob("7ed4b7bdf7ea9b75c24455dc7d3a2effcbaaea5e","ct_v20_production_controller.py")
        anchor=b'"ct_v22_live_controller.py","ct_v23_studio_verifier.py"}'
        if old!=desired:
            if old!=expected or expected.count(anchor)!=1 or expected.replace(anchor,b'"ct_v22_live_controller.py","ct_v23_studio_verifier.py","ct_v30_studio_master.py"}',1)!=desired:
                raise ValueError("Unexpected production controller version")
            compile(desired,str(controller),"exec")
            backup=BASE/("v30-controller-backup-"+datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")+".py")
            backup.write_bytes(old)
            fd,tmp=tempfile.mkstemp(prefix="v30-controller-",dir=BASE)
            try:
                with os.fdopen(fd,"wb") as out:out.write(desired)
                os.replace(tmp,controller)
            finally:
                if os.path.exists(tmp):os.unlink(tmp)
        if subprocess.check_output(["crontab","-l"],text=True,timeout=15)!=before:raise ValueError("Concurrent cron change")
        backup=BASE/("v30-cron-backup-"+datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")+".txt")
        backup.write_text(before)
        subprocess.run(["crontab","-"],input=updated,text=True,check=True,timeout=15)
    print("STUDIO_V30_WORKER_INSTALLED; existing publisher unchanged")

def self_test():
    assert len(LAYOUTS)==10 and len({v[:2] for v in LAYOUTS.values()})==10
    for kind,(hero,head,*_) in LAYOUTS.items():
        for x,y,w,h in (hero,head):assert x>=0 and y>=0 and x+w<=1080 and y+h<=1350
    assert route({"tamil_script":{"heading":"Example — சீசன் 2","title":"Example"}})["reel_candidate"]
    assert not route({"tamil_script":{"heading":"Example — எபிசோடு 1","title":"Example"}})["reel_candidate"]
    assert route({"tamil_script":{"heading":"Example","title":"Example","release_date":"1 January"}})["template"]=="release"
    print("V30_LAYOUT_AND_ROUTE_GUARDS_PASS")
if __name__=="__main__":
    os.umask(0o077)
    p=argparse.ArgumentParser();g=p.add_mutually_exclusive_group(required=True)
    g.add_argument("--install",action="store_true");g.add_argument("--tick",action="store_true");g.add_argument("--self-test",action="store_true")
    a=p.parse_args()
    if a.self_test:self_test()
    elif a.install:install()
    else:raise SystemExit(tick())
