"""Isolated SDXS calibration. No production changes or publication."""
import json, os, shutil, subprocess, tempfile, zipfile, fcntl, hashlib
from pathlib import Path
from PIL import Image, ImageOps, ImageFilter, ImageStat, ImageDraw

AI=Path.home()/"ct-ai"
BASE=AI/"v15-master"
def metrics(im):
    im=im.convert("L").resize((512,512),Image.Resampling.LANCZOS)
    core=im.crop((32,32,480,480))
    return {"contrast":round(ImageStat.Stat(core).stddev[0],3),
            "edge_detail":round(ImageStat.Stat(core.filter(ImageFilter.FIND_EDGES).crop((2,2,446,446))).stddev[0],3)}
def main():
    os.umask(0o077)
    prev=json.loads((BASE/"character-suite-report.json").read_text())
    folder=Path(prev["folder"]).resolve(strict=True)
    if not folder.is_relative_to(BASE.resolve()) or not folder.name.startswith("character-suite-"):
        raise ValueError("Invalid prior sample")
    reports=list(folder.rglob("character-report.json"))
    if len(reports)!=1:raise ValueError("Expected exactly one character report")
    old=json.loads(reports[0].read_text())
    reg=old["registry"]
    key=hashlib.sha256(reg["series_key"].encode()).hexdigest()[:32]
    ref=BASE/"character-drafts"/key/"master-reference.png"
    if hashlib.sha256(ref.read_bytes()).hexdigest()!=reg["reference_sha256"]:raise ValueError("Reference digest mismatch")
    cli=AI/"stable-diffusion.cpp/build/bin/sd-cli";model=AI/"models/sdxs.safetensors"
    if not os.access(cli,os.X_OK) or not model.is_file():raise ValueError("Missing engine/model")
    if shutil.disk_usage(BASE).free<8*1024**3:raise ValueError("Storage guard")
    out=Path(tempfile.mkdtemp(prefix="character-calibration-",dir=BASE))
    with Image.open(ref) as im:
        im.convert("RGB").save(out/"original-reference.png")
        ImageOps.fit(im.convert("RGB"),(512,512),method=Image.Resampling.LANCZOS).save(out/"reference-square.png")
    inp=out/"reference-square.png"
    with Image.open(inp) as im:baseline=metrics(im)
    h=subprocess.run([str(cli),"--help"],capture_output=True,text=True,timeout=30)
    helptext=h.stdout+h.stderr
    (out/"cli-help.txt").write_text(helptext)
    report={"status":"calibration_only","source_detail":baseline,"published":False,"identity_verified":False,
            "semantic_verified":False,"video_rendered":False,"models":[p.name for p in (AI/"models").glob("*") if p.is_file()],"tests":[]}
    prompt="sharp cinematic anime illustration, two adventurers, black-haired young man in blue gold armor and brown-haired young woman in lavender robes, expressive faces, detailed eyes, magical city, dramatic lighting, crisp line art"
    # Control checks the documented text-to-image configuration. Reference
    # modes are experimental and never imply character identity verification.
    plans=[("text-control",[])]
    if "--init-img" in helptext and "--strength" in helptext:
        mode=["--mode","img2img"] if "img2img" in helptext and "--mode" in helptext else []
        for strength in (0.45,0.75):
            plans.append(("reference-"+str(strength),mode+["--init-img",str(inp),"--strength",str(strength)]))
    else:report["reference_hold"]="CLI does not advertise reference input"
    files=[out/"original-reference.png",inp]
    with (AI/"image-test.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        for name,extra in plans:
            p=out/(name+".png");log=out/(name+".log")
            row={"test":name,"steps":1,"cfg":1,"seed":314159,"creative_approved":False}
            try:
                with log.open("w") as f:
                    subprocess.run([str(cli),"-m",str(model),"-p",prompt,"-W","512","-H","512","--cfg-scale","1","--steps","1","--seed","314159","-t","2","-o",str(p)]+extra,stdout=f,stderr=subprocess.STDOUT,timeout=360,check=True)
                with Image.open(p) as im:
                    im.load()
                    if im.size!=(512,512):raise ValueError("Unexpected dimensions")
                    row.update(metrics(im))
                row["detail_ratio"]=round(row["edge_detail"]/max(baseline["edge_detail"],0.001),3)
                row["technical_status"]="hold_blur_or_low_detail" if row["detail_ratio"]<0.55 or row["contrast"]<12 else "detail_screen_pass_only"
                files.append(p)
            except (OSError,ValueError,subprocess.SubprocessError) as e:
                row.update(technical_status="hold_engine_error",error_type=type(e).__name__)
            report["tests"].append(row)
            print(json.dumps(row),flush=True)
    report["status"]="calibration_finished_unapproved"
    p=out/"report.json";p.write_text(json.dumps(report,indent=2))
    sheet=Image.new("RGB",(512*2,560*((len(files)+1)//2)),"#151922");d=ImageDraw.Draw(sheet)
    for i,file in enumerate(files):
        x=(i%2)*512;y=(i//2)*560
        with Image.open(file) as im:
            shot=ImageOps.contain(im.convert("RGB"),(512,512));sheet.paste(shot,(x+(512-shot.width)//2,y+25))
        d.text((x+8,y+6),file.name,fill="white")
    sheet.save(out/"comparison.jpg",quality=92)
    temp=out/"export.zip"
    with zipfile.ZipFile(temp,"w") as z:
        for file in files+[p,out/"comparison.jpg"]:z.write(file,file.name)
        for file in out.glob("*.log"):z.write(file,file.name)
    archive=BASE/"Character_Engine_Calibration.zip"
    os.replace(temp,archive)
    print("CALIBRATION_ARCHIVE",archive,flush=True)
if __name__=="__main__":main()
