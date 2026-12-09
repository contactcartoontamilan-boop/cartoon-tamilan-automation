#!/usr/bin/env python3
"""One-run V15 local creative pilot. Reads one real V14 episode; never publishes.
Run from an isolated checkout with the existing Oracle Python environment.
"""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import difflib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import time
import unicodedata

from PIL import Image, ImageStat

AI = Path.home() / "ct-ai"
STACK = AI / "free-stack"
ROOT = AI / "v15-master"
BUNDLE = re.compile(r"batches/(?:feed|video)/\d{4}-\d{2}-\d{2}/\d{2}(?:-alternate-\d+)?")
MOODS = {
    "fantasy": ("mythic landscape", "ancient stone architecture", "mysterious forest", "dramatic mountain horizon"),
    "action": ("dramatic stormy skyline", "tense shadowed architecture", "dusty landscape", "powerful dramatic dawn"),
    "romance": ("warm sunset cityscape", "quiet garden", "soft rain on window", "luminous evening horizon"),
    "science": ("futuristic cityscape", "glowing digital environment", "quiet neon architecture", "abstract virtual horizon"),
    "horror": ("misty landscape", "shadowy corridor", "dark forest atmosphere", "moonlit architecture"),
    "comedy": ("bright lively town", "playful colorful architecture", "sunny garden", "warm joyful skyline"),
}
def guard(path):
    d = shutil.disk_usage(path)
    if d.used / d.total >= .75 or d.free < 8 * 1024**3:
        raise RuntimeError("Storage protection: need 8 GiB free and usage below 75%")

def read_json(p):
    return json.loads(p.read_text(encoding="utf-8"))

def safe_file(root, relative):
    if not isinstance(relative, str) or not relative:
        raise ValueError("Missing relative asset")
    p = (root / relative).resolve(strict=True)
    if not p.is_relative_to(root.resolve()) or not p.is_file():
        raise ValueError("Asset outside selected folder")
    return p

def choose(live, source=None):
    from v12_story_reader import owned_story_url
    root = (live / "output/v14/image_posts").resolve()
    jobs = read_json(live / "data/v14_scheduled_posts.json")["jobs"]
    with closing(sqlite3.connect((live / "data/v14_scheduler.sqlite3").resolve().as_uri()+"?mode=ro",uri=True)) as db:
        states = dict(db.execute("SELECT job_id,status FROM jobs"))
    candidates = sorted(jobs, key=lambda j: str(j.get("scheduled_at","")), reverse=True)
    for j in candidates:
        bundle = j.get("bundle")
        if j.get("platform") not in ("youtube_full_episode","youtube_short","instagram_reel"):
            continue
        if (not source and states.get(j.get("id")) == "published") or not isinstance(bundle,str) or not BUNDLE.fullmatch(bundle):
            continue
        folder = (root / bundle).resolve()
        if not folder.is_relative_to(root):
            continue
        try:
            preview = read_json(folder/"image_post_preview.json")
            for name in preview.get("story_manifests",[]):
                manifest_path = safe_file(folder,name)
                manifest = read_json(manifest_path)
                story = manifest["story"]
                link = story.get("link")
                if link != j.get("story_url") or (source and link != source) or not owned_story_url(link):
                    continue
                if not str(story.get("episode_number") or j.get("episode_number") or "").isdigit():
                    continue
                story = dict(story)
                story["episode_number"] = int(story.get("episode_number") or j["episode_number"])
                if story["episode_number"] <= 0:
                    continue
                assets = manifest.get("assets",{})
                art = safe_file(manifest_path.parent, manifest.get("source_artwork") or assets.get("instagram_story") or assets.get("instagram_feed"))
                if not art.is_relative_to(folder):
                    continue
                return story,art
        except (OSError, ValueError, KeyError, TypeError):
            continue
    raise ValueError("No pending episode with matching manifest and local artwork")

def command(args, logfile, timeout):
    with logfile.open("wb") as log:
        subprocess.run([str(x) for x in args], stdout=log, stderr=subprocess.STDOUT, timeout=timeout, check=True)

