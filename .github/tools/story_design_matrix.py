"""Render the entire story layout matrix from actual raw sample artwork.
Draft-only. Does not alter current media, scheduler, publisher or queues.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import zipfile
from datetime import datetime, timezone

BASE=Path.home()/"ct-ai/v15-master"
LIVE=Path.home()/"cartoon-tamilan-v14-social-test"
# name, accent, ink, visual treatment, composition family
DESIGNS=[
 ("cinematic", "#ffd37c", "#111827", "film", "stack"),
 ("romance", "#ffd0e5", "#291a31", "soft", "stack"),
 ("action", "#ffb15f", "#20151a", "punch", "split"),
 ("fantasy", "#e7c88c", "#171b2d", "film", "frame"),
 ("horror", "#ff8888", "#15131a", "dark", "split"),
 ("scifi", "#80e6ff", "#102635", "cool", "frame"),
 ("comedy", "#ffe486", "#18313d", "bright", "stack"),
 ("adventure", "#a8e9b6", "#142c25", "warm", "split"),
 ("mystery", "#c7b8ff", "#211d36", "dark", "frame"),
 ("episode_spotlight", "#ffffff", "#151b28", "natural", "stack"),
]
def utc():return datetime.now(timezone.utc).isoformat()
def read(p):return json.loads(p.read_text(encoding="utf-8"))
def source_bundle(base=None):
    base=Path(base or BASE).resolve()
    candidates=[]
    for folder in base.glob("all-platform-sample-*"):
        work=(folder/"story").resolve()
        if not work.is_dir() or not work.is_relative_to(base):continue
        # Pipeline writes story/<date>/<story-key>/manifest.json.
        # Prefer the recorded manifest paths rather than assuming nesting.
        paths=set(work.glob("*/manifest.json")) | set(work.glob("*/*/manifest.json"))
        try:
            preview=read(work/"image_post_preview.json")
            for name in preview.get("story_manifests",[]):
                if isinstance(name,str):paths.add(work/name)
        except (OSError,ValueError,TypeError):pass
        for p in paths:
            try:
                p=p.resolve(strict=True)
                if not p.is_relative_to(work) or not p.is_file():continue
                m=read(p)
                art=(p.parent/m["source_artwork"]).resolve(strict=True)
                if not art.is_relative_to(p.parent) or not art.is_file():continue
                if art.suffix.lower() not in {".jpg",".jpeg",".png",".webp"}:continue
                if m.get("published") is not False:continue
                if not m.get("story",{}).get("title"):continue
                candidates.append((p.stat().st_mtime,p,m,art))
            except (OSError,ValueError,KeyError,TypeError):continue
    if not candidates:raise ValueError("No original artwork in recorded sample manifests or dated story directories")
    return max(candidates,key=lambda v:v[0])[1:]
def labels(story):
    from ct_v14_episode_cards import episode_labels,readable
    import re
    series,badge=episode_labels(story)
    title=readable(story.get("title"))
    match=re.search(r"(?:எபிசோடு|எபிசோட்|அத்தியாயம்|episode|ep|பகுதி|part)\s*[:#._-]?\s*\d+\s*[:—–-]?\s*(.*)$",title,re.I)
    chapter=match.group(1).strip() if match else ""
    # Full source title retained in manifest, no artificial ellipsis.
    if chapter==series:chapter=""
    return series,badge,chapter
def render(art,story,kind,size,design,target):
    from PIL import Image,ImageOps,ImageDraw,ImageEnhance
    from ct_v15_visual import block,faces
    from ctos.creative import CTA_BY_KIND
    w,h=size
    name,accent,ink,treatment,family=design
    source=art.convert("RGB")
    factors={"film":(1.08,1.06,1.0),"soft":(.95,1.04,1.03),"punch":(1.20,1.14,.98),
             "dark":(1.12,.85,.88),"cool":(1.10,1.02,1.0),"bright":(1.02,1.20,1.04),
             "warm":(1.07,1.13,1.01),"natural":(1.,1.,1.)}
    contrast,sat,light=factors[treatment]
    source=ImageEnhance.Brightness(ImageEnhance.Color(ImageEnhance.Contrast(source).enhance(contrast)).enhance(sat)).enhance(light)
    canvas=Image.new("RGBA",size,ink);d=ImageDraw.Draw(canvas)
    series,badge,chapter=labels(story)
    tall=h/w>1.65
    landscape=w/h>1.25
    margin=round(min(w,h)*.055)
    safe_right=round(w*(.82 if tall else .95))
    safe_bottom=round(h*(.82 if tall else .96))
    safe_top=round(h*(.12 if tall else .035))
    unit=min(w,h)
    def tile(value,width,height,start,lines,color="white",min_pts=20):
        return block(value,faces(False),width,height,start,lines,color=color,min_pts=min_pts)[0]
    # Different editorial families: split landscape, framed portrait, stacked portrait.
    split=landscape and (family=="split" or kind=="youtube_thumbnail")
    if split:
        ax=round(w*.45); ay=safe_top; aw=w-ax-margin; ah=safe_bottom-ay
        tx=margin; tw=ax-margin*2; top=safe_top; bottom=safe_bottom
    else:
        ax=margin if family=="frame" else 0
        ay=safe_top if family=="frame" or tall else 0
        aw=(w-margin*2) if family=="frame" else w
        # Keep image and title adjacent; allocate the rest to text deliberately.
        ah=round(h*(.49 if tall else .49 if landscape else .53))
        tx=margin;tw=safe_right-tx;top=ay+ah+margin//2;bottom=safe_bottom
    # Protect all visible original characters. For near-matching aspect ratios
    # a mild crop is allowed; otherwise use contain and a solid editorial frame.
    box_ratio=aw/ah;src_ratio=source.width/source.height
    crop_ratio=min(box_ratio/src_ratio,src_ratio/box_ratio)
    fitted=ImageOps.fit(source,(aw,ah)) if crop_ratio>=.90 else ImageOps.contain(source,(aw,ah),Image.Resampling.LANCZOS)
    px=ax+(aw-fitted.width)//2
    py=ay+(ah-fitted.height)//2 if split else ay+ah-fitted.height
    canvas.paste(fitted,(px,py))
    if family=="frame":d.rectangle((ax-2,ay-2,ax+aw+1,ay+ah+1),outline=accent,width=max(2,unit//250))
    if family=="split" and not split:d.rectangle((0,ay+ah,w,ay+ah+max(3,unit//120)),fill=accent)
    if name=="episode_spotlight":d.rectangle((tx,top,tx+max(5,unit//100),bottom),fill=accent);tx+=unit//50;tw-=unit//50
    if not split and family=="frame":top+=margin//3
    room=bottom-top
    gap=max(4,round(unit*.010))
    if room<unit*.20:raise ValueError("Insufficient safe text area")
    footer_text=CTA_BY_KIND[kind]+" | CARTOON TAMILAN" if kind not in {"youtube_thumbnail","youtube_short"} else "CARTOON TAMILAN OFFICIAL"
    footer=tile(footer_text,tw,round(room*.18),max(24,round(unit*.027)),2,accent,16)
    badge_img=tile(badge,tw,round(room*.22),max(26,round(unit*(.065 if name=="episode_spotlight" else .045))),2,accent,18)
    remaining=room-footer.height-badge_img.height-gap*3
    if remaining<unit*.08:raise ValueError("Insufficient title room")
    ch=None
    if chapter:
        # Prefer complete chapter name; if too long reject rather than cut it.
        ch=tile(chapter,tw,round(remaining*.42),max(25,round(unit*.040)),3,"white",20)
        remaining-=ch.height+gap
    head=tile(series,tw,remaining,max(30,round(unit*(.082 if split else .068))),4,"white",24)
    order=[head,badge_img] if name in {"romance","fantasy","mystery"} else [badge_img,head]
    if ch is not None:order.append(ch)
    y=top
    for im in order:
        if y+im.height>bottom-footer.height-gap:raise ValueError("Text overlap")
        canvas.alpha_composite(im,(tx,y));y+=im.height+gap
    canvas.alpha_composite(footer,(tx,bottom-footer.height))
    target.parent.mkdir(parents=True,exist_ok=True)
    canvas.convert("RGB").save(target,quality=93,subsampling=0)
    with Image.open(target) as im:
        if im.size!=size or im.format!="JPEG":raise ValueError("Image QA failed")
        im.verify()
    return {"file":str(target),"template":name,"platform_format":kind,"dimensions":[w,h],
            "sha256":hashlib.sha256(target.read_bytes()).hexdigest(),"source_title":story["title"],
            "series":series,"episode":badge,"chapter":chapter,"art_crop_fraction":round(1-crop_ratio,3) if crop_ratio>=.9 else 0,
            "artwork_reused":True,"technical_gate":"pass","subjective_approval":False,"published":False}
def news_matrix(folder):
    from importlib.util import spec_from_file_location,module_from_spec
    from contextlib import closing
    import sqlite3
    from ct_v22_official_visuals import official_records,permitted_photos,official_plan,POSTER,OTHER
    from ct_v15_tamil_news import script
    spec=spec_from_file_location("matrix_v30",BASE/"studio-v30.py")
    studio=module_from_spec(spec);spec.loader.exec_module(studio)
    results={name:{"template":name,"status":"hold_no_matching_approved_news"} for name in studio.LAYOUTS}
    p=LIVE/"data/v14_news.sqlite3"
    with closing(sqlite3.connect(p.resolve().as_uri()+"?mode=ro",uri=True,timeout=5)) as db:
        db.row_factory=sqlite3.Row
        rows=db.execute("SELECT * FROM items ORDER BY published_at DESC LIMIT 40").fetchall()
    attempted=set()
    for row in rows:
        item=dict(row)
        kind=None
        try:
            item["tamil_script"]=script(item)
            kind=studio.route(item)["template"]
            if kind in attempted:continue
            roles={r["role"] for r in official_records(item)}
            if not (roles&POSTER and roles&OTHER):continue
            attempted.add(kind)
            plan=official_plan(permitted_photos(item,[]))
            output=studio.render(item,plan,folder/"news"/kind)
            results[kind]={"template":kind,"status":"draft_rendered","file":output["file"],
                           "source_link":item["source_link"],"published":False}
        except Exception as e:
            if kind in attempted and results[kind]["status"]!="draft_rendered":
                results[kind]={"template":kind,"status":"hold_render_error","error_type":type(e).__name__}
    return results

def main():
    from PIL import Image,ImageOps
    a=read(BASE/"activation-report.json")
    source=Path(a["source"]).resolve(strict=True)
    if source.name!="source" or not source.is_relative_to(BASE.resolve()):raise ValueError("Invalid active source")
    os.chdir(LIVE);sys.path.insert(0,str(source));sys.dont_write_bytecode=True
    from ctos.creative import SIZES
    p,m,artfile=source_bundle()
    disk=shutil.disk_usage(BASE)
    if disk.free<5*1024**3:raise ValueError("Storage HOLD")
    folder=Path(tempfile.mkdtemp(prefix="story-design-matrix-",dir=BASE))
    result={"created_at":utc(),"source_manifest":str(p),"source_artwork":str(artfile),"story":m["story"]["title"],
            "expected":len(DESIGNS)*len(SIZES),"results":[],"published":False,"art_generation_tested":False}
    with Image.open(artfile) as im:art=ImageOps.exif_transpose(im).convert("RGB")
    for design in DESIGNS:
        for kind,size in SIZES.items():
            try:
                row=render(art,m["story"],kind,size,design,folder/design[0]/(kind+".jpg"))
            except Exception as e:
                row={"template":design[0],"platform_format":kind,"technical_gate":"hold","error_type":type(e).__name__}
            result["results"].append(row)
        print("DESIGN_TEST",design[0],sum(r["technical_gate"]=="pass" for r in result["results"] if r["template"]==design[0]),"/",len(SIZES),flush=True)
    result["passed"]=sum(r["technical_gate"]=="pass" for r in result["results"])
    result["unique_render_hashes"]=len({r["sha256"] for r in result["results"] if "sha256" in r})
    result["held"]=result["expected"]-result["passed"]
    try:
        result["news_designs"]=news_matrix(folder)
    except Exception as e:
        result["news_designs"]={"status":"hold","error_type":type(e).__name__}
    # One contact sheet per platform lets the user compare all ten without
    # opening each individual image; held cells are labelled, not hidden.
    from PIL import ImageDraw
    sheets=folder/"comparison";sheets.mkdir()
    for kind,size in SIZES.items():
        cellw=240;cellh=round(cellw*size[1]/size[0])
        sheet=Image.new("RGB",(cellw*2+30,(cellh+32)*5+10),"#151922")
        d=ImageDraw.Draw(sheet)
        for idx,design in enumerate(DESIGNS):
            x=10+(idx%2)*(cellw+10);y=10+(idx//2)*(cellh+32)
            row=next(r for r in result["results"] if r["template"]==design[0] and r["platform_format"]==kind)
            d.text((x,y),design[0]+" / "+row["technical_gate"],fill="white")
            if row["technical_gate"]=="pass":
                with Image.open(row["file"]) as image:
                    sheet.paste(ImageOps.contain(image,(cellw,cellh)),(x,y+20))
        sheet.save(sheets/(kind+".jpg"),quality=88)
    result["finished_at"]=utc()
    report=folder/"report.json";report.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
    archive=BASE/"Story_10_Designs.zip"
    temporary=folder/"export.zip"
    with zipfile.ZipFile(temporary,"w",compression=zipfile.ZIP_STORED) as z:
        z.write(report,"report.json")
        for sheet in sheets.glob("*.jpg"):z.write(sheet,str(sheet.relative_to(folder)))
        for row in result["results"]:
            if row["technical_gate"]=="pass":
                file=Path(row["file"]);z.write(file,str(file.relative_to(folder)))
        for row in result["news_designs"].values():
            if isinstance(row,dict) and row.get("status")=="draft_rendered":
                file=Path(row["file"]);z.write(file,str(file.relative_to(folder)))
    os.replace(temporary,archive)
    print(json.dumps({"status":"DESIGN_MATRIX_FINISHED","expected":result["expected"],"passed":result["passed"],
        "held":result["held"],"unique_render_hashes":result["unique_render_hashes"],"archive":str(archive),"published":False}))
def self_test():
    assert len(DESIGNS)==10 and len({d[0] for d in DESIGNS})==10
    assert {d[4] for d in DESIGNS}=={"stack","split","frame"}
    with tempfile.TemporaryDirectory() as tmp:
        base=Path(tmp)
        work=base/"all-platform-sample-regression"/"story"
        dated=work/"2026-12-09"/"episode-test"
        dated.mkdir(parents=True)
        art=dated/"original.png";art.write_bytes(b"fixture")
        manifest=dated/"manifest.json"
        manifest.write_text(json.dumps({"source_artwork":"original.png","story":{"title":"fixture"},"published":False}))
        assert source_bundle(base)[2]==art.resolve()
        (work/"image_post_preview.json").write_text(json.dumps({"story_manifests":["2026-12-09/episode-test/manifest.json"]}))
        assert source_bundle(base)[0]==manifest.resolve()
        manifest.write_text(json.dumps({"source_artwork":"../../../outside.png","story":{"title":"fixture"},"published":False}))
        (work.parent/"outside.png").write_bytes(b"fixture")
        try:source_bundle(base)
        except ValueError:pass
        else:raise AssertionError("Escaping artwork accepted")
    print("DESIGN_MATRIX_CONFIG_PASS")
    print("DATED_MANIFEST_REGRESSION_PASS")
if __name__=="__main__":
    os.umask(0o077)
    p=argparse.ArgumentParser();p.add_argument("--self-test",action="store_true")
    if p.parse_args().self_test:self_test()
    else:main()
