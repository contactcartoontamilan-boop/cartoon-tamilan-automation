"""Download bounded source-image candidates for private inspection, never approve/publish."""
import argparse, io, json, os, sqlite3, sys, tempfile, zipfile
from datetime import datetime, timezone
from pathlib import Path
from PIL import Image, ImageOps, ImageDraw

BASE=Path.home()/"ct-ai/v15-master"
LIVE=Path.home()/"cartoon-tamilan-v14-social-test"

def read(p):
    return json.loads(p.read_text(encoding="utf-8"))

def sheet(images):
    w=1080
    h=320*((len(images)+2)//3)
    canvas=Image.new("RGB",(w,max(h,320)), "#17212e")
    draw=ImageDraw.Draw(canvas)
    for i,(im,label) in enumerate(images):
        x=(i%3)*360;y=(i//3)*320
        tile=ImageOps.contain(im,(340,270))
        canvas.paste(tile,(x+(360-tile.width)//2,y+8))
        draw.text((x+12,y+286),label,fill="white")
    return canvas

def self_test():
    im=Image.new("RGB",(1200,800))
    assert sheet([(im,"candidate 1")]*4).size==(1080,640)
    print("PRIVATE_VISUAL_EXPORT_SELF_TEST_PASS")

def run():
    os.umask(0o077)
    a=read(BASE/"activation-report.json")
    source=Path(a["source"]).resolve(strict=True)
    if not source.is_relative_to(BASE.resolve()):raise ValueError("Invalid active source")
    sys.path.insert(0,str(source))
    from ct_v14_news_photos import _read
    from ct_v15_tamil_news import script
    root=LIVE/"data/v22_visual_discovery"
    reports=sorted(root.glob("*.json"),key=lambda p:p.stat().st_mtime,reverse=True)[:15]
    if not reports:raise SystemExit("HOLD_NO_DISCOVERY_REPORTS")
    output=BASE/"Anime_HD_Review.zip"
    index={"created_at":datetime.now(timezone.utc).isoformat(),"release":a.get("integrated_release"),
           "published":False,"rights_approved":False,"series":[],"translation_samples":[]}
    tr=Path.home()/"ct-ai/free-stack/translation/translation-report.json"
    if tr.is_file():index["translation_samples"]=read(tr).get("samples",[])
    total=0
    with tempfile.TemporaryDirectory(dir=BASE,prefix="anime-review-") as tmp:
        archive=Path(tmp)/"export.zip"
        with zipfile.ZipFile(archive,"w",compression=zipfile.ZIP_DEFLATED) as z:
            for n,p in enumerate(reports,1):
                report=read(p)
                entry={"title":report.get("series_title"),"source_link":report.get("source_link"),
                       "candidates":[],"translation":None}
                folder=f"series-{n:02d}"
                dbpath=LIVE/"data/v14_news.sqlite3"
                with sqlite3.connect(dbpath.resolve().as_uri()+"?mode=ro",uri=True) as db:
                    db.row_factory=sqlite3.Row
                    row=db.execute("SELECT * FROM items WHERE source_link=?",(entry["source_link"],)).fetchone()
                    if row:
                        try:entry["translation"]=script(dict(row))
                        except (ValueError,KeyError,TypeError):pass
                thumbs=[]; seen=set()
                for c in report.get("candidates",[])[:12]:
                    if not isinstance(c,dict) or not isinstance(c.get("url"),str) or c["url"] in seen:continue
                    if total>=60:break
                    seen.add(c["url"]);total+=1
                    record=dict(c,publish_approved=False,identity_verified=False)
                    entry["candidates"].append(record)
                    try:
                        raw,final=_read(c["url"],photo=True)
                        with Image.open(io.BytesIO(raw)) as src:
                            if src.width*src.height>30_000_000:raise ValueError("pixel limit")
                            im=ImageOps.exif_transpose(src).convert("RGB")
                        record["actual_size"]=list(im.size)
                        record["hd_dimensions"]=max(im.size)>=1080 and min(im.size)>=540
                        record["final_url"]=final
                        im.thumbnail((1400,1400),Image.Resampling.LANCZOS)
                        buf=io.BytesIO();im.save(buf,"JPEG",quality=87)
                        name=f"{folder}/candidate-{len(entry['candidates']):02d}.jpg"
                        z.writestr(name,buf.getvalue())
                        record["preview_file"]=name
                        thumbs.append((im.copy(),f"{len(entry['candidates']):02d} | {record['actual_size'][0]}x{record['actual_size'][1]} | UNREVIEWED"))
                    except Exception as exc:
                        record["download_error"]=type(exc).__name__
                if thumbs:
                    buf=io.BytesIO();sheet(thumbs).save(buf,"JPEG",quality=90)
                    z.writestr(folder+"/contact-sheet.jpg",buf.getvalue())
                z.writestr(folder+"/source-and-review.json",json.dumps(entry,ensure_ascii=False,indent=2))
                index["series"].append(entry)
                print("REVIEW_SERIES",n,"downloaded",len(thumbs),"title",entry["title"],flush=True)
            z.writestr("review-report.json",json.dumps(index,ensure_ascii=False,indent=2))
        os.replace(archive,output)
    print("PRIVATE_REVIEW_ZIP",output,flush=True)
    print("RENDERED_PREVIEWS",sum("preview_file" in c for s in index["series"] for c in s["candidates"]),flush=True)
    print("PUBLISH_APPROVED false; production and queue unchanged",flush=True)

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--self-test",action="store_true")
    if p.parse_args().self_test:self_test()
    else:run()
