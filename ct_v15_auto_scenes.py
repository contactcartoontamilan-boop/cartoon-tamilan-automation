"""Opt-in local SDXS atmospheric cutaways for new V14 episode bundles.
No hosted generation, downloads, publishing or semantic quality claims.
"""
from __future__ import annotations
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from PIL import Image, ImageStat, ImageOps

AI = Path.home() / "ct-ai"
STYLES = {
    "fantasy": ("ancient temple courtyard", "misty forest", "mountain kingdom", "moonlit ruins", "glowing magical landscape", "golden dawn"),
    "action": ("stormy skyline", "dusty courtyard", "dramatic mountain pass", "shadowed architecture", "wind swept landscape", "sunrise horizon"),
    "romance": ("warm sunset city", "quiet garden", "soft rain on windows", "moonlit lake", "flower lined street", "golden morning"),
    "science": ("neon city", "virtual landscape", "futuristic corridor", "digital horizon", "abstract glowing network", "futuristic dawn"),
    "horror": ("misty forest", "dark corridor", "moonlit ruins", "stormy landscape", "shadowy village", "eerie dawn"),
    "comedy": ("sunny town", "colorful street", "bright garden", "playful interior", "warm city skyline", "sunlit park"),
}

def disk_guard(path):
    d = shutil.disk_usage(path)
    if d.free < 8 * 1024**3 or d.used / d.total >= .75:
        raise ValueError("V15 storage guard: need 8 GiB free and below 75% usage")

def digest(s):
    return hashlib.sha256(s.encode("utf-8")).hexdigest()

def verify(p):
    if p.is_symlink() or not p.is_file():
        raise ValueError("Missing or unsafe local image")
    with Image.open(p, formats=("PNG",)) as im:
        im.load()
        if im.size != (512,512) or ImageStat.Stat(im.convert("L")).stddev[0] < 12:
            raise ValueError("Local image dimensions or contrast failed")
        from ct_v15_creative_review import visual_signature
        return visual_signature(ImageOps.fit(im.convert("RGB"),(1920,1080)))

def local_cutaways(story_url, cues, theme, target, existing=None):
    """Preserve exact-cue imported artwork. Fill missing cues with atmospheric art.
    Images are genre-inspired, not literal plot or character depictions.
    Cache is bundle-local and keyed to the exact source cues and profile.
    """
    existing = dict(existing or {})
    missing = [i for i in range(1,len(cues)+1) if i not in existing]
    if not missing:
        return existing
    cli = AI / "stable-diffusion.cpp/build/bin/sd-cli"
    model = AI / "models/sdxs.safetensors"
    if not os.access(cli, os.X_OK) or not model.is_file():
        raise ValueError("V15 local SDXS engine/model unavailable")
    target = Path(target)
    disk_guard(target)
    key = digest(json.dumps([story_url,cues,theme,"sdxs-512-2t-perceptual-v2"],ensure_ascii=False))
    folder = target / "local-scenes" / key[:24]
    folder.mkdir(parents=True,exist_ok=True)
    style = STYLES.get(theme, STYLES["fantasy"])
    count = min(len(missing),len(style))
    images = []
    seen = set()
    with (AI/"image-test.lock").open("a") as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("V15 local image engine busy; defer this bundle")
        for j, scene in enumerate(style[:count]):
            disk_guard(target)
            output = folder / f"mood-{j+1}.png"
            try:
                sig = verify(output)
                if any((sig ^ prior).bit_count() <= 9 for prior in seen):
                    raise ValueError("Duplicate cached scene")
            except (OSError,ValueError):
                prompt = ("Cinematic detailed atmospheric film environment, "+scene+
                          ", natural lighting, layered depth, landscape composition, "
                          "no people, no letters, no watermark")
                # One retry on timeout, invalid image or exact duplicate.
                for attempt in range(2):
                    seed = (int(key[:7],16)+j*17+attempt) % 2147483647
                    with tempfile.TemporaryDirectory(dir=folder) as tmp:
                        p = Path(tmp)/"scene.png"
                        try:
                            subprocess.run([str(cli),"-m",str(model),"-p",prompt,
                                "-W","512","-H","512","--cfg-scale","1","--steps","1",
                                "--seed",str(seed),"-t","2","-o",str(p)],
                                stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                                timeout=150,check=True)
                            sig=verify(p)
                            if any((sig ^ prior).bit_count() <= 9 for prior in seen):
                                raise ValueError("Exact duplicate scene")
                            p.replace(output)
                            break
                        except (OSError,ValueError,subprocess.SubprocessError):
                            if attempt == 1:
                                raise ValueError("V15 local scene generation failed after retry")
            seen.add(sig)
            images.append(output.resolve())
    # Rotate through cutaways every two cues; preserve exact registered scenes.
    # The renderer also distributes long-video cutaways by elapsed time.
    for i in missing:
        existing[i] = images[((i-1)//2) % len(images)]
    return existing

def technical_gate(reel, full, target, *, instagram=None, youtube_short=None):
    """Hold a new bundle for technical errors or warnings; never approve semantics."""
    from ct_v15_creative_review import video_review
    target = Path(target)
    disk_guard(target)
    qa = target / "v15-qa"
    qa.mkdir(exist_ok=True)
    report = {}
    videos = [("reel", reel, False,9/16),("full_episode", full, True,16/9)]
    if instagram is not None:
        videos.append(("instagram_feed_video",instagram,False,4/5))
    if youtube_short is not None:
        videos.append(("youtube_short",youtube_short,False,9/16))
    for name, path, is_full, aspect in videos:
        q = video_review(Path(path), {}, qa, name, is_full, aspect=aspect)
        report[name] = q
    hold = any(q.get("errors") or q.get("warnings") for q in report.values())
    payload = {"technical_gate":"hold" if hold else "pass",
               "semantic_approval":False, "videos":report}
    p=qa/"report.json"
    temp=p.with_suffix(".tmp")
    temp.write_text(json.dumps(payload,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    temp.replace(p)
    if hold:
        raise ValueError("V15 technical quality gate HOLD; see v15-qa/report.json")
    return payload
