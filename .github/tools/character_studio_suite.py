"""One real production-renderer sample, isolated from publishing queues.
No live uploads, no queue resets, no paid generation, no cleanup.
"""
import argparse
from contextlib import closing
from datetime import datetime,timezone,timedelta
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile

BASE=Path.home()/"ct-ai/v15-master"
LIVE=Path.home()/"cartoon-tamilan-v14-social-test"
REPORT=BASE/"character-suite-report.json"
FLAGS={"DRY_RUN":"true","ENABLE_AI_MEDIA_API":"false","CT_V14_HOURLY_MEDIA_ENABLED":"true",
       "CT_V14_LOCAL_VIDEO_ENABLED":"true","CT_V14_LOCAL_VOICE_ENABLED":"true","CT_V14_REEL_VOICE":"indic_tiny",
       "CT_TAMIL_VOICE_SPEED":"1.3","CT_V14_REEL_SECONDS":"90","CT_V15_AUTO_LOCAL_SCENES":"true",
       "CT_V15_RENDER_PROFILE":"fullhd_mastered","CT_V15_VISUAL_PROFILE":"editorial","CT_V15_MOOD_AUDIO":"true",
       "CT_V15_NEWS_MOTION":"true","CT_V15_TAMIL_NEWS":"true","CT_V15_VERIFIED_CLEANUP_APPLY":"false",
       "HF_HUB_OFFLINE":"1","TRANSFORMERS_OFFLINE":"1"}
def save(path,obj):
    fd,tmp=tempfile.mkstemp(dir=path.parent,prefix=path.name+".")
    try:
        with os.fdopen(fd,"w") as f:json.dump(obj,f,ensure_ascii=False,indent=2);f.write("\n")
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)
def read(p):return json.loads(p.read_text())
def utc():return datetime.now(timezone.utc)
def inside(root,rel):
    p=(root/rel).resolve(strict=True)
    if not p.is_relative_to(root.resolve()) or not p.is_file():raise ValueError("Unsafe asset")
    return p
def choose_story(folder):
    from v12_story_reader import owned_story_url
    p=LIVE/"data/v14_scheduler.sqlite3"
    try:
        with closing(sqlite3.connect(p.resolve().as_uri()+"?mode=ro",uri=True,timeout=5)) as db:
            rows=db.execute("SELECT story FROM preparation WHERE slot LIKE 'batches/video/%' AND story IS NOT NULL ORDER BY attempted_at DESC LIMIT 10").fetchall()
        for (raw,) in rows:
            try:
                story,cycle=json.loads(raw)
                if isinstance(story,dict) and owned_story_url(story.get("link","")) and int(story.get("episode_number",0))>0:return story
            except (TypeError,ValueError,KeyError):continue
    except sqlite3.Error:pass
    from ct_episode_discovery import discover_episode_posts
    for story in discover_episode_posts(limit=3,state_path=folder/"sample-discovery.json"):
        if owned_story_url(story.get("link","")) and int(story.get("episode_number",0))>0:return story
    raise ValueError("No eligible owned episode")
def redact_reason(s):
    # Error messages may contain URLs or credentials; never export raw exceptions.
    value=str(s).lower()
    groups={"storage":"storage","disk":"storage","missing glyph":"font_coverage","font":"font_rendering",
            "episode number":"episode_label","voice":"voice","onnx":"tts_runtime","tamil model":"tts_model",
            "timeout":"timeout","scene":"scene_generation","ffmpeg":"video_encoding","duplicate":"duplicate_visual",
            "audio":"audio","chapter":"chapter_extraction","http":"source_request","subtitle":"subtitle"}
    return next((v for k,v in groups.items() if k in value),"inspect_local_renderer_error")
def video_check(p,folder,name,full,aspect):
    from ct_v15_creative_review import video_review
    result=video_review(p,{},folder,name,full,aspect=aspect)
    # Keep existing measured output and technical errors; never claim artistic approval.
    return result
