#!/usr/bin/env python3
"""V15 one-run offline integration preview. No publishing, model downloads or production edits."""
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from urllib.parse import urlsplit

from ct_v15_creative_review import select, inside, digest, ROOT
from ct_v15_editorial import story_caption, video_title, tags
from ct_v15_visual import render_artwork

HOME = Path.home() / "ct-ai"
STACK = HOME / "free-stack"
BASE = HOME / "integrated-previews"
MODULES = Path(__file__).resolve().parent

def guard():
    disk = shutil.disk_usage(HOME)
    if disk.used / disk.total >= .75 or disk.free < 8 * 1024**3:
        raise RuntimeError("disk_guard")

def read(path):
    return json.loads(path.read_text(encoding="utf-8"))

def call(args, log, timeout):
    guard()
    with log.open("w", encoding="utf-8") as f:
        subprocess.run([str(x) for x in args], stdout=f, stderr=subprocess.STDOUT,
                       timeout=timeout, check=True, stdin=subprocess.DEVNULL)

def main():
    guard()
    BASE.mkdir(parents=True, exist_ok=True)
    with (HOME / "image-test.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("AI engine or installer busy; no concurrent run")
        out = Path(tempfile.mkdtemp(prefix="run-", dir=BASE))
        report = {"created_at": datetime.now(timezone.utc).isoformat(),
                  "mode":"offline_integration_preview", "stages":{},
                  "production_changed":False,"publish_approved":False,
                  "paid_ai_calls":0,"output":str(out)}
        def save():
            for dest in (out/"summary.json", BASE/"latest.json"):
                tmp = dest.with_suffix(".tmp")
                tmp.write_text(json.dumps(report, ensure_ascii=False, indent=2)+"\n",encoding="utf-8")
                tmp.replace(dest)
        def stage(name, fn):
            try:
                guard()
                result = fn()
                report["stages"][name] = {"status":"ok", "result":result}
            except Exception as exc:
                report["stages"][name] = {"status":"held", "reason":type(exc).__name__}
            save()
        save()
        stage("existing_media_review", lambda: call(
            [sys.executable, MODULES/"ct_v15_creative_review.py", "--out",out/"review",
             "--max-bundles","2"],out/"review.log",900))
        def source():
            root = ROOT.resolve()
            for folder in select(root,2):
                if not folder.is_relative_to(root):
                    continue
                queue = read(folder/"social_queue.json")
                preview = read(folder/"image_post_preview.json")
                for row in queue.get("reel_short_requirements",[]):
                    if row.get("platform")!="youtube_full_episode" or not row.get("video_file"):
                        continue
                    url = row.get("story_url","")
                    parsed = urlsplit(url)
                    if parsed.scheme!="https" or parsed.hostname not in {"cartoontamilan.in","www.cartoontamilan.in"}:
                        continue
                    video = inside(folder,row["video_file"])
                    if not row.get("video_sha256") or digest(video)!=row["video_sha256"]:
                        continue
                    for rel in preview.get("story_manifests",[]):
                        path = inside(folder,rel)
                        manifest = read(path)
                        story = manifest["story"]
                        if story.get("link")!=url:
                            continue
                        art = inside(folder,str((path.parent/manifest["source_artwork"]).resolve()))
                        series = row.get("series_title") or story.get("parent_title")
                        title = row.get("story_title") or story.get("title")
                        ep = row.get("episode_number") or story.get("episode_number")
                        if not series or not title or not str(ep).isdigit() or int(ep)<1:
                            continue
                        return series,title,ep,url,art,video
            raise ValueError("no verified local episode bundle")
        selected = None
        try:
            selected = source()
            report["stages"]["source"]={"status":"ok","episode":str(selected[2]),"url":selected[3]}
        except Exception as exc:
            report["stages"]["source"]={"status":"held","reason":type(exc).__name__}
        save()
        if selected:
            series,title,ep,url,art,video = selected
            def editorial():
                result = {}
                for platform in ("instagram","instagram_reel","facebook","facebook_reel","youtube_short","youtube_full_episode"):
                    result[platform] = {
                        "caption":story_caption(series,title,ep,url,platform=platform),
                        "title":video_title(series,title,ep,short=platform=="youtube_short"),
                        "keywords":tags(series,title,ep,short=platform=="youtube_short")}
                (out/"editorial.json").write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
                return {"platforms":len(result),"note":"source metadata only; no invented plot or ALT text"}
            stage("editorial",editorial)
            def posters():
                results=[]
                for name,size in (("feed",(1080,1350)),("reel-cover",(1080,1920)),("thumbnail",(1280,720))):
                    results.append(render_artwork(art,series,out/(name+".jpg"),size,
                         label="EP "+str(ep)+" | ORIGINAL TAMIL STORY"))
                return results
            stage("poster_previews",posters)
            def speech():
                wav=out/"speech-sample.wav"
                call(["ffmpeg","-nostdin","-v","error","-n","-i",video,"-t","30",
                      "-vn","-ac","1","-ar","16000",wav],out/"speech-extract.log",90)
                call([STACK/"whisper.cpp/build/bin/whisper-cli","-m",STACK/"ggml-tiny.bin",
                      "-f",wav,"-l","ta","-t","1","-otxt","-osrt","-of",out/"tamil-sample"],
                     out/"whisper.log",180)
                transcript=out/"tamil-sample.txt"
                if not transcript.is_file() or not transcript.read_text(encoding="utf-8").strip():
                    raise ValueError("empty transcript")
                return {"sample_seconds":30,"file":transcript.name,
                        "accuracy":"not verified; may contain recognition errors"}
            stage("tamil_speech_sample",speech)
            def motion():
                poster=out/"reel-cover.jpg"
                if not poster.is_file():
                    raise ValueError("poster unavailable")
                # Existing artwork motion smoke test only; no claim of scene animation.
                target=out/"motion-preview.mp4"
                code = ("from moviepy import ImageClip; import sys; "
                        "c=ImageClip(sys.argv[1],duration=5).resized((360,640)); "
                        "c.write_videofile(sys.argv[2],fps=24,codec='libx264',audio=False,threads=1,logger=None); c.close()")
                call([STACK/"video-venv/bin/python","-c",code,poster,target],out/"motion.log",120)
                call(["ffmpeg","-nostdin","-v","error","-xerror","-i",target,"-f","null","-"],
                     out/"motion-decode.log",90)
                return {"file":target.name,"note":"static cover video smoke test; no animation or BGM"}
            stage("moviepy_video_sample",motion)
        def audio():
            call([sys.executable,MODULES/"ct_v15_audio_preview.py",
                  "--report",out/"review/report.json","--out",out/"audio-mastered.mp4"],
                 out/"audio.log",2900)
            return read(out/"audio.log")
        stage("audio_mastering",audio)
        for name,reason in {
            "new_scene_art":"requires story-aware prompts and semantic quality checks",
            "natural_tamil_voice":"existing narration only; new local TTS not integrated",
            "music_selection":"no verified licensed local music catalog configured",
            "creative_approval":"technical tests do not prove anatomy, story fidelity or pronunciation",
            "publishing":"isolated preview; production queue unchanged",
            "verified_cleanup":"existing cleanup deployment not modified"}.items():
            report["stages"][name]={"status":"pending","reason":reason}
        report["finished_at"]=datetime.now(timezone.utc).isoformat()
        save()
        print(json.dumps(report,ensure_ascii=False,indent=2),flush=True)

if __name__=="__main__":
    main()