def tamil_model(live):
    """Find either the older module file or the actual package directory."""
    import sys
    value = os.environ.get("CT_TAMIL_MODEL_DIR", "")
    settings = {}
    try:
        from dotenv import dotenv_values
        settings = dotenv_values(live/".env", interpolate=False)
    except ImportError:
        # Read only the literal model path when python-dotenv is unavailable.
        if (live/".env").is_file():
            for line in (live/".env").read_text(encoding="utf-8").splitlines():
                m = re.fullmatch(r"\s*(?:export\s+)?CT_TAMIL_MODEL_DIR\s*=\s*(.*?)\s*",line)
                if m:
                    settings["CT_TAMIL_MODEL_DIR"] = m.group(1).strip("'\"")
    value = value or settings.get("CT_TAMIL_MODEL_DIR") or ""
    candidates = []
    if value:
        p = Path(os.path.expandvars(value)).expanduser()
        candidates.append(p if p.is_absolute() else live/p)
    caches = [Path.home()/".cache/huggingface/hub"]
    for key in ("HF_HUB_CACHE","HUGGINGFACE_HUB_CACHE"):
        v = os.environ.get(key) or settings.get(key)
        if v:
            caches.append(Path(os.path.expandvars(v)).expanduser())
    v = os.environ.get("HF_HOME") or settings.get("HF_HOME")
    if v:
        caches.append(Path(os.path.expandvars(v)).expanduser()/"hub")
    for cache in caches:
        base = cache/"models--sulabhkatiyar--indic-tiny-tts-tamil/snapshots"
        if base.is_dir():
            candidates.extend(sorted(base.iterdir(), key=lambda p:p.stat().st_mtime, reverse=True))
    # Common explicit installation directories, not an unbounded disk scan.
    for root in (AI/"models",live/"models",AI/"free-stack",live/"private"):
        if root.is_dir():
            candidates.extend(root.glob("*tamil*"))
            candidates.extend(root.glob("*/*tamil*"))
    def usable(p):
        return p.is_dir() and ((p/"indic_tiny_tts.py").is_file() or
            (p/"indic_tiny_tts/__init__.py").is_file()) and (p/"onnx").is_dir()
    for candidate in candidates:
        if usable(candidate):
            return candidate.resolve()
    # A public model-file download only, not a paid inference API.
    # Keep the existing renderer's pinned revision and do not send account tokens.
    ROOT.mkdir(parents=True,exist_ok=True)
    guard(ROOT)
    script = ("from huggingface_hub import snapshot_download; "
              "print(snapshot_download('sulabhkatiyar/indic-tiny-tts-tamil', "
              "revision='c3a32ec', token=False, "
              "ignore_patterns=['*.safetensors','samples/*','assets/*']))")
    env = os.environ.copy()
    env.update(HF_HUB_OFFLINE="0", HF_HUB_DISABLE_IMPLICIT_TOKEN="1")
    result = subprocess.run([sys.executable,"-c",script],env=env,
                            capture_output=True,text=True,timeout=300,check=True)
    p = Path(result.stdout.strip().splitlines()[-1])
    if usable(p):
        return p.resolve()
    raise ValueError("Tamil model package or ONNX weights not found")

def generate(out, mood, seed):
    cli = AI/"stable-diffusion.cpp/build/bin/sd-cli"
    model = AI/"models/sdxs.safetensors"
    if not os.access(cli,os.X_OK) or not model.is_file():
        raise ValueError("Local SDXS unavailable")
    seen = set()
    images = []
    for i, scene in enumerate(MOODS.get(mood,MOODS["fantasy"])):
        guard(out)
        # Mood illustrations, not claims about specific characters or plot.
        prompt = ("Photorealistic cinematic film environment, "+scene+
                  ", atmospheric depth, realistic natural lighting, film composition, "
                  "no people, no letters, no logos, no watermark")
        p = out/f"mood-{i+1}.png"
        start = time.monotonic()
        command([cli,"-m",model,"-p",prompt,"-W","512","-H","512",
                 "--cfg-scale","1","--steps","1","--seed",str(seed+i),"-t","2","-o",p],
                out/f"image-{i+1}.log",120)
        with Image.open(p,formats=("PNG",)) as im:
            im.load()
            if im.size != (512,512):
                raise ValueError("Image dimensions invalid")
            if ImageStat.Stat(im.convert("L")).stddev[0] < 12:
                raise ValueError("Low image contrast")
            key = hashlib.sha256(im.convert("RGB").tobytes()).hexdigest()
            if key in seen:
                raise ValueError("Identical generated image")
            seen.add(key)
        images.append({"file":str(p),"seconds":round(time.monotonic()-start,2)})
    return images

def normalize(s):
    return "".join(c for c in unicodedata.normalize("NFC",s).casefold()
                   if c.isalnum() or unicodedata.category(c).startswith("M"))