def run():
    os.umask(0o077)
    os.environ.update(FLAGS)
    a=read(BASE/"activation-report.json")
    source=Path(a["source"]).resolve(strict=True)
    if not source.is_relative_to(BASE.resolve()) or source.name!="source":raise ValueError("Unexpected source")
    disk=shutil.disk_usage(BASE)
    if disk.free<10*1024**3 or disk.used/disk.total>=.72:raise ValueError("Sample storage hold")
    with (BASE/"live-scheduler.lock").open("a") as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:print("HOLD: existing scheduler busy; no sample started");return 75
        if read(BASE/"activation-report.json")!=a:raise ValueError("Source changed")
        folder=Path(tempfile.mkdtemp(prefix="character-suite-",dir=BASE))
        os.chdir(LIVE);sys.path.insert(0,str(source));sys.dont_write_bytecode=True
        # Re-test the reviewed multilingual fixes without replacing live source.
        patch_commit="a4ccee583f8520ac7443d97b17dc56d4075d263a"
        patch=folder/"reviewed-patch";patch.mkdir()
        for name in ("ct_v15_visual.py","ct_v14_hourly_media.py"):
            blob=subprocess.check_output(["git","-C",str(LIVE),"show",patch_commit+":"+name],timeout=30)
            compile(blob,name,"exec")
            (patch/name).write_bytes(blob)
        sys.path.insert(0,str(patch))
        report={"started_at":utc().isoformat(),"active_commit":a.get("integrated_release"),"folder":str(folder),
                "status":"running","reviewed_patch_commit":patch_commit,"outputs":{},"errors":[],"published":False,"manual_uploads":0,"quality_approved":False}
        def checkpoint():
            report["checked_at"]=utc().isoformat()
            save(folder/"report.json",report);save(REPORT,report)
        checkpoint()
        try:
            from ct_v15_visual import faces,font_runs
            assert font_runs("தமிழ் এবং English",faces(False),36)
            print("MULTILINGUAL_FONT_PREFLIGHT_PASS",flush=True)
            import character_draft
            import ct_v15_auto_scenes
            ct_v15_auto_scenes.local_cutaways=character_draft.local_cutaways
            from ct_v14_image_post import prepare_image_posts
            from ct_v14_hourly_media import prepare_hourly_media
            from ct_v14_social_queue import prepare_social_queue
            from PIL import Image
            story=choose_story(folder)
            report["story"]={k:story.get(k) for k in ("title","link","parent_title","episode_number")}
            checkpoint()
            work=folder/"story";work.mkdir()
            print("STORY_POSTER_RENDER",flush=True)
            p=prepare_image_posts(limit=1,outdir=work,story=story,art_mode="cover")
            for row in p.get("posts",[]):
                file=inside(work,row["image_file"])
                with Image.open(file) as im:
                    im.verify()
                from ct_v15_creative_review import image_review
                check,_=image_review(file,row)
                report["outputs"][row["platform"]+"_poster"]=dict(check,technical_status="decoded",source="existing owned story artwork",published=False)
            if p.get("stories_prepared")!=1:
                report["errors"].append({"stage":"poster","reason":"no_unique_story_prepared"})
            else:
                checkpoint()
                print("STORY_REEL_SHORT_FULL_RENDER",flush=True)
                media={}
                try:
                    media=prepare_hourly_media(work)
                    report["media_status"]=media.get("status")
                    for err in media.get("errors",[]):
                        report["errors"].append({"stage":"story_video","type":err.get("error_type"),"reason":redact_reason(err.get("reason") or err.get("status"))})
                except Exception as e:
                    report["errors"].append({"stage":"story_video","type":type(e).__name__,"reason":redact_reason(e)})
                review=folder/"review";review.mkdir()
                targets={"instagram_reel":("instagram_reel_9x16.mp4",False,9/16),
                    "instagram_feed_video":("instagram_video_4x5.mp4",False,4/5),
                    "youtube_short":("youtube_short_9x16.mp4",False,9/16),
                    "youtube_full_episode":("youtube_full_episode_16x9.mp4",True,16/9)}
                for name,(filename,full,aspect) in targets.items():
                    matches=list(work.glob("hourly_media/*/*/"+filename))
                    if len(matches)!=1:
                        report["outputs"][name]={"status":"hold_missing_file"};continue
                    try:
                        f=inside(work,matches[0].relative_to(work))
                        row=video_check(f,review,name,full,aspect)
                        row["subtitles_present"]=f.with_name("subtitles.srt").is_file()
                        report["outputs"][name]=row
                    except Exception as e:
                        report["outputs"][name]={"status":"hold_review_error","type":type(e).__name__}
                    checkpoint()
                reel=report["outputs"].get("instagram_reel",{})
                if reel.get("file"):report["outputs"]["facebook_reel"]={"status":"shared_source_candidate","file":reel["file"],"facebook_adapter_not_executed":True}
                if media.get("generated_media_count")==1:
                    try:
                        queue=prepare_social_queue(work)
                        report["queue_preview"]={"image_items":len(queue.get("image_post_queue",[])),"video_items":len(queue.get("reel_short_requirements",[])),"production_queue_changed":False}
                    except Exception as e:report["errors"].append({"stage":"queue_preview","type":type(e).__name__,"reason":redact_reason(e)})
        except Exception as e:report["errors"].append({"stage":"story_sample","type":type(e).__name__,"reason":redact_reason(e)})
        checkpoint()
        # News is independent; missing rights do not block the original story test.
        try:
            from importlib.util import spec_from_file_location,module_from_spec
            hd=BASE/"studio-hd-reviewed.py"
            if hd.is_file():
                spec=spec_from_file_location("ct_v22_official_visuals",hd)
                approved=module_from_spec(spec);spec.loader.exec_module(approved)
                sys.modules["ct_v22_official_visuals"]=approved
            motion=BASE/"studio-news-motion-reviewed.py"
            if motion.is_file():
                spec=spec_from_file_location("ct_v15_news_motion",motion)
                mod=module_from_spec(spec);spec.loader.exec_module(mod)
                sys.modules["ct_v15_news_motion"]=mod
            from ct_v22_official_visuals import official_records,POSTER,OTHER
            from ct_v15_tamil_news import script
            from ct_v14_news_media import render_bulletin
            from ct_v14_news_photos import SourcePhotoUnavailable
            from importlib.util import spec_from_file_location,module_from_spec
            p=LIVE/"data/v14_news.sqlite3"
            with closing(sqlite3.connect(p.resolve().as_uri()+"?mode=ro",uri=True,timeout=5)) as db:
                db.row_factory=sqlite3.Row
                rows=db.execute("SELECT * FROM items WHERE julianday(published_at)>=julianday(?) ORDER BY published_at DESC LIMIT 24",((utc()-timedelta(days=3)).isoformat(),)).fetchall()
            eligible=None
            for row in rows:
                item=dict(row)
                try:item["tamil_script"]=script(item)
                except (ValueError,KeyError,TypeError):continue
                roles={r["role"] for r in official_records(item)}
                if roles&(POSTER|OTHER):eligible=item;break
            if eligible is None:report["outputs"]["news_sample"]={"status":"hold_no_approved_official_assets"}
            else:
                from ct_v22_official_visuals import official_plan,permitted_photos
                photos=permitted_photos(eligible,[],poster_only=True)
                try:plan=official_plan(photos)
                except SourcePhotoUnavailable:plan=photos[:1]
                spec=spec_from_file_location("sample_v30",BASE/"studio-v30.py")
                studio=module_from_spec(spec);spec.loader.exec_module(studio)
                report["outputs"]["news_poster"]=studio.render(eligible,plan,folder/"news-poster")
                if len(plan)<2:
                    report["outputs"]["news_reel"]={"status":"hold_additional_same_series_image"}
                else:
                    print("OFFICIAL_NEWS_REEL_RENDER",flush=True)
                    (folder/"news-video").mkdir(exist_ok=True)
                    news=render_bulletin(eligible,folder/"news-video")
                    from ct_v15_creative_review import probe
                    meta=probe(news);report["outputs"]["news_reel"]={"file":str(news),"streams":[{k:s.get(k) for k in ("codec_type","codec_name","width","height")} for s in meta.get("streams",[])],"seconds":meta.get("format",{}).get("duration"),"published":False}
        except Exception as e:report["errors"].append({"stage":"news_sample","type":type(e).__name__,"reason":redact_reason(e)})
        report["creative_gates"]={
            "story_character_identity":"hold_unverified",
            "scene_action_and_emotion":"hold_unverified",
            "story_poster_design":"hold_legacy_cover_renderer",
            "tamil_voice_pronunciation":"hold_unverified",
            "music_mood_and_licensing":"hold_unverified",
            "lip_sync":"not_implemented",
            "news_source_and_translation":"hold_until_reviewed",
            "facebook_independent_edit":"not_implemented",
            "live_publication":"disabled",
            "analytics_and_auto_learning":"not_tested"}
        report["status"]="sample_attempt_finished"
        report["finished_at"]=utc().isoformat()
        checkpoint()
        import zipfile
        archive=BASE/"Character_Studio_Test.zip"
        temp=folder/"export.zip"
        files=[]
        for p in folder.rglob("*"):
            if not p.is_file() or p.is_symlink() or not p.resolve().is_relative_to(folder.resolve()):continue
            if "reviewed-patch" in p.parts:continue
            if p.suffix.lower() in {".mp4",".srt",".jpg",".jpeg",".png"} or p.name=="character-report.json":
                files.append(p)
        if shutil.disk_usage(BASE).free < sum(p.stat().st_size for p in files)+8*1024**3:
            report["archive_status"]="hold_storage"
            checkpoint()
            return 1
        report["archive_status"]="packaging"
        checkpoint()
        with zipfile.ZipFile(temp,"w",compression=zipfile.ZIP_STORED) as z:
            z.write(folder/"report.json","quality-report.json")
            for p in files:z.write(p,str(p.relative_to(folder)))
        os.replace(temp,archive)
        report["archive_status"]="created"
        checkpoint()
        print("CHARACTER_STUDIO_ARCHIVE",archive,flush=True)
        print(json.dumps({"status":report["status"],"report":str(REPORT),"folder":str(folder),"outputs":list(report["outputs"]),"errors":report["errors"],"published":False},ensure_ascii=False))
        return 0
def self_test():
    assert FLAGS["DRY_RUN"]=="true" and FLAGS["ENABLE_AI_MEDIA_API"]=="false"
    assert redact_reason("Storage guard")=="storage"
    with tempfile.TemporaryDirectory() as d:
        p=Path(d);(p/"sample").write_text("x")
        assert inside(p,"sample")==p/"sample"
        save(p/"report.json",{"published":False})
        assert read(p/"report.json")["published"] is False
    import character_draft
    character_draft.self_test()
    print("SAMPLE_ISOLATION_GUARDS_PASS")
if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("--self-test",action="store_true");a=p.parse_args()
    if a.self_test:self_test()
    else:raise SystemExit(run())
