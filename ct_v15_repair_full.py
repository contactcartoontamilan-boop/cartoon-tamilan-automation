#!/usr/bin/env python3
"""Repair isolated full-episode visuals while copying the original AAC audio.
No production writes, account requests, downloads or publication.
"""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from PIL import Image, ImageOps, ImageStat
from ct_v15_creative_review import video_review, visual_signature, probe
from ct_v15_auto_scenes import AI, STYLES, disk_guard
from ct_v15_visual import theme_for
from ct_v14_episode_cards import overlay, episode_labels

ROOT=AI/"v15-master"
SIZE=(1920,1080)

def safe(root,value):
    p=(root/str(value)).resolve(strict=True)
    if not p.is_relative_to(root.resolve()) or not p.is_file():
        raise ValueError("Asset outside pilot")
    return p

def run(args,timeout=180):
    subprocess.run([str(x) for x in args],check=True,timeout=timeout)

def srt(path):
    def frames(t):
        h,m,s,ms=map(int,re.split("[:,]",t))
        return round(((h*3600+m*60+s)*1000+ms)*24/1000)
    rows=[]
    for block in re.split(r"\n\s*\n",path.read_text(encoding="utf-8").strip()):
        a=block.splitlines()
        if len(a)<3 or int(a[0])!=len(rows)+1:
            raise ValueError("Invalid SRT")
        left,right=a[1].split(" --> ")
        start,end=frames(left),frames(right)
        if start!=(rows[-1][1] if rows else 0) or end<=start:
            raise ValueError("Noncontiguous SRT")
        rows.append((start,end," ".join(a[2:])))
    if not rows or len(rows)>200:raise ValueError("Invalid cue count")
    return rows

