"""Render the complete story design x platform matrix from real sample source.
Draft-only; no uploads, no live changes, no new generation, no queue writes.
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import zipfile
from collections import Counter

BASE=Path.home()/"ct-ai/v15-master"
LIVE=Path.home()/"cartoon-tamilan-v14-social-test"
def read(p):return json.loads(p.read_text(encoding="utf-8"))
def child(root,p):
    f=(root/p).resolve(strict=True)
    if not f.is_relative_to(root.resolve()):raise ValueError("Path outside sample")
    return f
def main():
    os.umask(0o077)
    if shutil.disk_usage(BASE).free<3*1024**3:raise SystemExit("HOLD: sample disk space")
    a=read(BASE/"activation-report.json")
    active=Path(a["source"]).resolve(strict=True)
    if not active.is_relative_to(BASE.resolve()) or active.name!="source":raise ValueError("Invalid active source")
    sample_report=read(BASE/"all-platform-sample-report.json")
    sample=child(BASE,Path(sample_report["folder"]))
    if not sample.name.startswith("all-platform-sample-"):raise ValueError("Invalid sample folder")
    manifests=list((sample/"story").glob("*/manifest.json"))
    if len(manifests)!=1:raise SystemExit("HOLD: expected one original sample manifest")
    manifest=read(manifests[0]);story=manifest["story"]
    art=child(manifests[0].parent,Path(manifest["source_artwork"]))
    sys.path.insert(0,str(active));os.chdir(LIVE)
    from v12_story_reader import owned_story_url
    if not owned_story_url(story["link"]):raise ValueError("Not owned story")
    from ctos.creative import SIZES,clean_source
    clean_source(art)
    # Pinned candidate is stored separately from production.
    import subprocess
    blob=subprocess.check_output(["git","-C",str(LIVE),"show","5f7914bc04e942843de1e6e2471091a4b7c9db82:ct_v15_visual.py"],timeout=30)
    folder=Path(tempfile.mkdtemp(prefix="studio-design-matrix-",dir=BASE))
    patch=folder/"reviewed_visual.py";patch.write_bytes(blob)
    spec=importlib.util.spec_from_file_location("reviewed_visual",patch)
    v=importlib.util.module_from_spec(spec);spec.loader.exec_module(v)
    from PIL import Image,ImageOps,ImageDraw,ImageFont
    report={"source_story":{k:story.get(k) for k in ("title","parent_title","episode_number","link")},
            "source_art":str(art),"expected_story_renders":len(SIZES)*len(v.STORY_DESIGNS),
            "source_artwork_reused":True,"episode_specific_art_verified":False,
            "published":False,"outputs":[],"errors":[]}
    sheets=folder/"contact-sheets";sheets.mkdir()
    def check(row):
        w,h=row["size"];boxes=row["text_boxes"]
        assert all(0<=x<x2<=w and 0<=y<y2<=h for x,y,x2,y2 in boxes)
        for i,(x,y,x2,y2) in enumerate(boxes):
            for u,z,u2,z2 in boxes[i+1:]:
                assert x2<=u or u2<=x or y2<=z or z2<=y
    for kind,size in SIZES.items():
        sheet=Image.new("RGB",(1000,1320),"#131923");d=ImageDraw.Draw(sheet)
        d.text((15,10),kind+" | all ten designs",fill="white")
        hashes=set()
        for i,name in enumerate(v.STORY_DESIGNS):
            file=folder/"story-designs"/kind/(name+".jpg")
            x=(i%2)*500;y=35+(i//2)*256
            try:
                row=v.render_story_design(art,story,file,size,kind,i);check(row)
                digest=hashlib.sha256(file.read_bytes()).hexdigest()
                row.update(platform_format=kind,sha256=digest,duplicate_within_format=digest in hashes,technical_checks="pass")
                hashes.add(digest);report["outputs"].append(row)
                with Image.open(file) as im:thumb=ImageOps.contain(im,(480,226))
                sheet.paste(thumb,(x+(500-thumb.width)//2,y))
                d.text((x+12,y+232),name+(" | chapter omitted" if not row["chapter_shown"] else ""),fill="white")
            except Exception as e:
                report["errors"].append({"format":kind,"design":name,"type":type(e).__name__,"reason":str(e)[:180]})
                d.text((x+12,y+100),name+" | HOLD",fill="#ff9d9d")
        sheet.save(sheets/(kind+".jpg"),quality=88)
        print(kind+": "+str(len(hashes))+" distinct files",flush=True)
    # Real news test uses only registered permissible assets and a source-grounded script.
    report["news"]={"status":"hold_no_approved_assets"}
    try:
        import sqlite3
        from contextlib import closing
        from ct_v15_tamil_news import script
        from ct_v22_official_visuals import official_records,permitted_photos,official_plan,POSTER,OTHER
        with closing(sqlite3.connect((LIVE/"data/v14_news.sqlite3").resolve().as_uri()+"?mode=ro",uri=True)) as db:
            db.row_factory=sqlite3.Row
            rows=db.execute("SELECT * FROM items ORDER BY published_at DESC LIMIT 24").fetchall()
        for row in rows:
            item=dict(row)
            try:item["tamil_script"]=script(item)
            except (ValueError,TypeError,KeyError):continue
            roles={r["role"] for r in official_records(item)}
            if not roles&POSTER or not roles&OTHER:continue
            plan=official_plan(permitted_photos(item,[]))
            spec=importlib.util.spec_from_file_location("news_studio",BASE/"studio-v30.py")
            m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
            report["news"]={"status":"attempted","source":item["source_link"],"results":[]}
            for name in m.LAYOUTS:
                try:
                    # A layout test is not permission to fabricate a release date.
                    if name=="release" and not item["tamil_script"].get("release_date"):
                        report["news"]["results"].append({"design":name,"status":"hold_missing_source_date"});continue
                    result=m.render(item,plan,folder/"news-designs"/name,kind=name)
                    report["news"]["results"].append(dict(result,design=name,status="rendered"))
                except Exception as e:report["news"]["results"].append({"design":name,"status":"hold","type":type(e).__name__})
            break
    except Exception as e:report["news"]={"status":"hold","type":type(e).__name__}
    report["story_rendered"]=len(report["outputs"])
    report["story_errors"]=len(report["errors"])
    report["duplicate_within_format"]=sum(x["duplicate_within_format"] for x in report["outputs"])
    report["chapters_omitted"]=sum(not x["chapter_shown"] for x in report["outputs"])
    # Record existing video results separately, never label a missing file PASS.
    report["video_status"]="existing_sample_evidence_only"
    report["video_outputs"]={k:sample_report.get("outputs",{}).get(k,{"status":"not_recorded"}) for k in
         ("instagram_reel","facebook_reel","youtube_short","youtube_full_episode","news_reel")}
    report["sample_run_status"]=sample_report.get("status")
    report["video_errors"]=sample_report.get("errors",[])
    # Check exact-cue registered scene art for this chapter, not the generic
    # atmospheric cutaways. Do not silently use unrelated generated characters.
    report["new_episode_art"]={"status":"hold_no_exact_cue_registered_art"}
    try:
        briefs=list((sample/"story").rglob("studio_scene_brief.json"))
        if len(briefs)==1:
            from ct_v14_open_generative_ai import episode_scenes
            brief=read(briefs[0]);cues=[x["narration"] for x in brief["scenes"]]
            matches=episode_scenes(story["link"],cues)
            candidate=next((f for f in matches.values() if Path(f).suffix.lower()==".png"),None)
            if candidate:
                f=folder/"exact-cue-art"/"instagram.jpg"
                row=v.render_story_design(candidate,story,f,SIZES["instagram_feed"],"instagram_feed",0)
                check(row)
                report["new_episode_art"]={"status":"registered_scene_preview_rendered","output":row,
                    "character_consistency_verified":False,"scene_semantics_verified":False}
    except Exception as e:report["new_episode_art"]={"status":"hold","type":type(e).__name__}
    report["artistic_qa"]="not_certified"
    p=folder/"design-report.json";p.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    # Export all contact sheets plus a full-resolution example of every design,
    # and real news output if available. Keep full 100 renders on Oracle.
    archive=BASE/"CartoonTamilan_All_10_Designs.zip"
    temp=folder/"export.zip"
    with zipfile.ZipFile(temp,"w",compression=zipfile.ZIP_STORED) as z:
        z.write(p,"design-report.json")
        for f in sheets.glob("*.jpg"):z.write(f,"contact-sheets/"+f.name)
        for f in (folder/"story-designs"/"instagram_feed").glob("*.jpg"):z.write(f,"full-size-instagram/"+f.name)
        for section in ("news-designs","exact-cue-art"):
            for f in (folder/section).rglob("*.jpg"):z.write(f,str(f.relative_to(folder)))
    os.replace(temp,archive)
    print(json.dumps({"status":"DESIGN_MATRIX_FINISHED","rendered":report["story_rendered"],"errors":report["story_errors"],
        "duplicates":report["duplicate_within_format"],"news":report["news"]["status"],"zip":str(archive)},ensure_ascii=False))
if __name__=="__main__":main()
