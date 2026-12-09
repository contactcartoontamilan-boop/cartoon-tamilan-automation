"""Draft-only character reference and end-to-end creative test overlay.
Never changes production source, live queues, cron or publishing approval.
"""
import hashlib, json, os, re, shutil, subprocess, tempfile, fcntl
from pathlib import Path
from datetime import datetime,timezone
from PIL import Image, ImageOps, ImageStat

AI=Path.home()/"ct-ai"
BASE=AI/"v15-master"
REG=BASE/"character-drafts"
RULES=[
 ("combat",("போர்","சண்டை","தாக்க","வாள்","எதிரி","fight","battle"),"dynamic action stance, tense expression, dramatic lighting"),
 ("fear",("பயம்","அச்ச","நடுங்க","அதிர்ச்சி","shock","fear"),"anxious expression, tense cinematic close framing"),
 ("sadness",("கண்ணீர்","சோகம்","அழுத","வருத்த","sad","cry"),"sad expression, quiet emotional lighting"),
 ("affection",("காதல்","அன்பு","புன்னகை","சிரித்த","love","smile"),"warm expressive faces, gentle cinematic light"),
 ("discovery",("ரகசிய","ஒளி","புதிர்","கண்ட","ஆராய","portal","secret","discover"),"curious expression, investigative pose, mysterious lighting"),
 ("dialogue",("கேட்ட","சொன்ன","கூறி","பேச","என்ற","said","asked"),"conversational pose, expressive faces, medium cinematic shot"),
]
def digest(v):return hashlib.sha256(v.encode("utf-8")).hexdigest()
def read(p):return json.loads(p.read_text(encoding="utf-8"))
def save(p,data):
    p.parent.mkdir(parents=True,exist_ok=True)
    fd,name=tempfile.mkstemp(dir=p.parent,prefix=".draft-")
    try:
        with os.fdopen(fd,"w",encoding="utf-8") as f:json.dump(data,f,ensure_ascii=False,indent=2)
        os.replace(name,p)
    finally:
        if os.path.exists(name):os.unlink(name)
def classify(text):
    value=text.casefold()
    for label,words,prompt in RULES:
        if any(w in value for w in words):return label,prompt
    return "neutral","natural character expression, cinematic medium shot"
def manifest_for(root,url):
    preview=read(root/"image_post_preview.json")
    for rel in preview.get("story_manifests",[]):
        p=(root/rel).resolve(strict=True)
        if not p.is_relative_to(root.resolve()):continue
        m=read(p)
        if m.get("story",{}).get("link")==url:
            art=(p.parent/m["source_artwork"]).resolve(strict=True)
            if art.is_relative_to(root.resolve()) and art.is_file():return m["story"],art
    raise ValueError("Missing owned source artwork for character draft")
