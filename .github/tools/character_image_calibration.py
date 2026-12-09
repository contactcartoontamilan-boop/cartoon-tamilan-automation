"""Isolated image-engine calibration. No publishing, queue writes, model downloads or video renders."""
import argparse, fcntl, json, os, shutil, subprocess, tempfile, zipfile
from pathlib import Path
from PIL import Image, ImageOps, ImageFilter, ImageStat, ImageChops, ImageDraw

AI=Path.home()/"ct-ai"
BASE=AI/"v15-master"

def detail(im):
    # Relative high-frequency residual at a common resolution; only a blur proxy.
    gray=ImageOps.fit(im.convert("L"),(384,384),method=Image.Resampling.LANCZOS)
    return ImageStat.Stat(ImageChops.difference(gray,gray.filter(ImageFilter.GaussianBlur(2)))).mean[0]

def self_test():
    im=Image.new("RGB",(384,384),"#ffffff")
    d=ImageDraw.Draw(im)
    for x in range(0,384,16):d.rectangle((x,0,x+7,383),fill="black")
    assert detail(im.filter(ImageFilter.GaussianBlur(10)))<detail(im)*.25
    print("BLUR_PROXY_REGRESSION_PASS")

def run():
    os.umask(0o077)
    if shutil.disk_usage(BASE).free<8*1024**3:raise SystemExit("HOLD_STORAGE")
    report=json.loads((BASE/"character-suite-report.json").read_text())
    root=Path(report["folder"]).resolve(strict=True)
    if not root.is_relative_to(BASE.resolve()):raise ValueError("Unsafe prior sample path")
    if report.get("status")!="sample_attempt_finished":raise SystemExit("HOLD_SAMPLE_NOT_FINISHED")
    refs=list(root.rglob("character-drafts/reference-input.png"))
    if len(refs)!=1 or not refs[0].resolve().is_relative_to(root):raise SystemExit("HOLD_REFERENCE_NOT_FOUND")
    out=Path(tempfile.mkdtemp(prefix="image-calibration-",dir=BASE))
    with Image.open(refs[0]) as im:
        ref=im.convert("RGB");ref.save(out/"reference.png")
    reference_detail=detail(ref)
    results={"reference_detail":round(reference_detail,3),"tests":[],"identity_verified":False,
             "scene_semantics_verified":False,"quality_approved":False,"published":False}
    def inspect(p,label):
        with Image.open(p) as im:
            im.load(); score=detail(im)
            row={"file":p.name,"test":label,"size":list(im.size),"detail":round(score,3),
                 "relative_detail":round(score/max(reference_detail,.01),3),
                 "blur_proxy":"hold_low_detail" if score<max(1.5,reference_detail*.35) else "detail_only_pass",
                 "identity_verified":False,"creative_approved":False}
        results["tests"].append(row);print(json.dumps(row),flush=True)
    for p in sorted(refs[0].parent.glob("scene-*.png")):
        if p.resolve().is_relative_to(root) and p.is_file():
            dest=out/("old-"+p.name)
            shutil.copyfile(p,dest)
            try:inspect(dest,"previous_failed_run")
            except (ValueError,OSError):results["tests"].append({"file":dest.name,"status":"hold_decode"})
    cli=AI/"stable-diffusion.cpp/build/bin/sd-cli"
    model=AI/"models/sdxs.safetensors"
    results["local_model_candidates"]=[p.name for p in (AI/"models").glob("*.safetensors") if p.is_file()]
    prompt=("Detailed sharp anime fantasy cinematic illustration, two clearly visible young adult adventurers, "
            "black haired male wearing navy blue gold trimmed armor and long light brown haired female wearing "
            "pink lavender robes, expressive eyes, talking in a magical forest, crisp clean line art, "
            "coherent lighting, no words, no watermark")
    # SDXS is a one-step text-to-image distilled model. This is not identity conditioning.
    with (AI/"image-test.lock").open("a") as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise SystemExit("HOLD_IMAGE_ENGINE_BUSY")
        for seed in (42,123):
            p=out/f"sdxs-native-{seed}.png"
            try:
                with (out/f"engine-{seed}.log").open("w") as log:
                    subprocess.run([str(cli),"-m",str(model),"-p",prompt,"-W","512","-H","512",
                                    "--cfg-scale","1","--steps","1","--seed",str(seed),"-t","2","-o",str(p)],
                                   stdout=log,stderr=subprocess.STDOUT,timeout=420,check=True)
                inspect(p,"native_text_to_image_unconditioned")
            except (OSError,ValueError,subprocess.SubprocessError) as e:
                results["tests"].append({"test":"native_text_to_image_unconditioned","seed":seed,
                                         "status":"hold_engine","error_type":type(e).__name__})
    results["status"]="calibration_finished_not_identity_approved"
    results["next_gate"]="Use a compatible reference-conditioned model and verify named character identity before video generation"
    (out/"report.json").write_text(json.dumps(results,indent=2),encoding="utf-8")
    archive=BASE/"Character_Image_Calibration.zip"
    with zipfile.ZipFile(out/"export.zip","w") as z:
        z.write(out/"report.json","report.json")
        for p in out.glob("*.png"):z.write(p,p.name)
    os.replace(out/"export.zip",archive)
    print("IMAGE_CALIBRATION_ARCHIVE",archive,flush=True)

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--self-test",action="store_true")
    if p.parse_args().self_test:self_test()
    else:run()