def voice_sample(out, reel_dir):
    cli = STACK/"whisper.cpp/build/bin/whisper-cli"
    options=[STACK/"ggml-tiny.bin", STACK/"whisper.cpp/models/ggml-tiny.bin",STACK/"models/ggml-tiny.bin"]
    model=next((p for p in options if p.is_file()),options[0])
    if not os.access(cli,os.X_OK) or not model.is_file():
        raise ValueError("Local Whisper unavailable")
    wav = out/"voice-sample.wav"
    command(["ffmpeg","-nostdin","-v","error","-i",reel_dir/"narration.wav",
             "-t","25","-ar","16000","-ac","1",wav],out/"voice-convert.log",60)
    prefix = out/"whisper-tamil"
    command([cli,"-m",model,"-f",wav,"-l","ta","-t","1","-otxt","-of",prefix],
            out/"whisper.log",180)
    heard = prefix.with_suffix(".txt").read_text(encoding="utf-8").strip()
    return {"nonempty_transcript":bool(normalize(heard)),
            "scope":"25-second local Tamil ASR sample; not pronunciation or emotion approval"}

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--live",type=Path,required=True)
    p.add_argument("--resume",type=Path,help="Resume an existing pilot after voice hold")
    args=p.parse_args()
    live=args.live.resolve(strict=True)
    ROOT.mkdir(parents=True,exist_ok=True)
    with (ROOT/"run.lock").open("a") as lock, (AI/"image-test.lock").open("a") as imglock:
        for l in (lock,imglock):
            try:
                fcntl.flock(l,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:
                raise SystemExit("Creative or installation process busy; no duplicate run")
        guard(ROOT)
        out=ROOT/"runs"/datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        if args.resume:
            out=args.resume.expanduser().resolve(strict=True)
            if out.parent != (ROOT/"runs").resolve() or not out.is_dir():
                raise ValueError("Resume must be an existing pilot run")
        else:
            out.mkdir(parents=True,exist_ok=False)
        report={"mode":"isolated_pilot","published":False,"stages":{},
                "limitations":["No semantic visual/anatomy approval","No character consistency guarantee",
                               "Original synthesized BGM, not licensed trending tracks",
                               "No live queue changes or automatic production deployment"]}
        if args.resume:
            previous=read_json(out/"report.json")
            if previous.get("mode")!="isolated_pilot" or previous.get("published") is not False:
                raise ValueError("Not an isolated pilot report")
            for key in ("episode_source","editorial","local_mood_art","posters"):
                if previous.get("stages",{}).get(key,{}).get("status")!="pass":
                    raise ValueError("Resume requires completed source, editorial, images and posters")
            report=previous
        def save():
            temp=out/"report.tmp"
            temp.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
            temp.replace(out/"report.json")
        def stage(name,fn):
            try:
                guard(out)
                result=fn()
                report["stages"][name]={"status":"pass","result":result}
                save()
                print(name+": PASS",flush=True)
                return result
            except Exception as exc:
                report["stages"][name]={"status":"hold","error_type":type(exc).__name__}
                if name=="voice_setup":
                    report["stages"][name]["diagnostic"]=("local model search, pinned model download or synthesis failed; inspect model package and ONNX files")
                # Errors may contain local paths or URLs, so avoid printing exception text.
                save()
                print(name+": HOLD ("+type(exc).__name__+")",flush=True)
                return None
        print("RUN_DIRECTORY:",out,flush=True)
        save()
        os.environ.update(ENABLE_AI_MEDIA_API="false",CT_V14_HOURLY_MEDIA_ENABLED="true",
                          CT_V14_LOCAL_VIDEO_ENABLED="true",CT_V14_LOCAL_VOICE_ENABLED="true",
                          CT_V14_REEL_VOICE="indic_tiny",CT_TAMIL_VOICE_SPEED="1.3",
                          CT_V14_REEL_SOUND_DESIGN_ENABLED="true",CT_V15_RENDER_PROFILE="fullhd_mastered",
                          HF_HUB_OFFLINE="1",TRANSFORMERS_OFFLINE="1",OMP_NUM_THREADS="1",
                          OPENBLAS_NUM_THREADS="1",DRY_RUN="true")
        from ct_v14_hourly_media import _chapter_text,_split_cues,_episode_reel
        from ct_v14_episode_cards import episode_labels
        from ct_v15_visual import theme_for,render_artwork
        from ct_v15_editorial import story_caption,tags,video_title
        from ct_v15_creative_review import video_review
        selected={}
        def select_story():
            prior=report["stages"].get("episode_source",{}).get("result",{})
            story,art=choose(live,prior.get("source") if args.resume else None)
            if args.resume and (story["episode_number"] != prior["episode"] or story["title"] != prior["title"]):
                raise ValueError("Source identity changed; no automatic replacement")
            chapter=_chapter_text(story["link"])
            cues=_split_cues(chapter,105)
            if not cues or len(cues)>150:
                raise ValueError("Episode outside bounded pilot size; not truncated")
            series,badge=episode_labels(story)
            selected.update(story=story,art=art,chapter=chapter,cues=cues,series=series,badge=badge)
            return {"title":story["title"],"episode":story["episode_number"],"source":story["link"],"cues":len(cues)}
        if not stage("episode_source",select_story):
            print("REPORT:",out/"report.json",flush=True)
            return 1
        s=selected["story"]; chapter=selected["chapter"]; cues=selected["cues"]
        series=selected["series"]; badge=selected["badge"]
        mood=theme_for(series+" "+s["title"])
        seed=int(hashlib.sha256(s["link"].encode()).hexdigest()[:7],16)
        def editorial():
            result={"youtube_title":video_title(series,s["title"],s["episode_number"]),
                    "youtube_tags":tags(series,s["title"],s["episode_number"]),
                    "captions":{name:story_caption(series,s["title"],s["episode_number"],s["link"],chapter=chapter,platform=name)
                    for name in ("instagram","instagram_reel","facebook","facebook_reel","youtube_short","youtube_full_episode")}}
            (out/"editorial.json").write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
            return {"file":"editorial.json"}
        if args.resume:
            images=report["stages"]["local_mood_art"]["result"]
            for item in images:
                path=safe_file(out,item["file"])
                with Image.open(path,formats=("PNG",)) as im:
                    im.load()
                    if im.size!=(512,512):
                        raise ValueError("Saved scene dimensions changed")
            for name in ("feed.jpg","reel-cover.jpg","thumbnail.jpg"):
                with Image.open(safe_file(out,name)) as im:
                    im.verify()
            print("REUSED: existing AI images and posters",flush=True)
            # Source may have been edited since the first run; refresh captions from it.
            stage("editorial",editorial)
        else:
            stage("editorial",editorial)
            images=stage("local_mood_art",lambda:generate(out,mood,seed))
        def posters():
            # Keep the actual series artwork rather than substituting a random protagonist.
            return [render_artwork(selected["art"],series,out/(name+".jpg"),size,hint=mood,label=badge,
                                   footer="CartoonTamilan.in")
                    for name,size in (("feed",(1080,1350)),("reel-cover",(1080,1920)),("thumbnail",(1280,720)))]
        if not args.resume:
            stage("posters",posters)
        def voice_ready():
            os.environ["CT_TAMIL_MODEL_DIR"]=str(tamil_model(live))
            import sys
            import wave
            sys.path.insert(0,os.environ["CT_TAMIL_MODEL_DIR"])
            from indic_tiny_tts import TinyTTSOnnx
            neural=TinyTTSOnnx.from_pretrained(os.environ["CT_TAMIL_MODEL_DIR"])
            sample=out/"voice-smoke.wav"
            neural.save_wav(neural.synthesize("வணக்கம். கார்ட்டூன் தமிழனின் தமிழ் கதை.",voice="female",seed=0),str(sample))
            with wave.open(str(sample),"rb") as audio:
                if audio.getnframes()<12000 or audio.getnchannels()!=1:
                    raise ValueError("Voice smoke test produced invalid audio")
            return {"provider":"local indic_tiny","speed":1.3,"smoke_test":"wav generated"}
        voice=stage("voice_setup",voice_ready)
        scenes=out/"empty-scenes"; scenes.mkdir(exist_ok=True)
        # Distribute verified distinct mood images over source cue indices.
        # They are atmospheric cutaways, not factual illustrations of the plot.
        artmap={}
        if images:
            for i in range(1,len(cues)+1):
                artmap[i]=Path(images[(i-1)//3%len(images)]["file"])
        def render(short):
            folder=out/("reel" if short else "full")
            media=_episode_reel(s,selected["art"],folder,90 if short else 600,scenes,
                                narration_text=chapter,output_name="video.mp4",is_full_episode=not short,
                                studio_scenes=artmap)
            return {"file":str(media)}
        if voice:
            for name,short in (("reel",True),("full_episode",False)):
                result=stage(name,lambda short=short:render(short))
                if result:
                    def qa(result=result,short=short,name=name):
                        q=video_review(Path(result["file"]),{},out,name,not short)
                        q["technical_gate"]="hold" if q.get("errors") or q.get("warnings") else "pass"
                        return q
                    stage(name+"_qa",qa)
                    if short:
                        stage("tamil_asr_sample",lambda:voice_sample(out,out/"reel"))
        report["production_approval"]="not_granted"
        report["technical_holds"]=[k for k,v in report["stages"].items() if v["status"]!="pass" or
                                    (isinstance(v.get("result"),dict) and v["result"].get("technical_gate")=="hold")]
        save()
        print("REPORT:",out/"report.json",flush=True)
        print("PILOT COMPLETE; no publish approval",flush=True)
        return int(bool(report["technical_holds"]))
if __name__=="__main__":
    raise SystemExit(main())
