#!/usr/bin/env python3
"""One-run V15 release preflight. No publish, deletion, live edits or model downloads."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import wave

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--live",type=Path,required=True)
    a=p.parse_args()
    live=a.live.resolve(strict=True)
    source=Path(__file__).resolve().parent
    results={}
    def test(name,fn):
        try:
            results[name]={"status":"pass","detail":fn()}
        except Exception as e:
            results[name]={"status":"hold","error_type":type(e).__name__}
        print(name+": "+results[name]["status"].upper(),flush=True)
    def compile_all():
        n=0
        for f in source.rglob("*.py"):
            if any(x.startswith(".") for x in f.relative_to(source).parts):continue
            compile(f.read_bytes(),str(f),"exec")
            n+=1
        return {"files":n}
    test("syntax",compile_all)
    def storage():
        from ct_v15_auto_scenes import disk_guard
        disk_guard(live)
        d=shutil.disk_usage(live)
        return {"used_pct":round(100*d.used/d.total,1),"free_GiB":round(d.free/1024**3,2)}
    test("storage",storage)
    def engine():
        from ct_v15_auto_scenes import AI
        if not os.access(AI/"stable-diffusion.cpp/build/bin/sd-cli",os.X_OK) or not (AI/"models/sdxs.safetensors").is_file():
            raise ValueError("Missing local image engine")
        return "installed; no image generated"
    test("local_image_engine",engine)
    def editorial():
        from ct_v15_editorial import story_caption,video_title,tags
        s="டிஜிட்டல் இதயங்கள்"
        t=s+" — எபிசோடு 5: மறைந்துபோகும் நினைவுக் குறியீடு"
        assert "EP 5" in video_title(s,t,5)
        assert "#TamilStories" in story_caption(s,t,5,"https://cartoontamilan.in/",platform="instagram")
        assert tags(s,t,5)
        return "source title/caption/tag assertions"
    test("editorial",editorial)
    def visual_audio():
        from PIL import Image
        from ct_v15_sound import original_bed
        from ct_v15_visual import render_artwork
        from ct_v14_episode_cards import subtitle_panel
        os.environ["CT_V15_VISUAL_PROFILE"]="editorial"
        art=Path.home()/"ct-ai/preview/scene01.png"
        if not art.is_file():raise ValueError("Existing sample not found")
        with tempfile.TemporaryDirectory(prefix="v15-preflight-") as d:
            d=Path(d)
            render_artwork(art,"மாய உலகத்தின் வீரன்",d/"poster.jpg",(1080,1350),label="எபிசோடு 5",hint="fantasy")
            with Image.open(d/"poster.jpg") as im:
                assert im.size==(1080,1350)
                im.verify()
            assert subtitle_panel((1080,1920),"தமிழ் கதை · Episode 5").getbbox()
            original_bed(d/"music.wav",d/"effects.wav",[0,24,48],["வணக்கம்","மாய சக்தி"],"fantasy")
            for f in (d/"music.wav",d/"effects.wav"):
                with wave.open(str(f),"rb") as w:
                    assert abs(w.getnframes()/w.getframerate()-2)<.05
            return "poster, Tamil/English subtitles and 2s original music generated"
    test("creative_smoke",visual_audio)
    def pilot():
        base=Path.home()/"ct-ai/v15-master/runs"
        files=sorted(base.glob("*/report.json"),reverse=True)
        if not files:raise ValueError("No pilot report")
        q=json.loads(files[0].read_text())
        required=("episode_source","editorial","local_mood_art","posters","voice_setup","reel","reel_qa","tamil_asr_sample","full_episode","full_episode_qa")
        detail={k:q.get("stages",{}).get(k,{}).get("status","missing") for k in required}
        holds=q.get("technical_holds")
        gate={k:q.get("stages",{}).get(k,{}).get("result",{}).get("technical_gate") for k in ("reel_qa","full_episode_qa")}
        results["pilot_detail"]={"stages":detail,"technical_gates":gate,"finalized":isinstance(holds,list)}
        if any(x!="pass" for x in detail.values()) or any(x!="pass" for x in gate.values()) or holds!=[]:
            raise ValueError("Pilot unfinished or technically held")
        return "previous pilot technically complete; not semantic approval"
    test("previous_pilot",pilot)
    def runtime():
        from ct_v14_scheduler import read_jobs
        from ct_v15_maintenance import verified_cleanup_due
        jobs=read_jobs(live/"data/v14_scheduled_posts.json")
        d=subprocess.run(["git","-C",str(live),"diff","--name-only","HEAD"],capture_output=True,text=True,check=True,timeout=15)
        cron=subprocess.run(["crontab","-l"],capture_output=True,text=True,timeout=10)
        units=subprocess.run(["systemctl","list-units","--type=service","--state=running","--no-legend","--plain"],capture_output=True,text=True,timeout=15)
        userunits=subprocess.run(["systemctl","--user","list-units","--type=service","--state=running","--no-legend","--plain"],capture_output=True,text=True,timeout=15)
        lines=[x for x in cron.stdout.splitlines() if not x.lstrip().startswith("#")]
        detail={"scheduled_jobs":len(jobs),"locally_modified_code":len(d.stdout.splitlines()),
                "legacy_cleanup_entries":sum("ct-media-cleanup.py" in s or "ct-news-cleanup.py" in s for s in lines),
                "cron_scheduler_entries":sum("ct_v14_scheduler" in s for s in lines),
                "matching_system_services":[s.split()[0] for s in units.stdout.splitlines() if s.split() and any(k in s.split()[0].lower() for k in ("cartoon","v14","v15","ct-"))],
                "matching_user_services":[s.split()[0] for s in userunits.stdout.splitlines() if s.split() and any(k in s.split()[0].lower() for k in ("cartoon","v14","v15","ct-"))]}
        results["runtime_detail"]=detail
        if detail["legacy_cleanup_entries"] or detail["locally_modified_code"]:
            raise ValueError("Legacy cleanup or local changes need safe migration")
        return detail
    test("production_migration",runtime)
    report={"mode":"preflight_only","published":False,"deleted":False,"activated":False,"checks":results,
            "release_ready_for_review":all(x.get("status")=="pass" for x in results.values() if "status" in x),
            "activation_flags":{"CT_V15_AUTO_LOCAL_SCENES":"true","CT_V15_RENDER_PROFILE":"fullhd_mastered",
                "CT_V15_VISUAL_PROFILE":"editorial","CT_V15_MOOD_AUDIO":"true","CT_V15_VERIFIED_CLEANUP":"true",
                "CT_V15_VERIFIED_CLEANUP_APPLY":"false"}}
    print(json.dumps(report,ensure_ascii=False,indent=2))
    return 0 if report["release_ready_for_review"] else 1
if __name__=="__main__":
    raise SystemExit(main())