def registry(story,art):
    # Store an unassigned group reference, not invented names or approved identities.
    key=story.get("parent_url") or story.get("parent_title")
    if not isinstance(key,str) or not key.strip():raise ValueError("Series identity missing")
    root=REG/digest(key)[:32];root.mkdir(parents=True,exist_ok=True)
    p=root/"registry.json";ref=root/"master-reference.png"
    with (root/"registry.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        if p.exists():
            data=read(p)
            if data["series_key"]!=key or hashlib.sha256(ref.read_bytes()).hexdigest()!=data["reference_sha256"]:raise ValueError("Character reference mismatch")
            return data,ref
        with Image.open(art) as im:
            im=ImageOps.exif_transpose(im).convert("RGB")
            im.thumbnail((1536,1536));im.save(ref)
        data={"series_key":key,"source_chapter":story["link"],"reference_sha256":hashlib.sha256(ref.read_bytes()).hexdigest(),
              "identity_status":"unassigned_cover_reference","character_roles_verified":False,"approved":False,
              "note":"Stable group artwork only. Individual hero/heroine names, face mapping and later costume changes require evidence."}
        save(p,data)
        return data,ref
def local_cutaways(story_url,cues,theme,target,existing=None):
    target=Path(target).resolve()
    root=target.parent.parent
    out=target/"character-drafts";out.mkdir(exist_ok=True)
    report={"story":story_url,"status":"running","identity_verified":False,"scene_semantics_verified":False,"publish_allowed":False,"scenes":[]}
    save(out/"character-report.json",report)
    try:
        story,art=manifest_for(root,story_url)
        reg,ref=registry(story,art)
        report["registry"]=reg
        cli=AI/"stable-diffusion.cpp/build/bin/sd-cli"
        model=AI/"models/sdxs.safetensors"
        if not os.access(cli,os.X_OK) or not model.is_file():raise ValueError("Character draft engine missing")
        result=subprocess.run([str(cli),"--help"],capture_output=True,text=True,timeout=30)
        helptext=result.stdout+result.stderr
        if "--init-img" not in helptext or "--strength" not in helptext:raise ValueError("Reference-conditioned image generation unsupported")
        original=dict(existing or {})
        # Keep imported exact scene assets. Generate up to 8 contiguous narrative
        # groups. This is an explicit bounded preview, not one image per cue.
        mapping=dict(original);missing=[i for i in range(1,len(cues)+1) if i not in mapping]
        groups=[missing[j*len(missing)//min(8,len(missing)):(j+1)*len(missing)//min(8,len(missing))] for j in range(min(8,len(missing)))] if missing else []
        with (AI/"image-test.lock").open("a") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            # Preserve original composition as reference. SDXS may still alter identities.
            init=out/"reference-input.png"
            with Image.open(ref) as im:
                ImageOps.pad(im.convert("RGB"),(768,512),color="#17202c").save(init)
            used=set()
            for j,ids in enumerate(groups,1):
                disk=shutil.disk_usage(target)
                if disk.free<8*1024**3 or disk.used/disk.total>=.75:raise ValueError("Storage guard")
                text=" ".join(cues[i-1] for i in ids)
                label,action=classify(text)
                prompt=("Cinematic character-driven illustration, preserve the exact reference cast, faces, hair, clothing and art style, "+action+
                        ", detailed coherent scene, subjects clearly visible, no text, no watermark")
                output=out/f"scene-{j:02d}.png"
                for retry in range(2):
                    seed=int(digest(story_url+str(j)+str(retry))[:7],16)
                    try:
                        subprocess.run([str(cli),"-m",str(model),"-p",prompt,"--init-img",str(init),"--strength","0.45",
                                        "-W","768","-H","512","--cfg-scale","1","--steps","4","--seed",str(seed),"-t","2","-o",str(output)],
                                       stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=360,check=True)
                        with Image.open(output) as im:
                            im.load()
                            if im.size!=(768,512) or ImageStat.Stat(im.convert("L")).stddev[0]<12:raise ValueError("Image technical gate")
                            from ct_v15_creative_review import visual_signature
                            sig=visual_signature(im.convert("RGB"))
                        if any((sig^prev).bit_count()<=9 for prev in used):raise ValueError("Near duplicate")
                        used.add(sig);break
                    except (ValueError,OSError,subprocess.SubprocessError):
                        if retry==1:raise ValueError("Reference scene generation failed")
                for i in ids:mapping[i]=output.resolve()
                report["scenes"].append({"image":str(output),"cue_indexes":ids,"source_cues":[cues[i-1] for i in ids],
                                         "emotion_candidate":label,"prompt":prompt,"identity_verified":False,"semantic_verified":False})
                save(out/"character-report.json",report)
                print("CHARACTER_DRAFT",j,"/",len(groups),label,flush=True)
        report["status"]="drafts_generated_unverified"
        report["mapped_cues"]=len(mapping)
        report["imported_scene_count"]=len(original)
        save(out/"character-report.json",report)
        return mapping
    except Exception as e:
        report["status"]="hold";report["error_type"]=type(e).__name__
        report["reason"]=str(e) if isinstance(e,ValueError) else "inspect local engine"
        save(out/"character-report.json",report)
        raise
def self_test():
    assert classify("அவள் பயத்தில் நடுங்கினாள்")[0]=="fear"
    assert classify("அவன் வாள் எடுத்தான்")[0]=="combat"
    assert classify("அவன் பேச ஆரம்பித்தான்")[0]=="dialogue"
    print("CHARACTER_DRAFT_RULES_PASS")