def artwork_signature(p):
    with Image.open(p) as im:
        im.load()
        if im.size!=(512,512) or ImageStat.Stat(im.convert("L")).stddev[0]<12:
            raise ValueError("Invalid mood image")
        return visual_signature(ImageOps.fit(im.convert("RGB"),SIZE))

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--run",type=Path,required=True)
    a=p.parse_args()
    root=a.run.resolve(strict=True)
    if root.parent!=(ROOT/"runs").resolve():raise ValueError("Not a pilot run")
    with (ROOT/"run.lock").open("a") as lock,(AI/"image-test.lock").open("a") as image_lock:
        for item in (lock,image_lock):
            fcntl.flock(item,fcntl.LOCK_EX|fcntl.LOCK_NB)
        disk_guard(root)
        report_path=root/"report.json"
        report=json.loads(report_path.read_text())
        if report.get("mode")!="isolated_pilot" or report.get("published") is not False:
            raise ValueError("Not an unpublished pilot")
        stages=report["stages"]
        q=stages["full_episode_qa"]["result"]
        if q.get("technical_gate")=="pass":
            print("FULL_EPISODE_ALREADY_PASSED",flush=True);return 0
        if q.get("errors") or q.get("warnings")!=["possible_repeated_artwork_manual_review"]:
            raise ValueError("Only isolated repeated artwork hold is eligible")
        original=safe(root,stages["full_episode"]["result"]["file"])
        cues=srt(safe(root,original.parent/"subtitles.srt"))
        duration=cues[-1][1]/24
        if abs(duration-float(probe(original)["format"]["duration"]))>.25:
            raise ValueError("Original audio and subtitle timeline mismatch")
        info=stages["episode_source"]["result"]
        story={"title":info["title"],"episode_number":info["episode"]}
        series,badge=episode_labels(story)
        mood=theme_for(series+" "+info["title"])
        dest=root/"full-visual-repair"
        dest.mkdir(exist_ok=True)
        pool=[]; signatures=[]
        def add(path):
            sig=artwork_signature(path)
            if all((sig^old).bit_count()>9 for old in signatures):
                pool.append(path);signatures.append(sig)
        for item in stages["local_mood_art"]["result"]:
            add(safe(root,item["file"]))
        for item in sorted(dest.glob("extra-*.png")):
            try:add(safe(root,item))
            except (OSError,ValueError):pass
        print("REUSED_DISTINCT_IMAGES:",len(pool),flush=True)
        seed=int(hashlib.sha256(info["source"].encode()).hexdigest()[:7],16)
        cli=AI/"stable-diffusion.cpp/build/bin/sd-cli"
        model=AI/"models/sdxs.safetensors"
        for j, scene in enumerate(STYLES.get(mood,STYLES["fantasy"])):
            if len(pool)>=6:break
            disk_guard(dest)
            output=dest/f"extra-{j+1}.png"
            if output.exists():continue
            with tempfile.TemporaryDirectory(dir=dest) as temp:
                pic=Path(temp)/"scene.png"
                prompt=("Cinematic atmospheric film environment, "+scene+
                        ", wide composition, realistic light, strong depth, no people, no words")
                try:
                    run([cli,"-m",model,"-p",prompt,"-W","512","-H","512",
                         "--cfg-scale","1","--steps","1","--seed",str(seed+400+j*19),
                         "-t","2","-o",pic],150)
                    sig=artwork_signature(pic)
                except (OSError,ValueError,subprocess.SubprocessError):
                    continue
                if all((sig^old).bit_count()>9 for old in signatures):
                    pic.replace(output);add(output)
                    print("DISTINCT_IMAGES:",len(pool),flush=True)
        if len(pool)<4:raise ValueError("Insufficient visually distinct art; quality hold retained")
        os.environ["CT_V15_VISUAL_PROFILE"]="editorial"
        # Allocate backgrounds by elapsed time, not cue index, so long narration
        # cannot repeatedly sample the same few images due to periodic cycling.
        # Persist completed segments across interrupted runs; exact audio/cues/art key.
        identity=hashlib.sha256(json.dumps([str(original),original.stat().st_size,original.stat().st_mtime_ns,cues,series,badge, [hashlib.sha256(p.read_bytes()).hexdigest() for p in pool], "repair-segments-v2"],ensure_ascii=False).encode()).hexdigest()[:24]
        work=dest/("segments-"+identity)
        work.mkdir(exist_ok=True)
        if work.is_symlink():raise ValueError("Unsafe checkpoint directory")
        with tempfile.TemporaryDirectory(dir=dest) as temp:
            scratch=Path(temp)
            concat=[]
            total=cues[-1][1]
            for i,(start,end,caption) in enumerate(cues):
                disk_guard(dest)
                # Six consecutive narrative sections, each with different mood art.
                idx=min(len(pool)-1,((start+end)*len(pool))//(2*total))
                n=end-start
                segment=work/f"shot{i:03d}.mp4"
                if segment.is_file() and not segment.is_symlink():
                    try:
                        meta=probe(segment)
                        v=next(s for s in meta["streams"] if s["codec_type"]=="video")
                        if (v.get("width"),v.get("height"),v.get("codec_name"))==(1920,1080,"h264") and abs(float(meta["format"]["duration"])-n/24)<.1:
                            concat.append("file '"+segment.name+"'")
                            if i%10==0:print("VISUAL_REUSED:",i+1,"/",len(cues),flush=True)
                            continue
                    except (ValueError,KeyError,StopIteration,OSError,subprocess.SubprocessError):
                        pass
                with Image.open(pool[idx]) as im:
                    frame=ImageOps.fit(im.convert("RGB"),SIZE,method=Image.Resampling.LANCZOS)
                frame=overlay(frame,caption,i,series,badge,"#65D6C4",outro=False)
                pic=work/f"shot{i:03d}.png";frame.save(pic)
                partial=scratch/f"shot{i:03d}.mp4"
                run(["ffmpeg","-nostdin","-v","error","-i",pic,
                    "-vf",f"zoompan=z='1+0.035*on/{n}':x='iw/2-iw/zoom/2':y='ih/2-ih/zoom/2':d={n}:s=1920x1080:fps=24,setsar=1,format=yuv420p",
                    "-frames:v",str(n),"-an","-c:v","libx264","-threads","2","-preset","veryfast",
                    "-crf","21",partial],max(90,n//3))
                partial.replace(segment)
                concat.append("file '"+segment.name+"'")
                pic.unlink()
                if i%10==0:print("VISUAL_RENDER:",i+1,"/",len(cues),flush=True)
            listing=work/"concat.txt";listing.write_text("\n".join(concat)+"\n")
            final=scratch/"repaired.mp4"
            run(["ffmpeg","-nostdin","-v","error","-f","concat","-safe","1","-i",listing,
                 "-i",original,"-map","0:v:0","-map","1:a:0","-c","copy","-movflags","+faststart",final],300)
            # Confirm that the complete AAC payload is unchanged.
            def audio_hash(file):
                return subprocess.check_output(["ffmpeg","-nostdin","-v","error","-i",str(file),
                    "-map","0:a:0","-c:a","copy","-f","hash","-hash","sha256","-"],timeout=180)
            if audio_hash(final)!=audio_hash(original):
                raise ValueError("Audio payload changed")
            if abs(float(probe(final)["format"]["duration"])-duration)>.25:
                raise ValueError("Repaired duration mismatch")
            candidate=dest/("candidate-"+next(tempfile._get_candidate_names())+".mp4")
            final.replace(candidate)
        qa=video_review(candidate,{},dest,"full_repaired",True)
        qa["technical_gate"]="hold" if qa["errors"] or qa["warnings"] else "pass"
        result={"original":str(original),"candidate":str(candidate),"audio_unchanged":True,
                "art_count":len(pool),"qa":qa}
        (dest/"repair-report.json").write_text(json.dumps(result,ensure_ascii=False,indent=2))
        print(json.dumps(result,ensure_ascii=False,indent=2),flush=True)
        if qa["technical_gate"]!="pass":return 1
        backup=dest/"original-report.json"
        if not backup.exists():shutil.copy2(report_path,backup)
        stages["full_episode"]["result"]["file"]=str(candidate)
        stages["full_episode_qa"]={"status":"pass","result":qa}
        report["technical_holds"]=[k for k,v in stages.items() if v["status"]!="pass" or
            (isinstance(v.get("result"),dict) and v["result"].get("technical_gate")=="hold")]
        report["production_approval"]="not_granted"
        tmp=report_path.with_suffix(".repair.tmp")
        tmp.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n")
        tmp.replace(report_path)
        # Remove only this repair-owned checkpoint once the candidate is verified.
        shutil.rmtree(work)
        print("FULL_EPISODE_TECHNICAL_PASS; production unchanged",flush=True)
        return int(bool(report["technical_holds"]))

if __name__=="__main__":
    raise SystemExit(main())
