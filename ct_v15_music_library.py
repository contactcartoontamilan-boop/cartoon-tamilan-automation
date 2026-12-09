"""Offline selection of documented licensed tracks, otherwise original music.
No copyrighted song scraping, streaming extraction or claimed trend rankings.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
from datetime import datetime, timezone, timedelta
from urllib.parse import urlsplit

def family(text):
    value=str(text).casefold()
    if re.search(r"tamil|தமிழ்|தமிழ|kollywood|கோலிவுட்",value):return "tamil"
    if re.search(r"india|indian|bollywood|hindi|telugu|malayalam|இந்திய|இந்தி",value):return "indian"
    if re.search(r"hollywood|disney|pixar|dreamworks|illumination|warner",value):return "hollywood"
    if re.search(r"donghua|டோங்ஹுவா|bilibili|tencent|chinese animation",value):return "donghua"
    if re.search(r"anime|அனிமே|crunchyroll|aniplex|japanese animation",value):return "anime"
    return "cinematic"

def trend_priority(entry, now=None):
    """Use optional recent, documented trend rank only; never invent popularity."""
    now=now or datetime.now(timezone.utc)
    try:
        signal=entry["trend_evidence"]
        url=urlsplit(signal["source_url"])
        stamp=datetime.fromisoformat(signal["observed_at"])
        rank=signal["rank"]
        if (url.scheme!="https" or not url.hostname or stamp.tzinfo is None or
            not isinstance(rank,int) or isinstance(rank,bool) or not 1<=rank<=1000 or
            not timedelta(0)<=now-stamp<=timedelta(days=7)):
            return 0
        return 1001-rank
    except (KeyError,TypeError,ValueError,AttributeError):
        return 0

def select_track(mood,style,seconds,output,seed=""):
    """Register contains files with SHA256, mood/style, license evidence and
    explicit permission for all target platforms. Missing entries use original music.
    """
    root=Path(os.getenv("CT_V15_MUSIC_LIBRARY",str(Path.home()/"ct-ai/music-library"))).resolve()
    try:items=json.loads((root/"tracks.json").read_text(encoding="utf-8"))
    except (OSError,ValueError):return None
    if not isinstance(items,list):return None
    choices=[]
    for entry in items[:500]:
        if not isinstance(entry,dict):continue
        try:
            if not entry.get("permission_reference") or entry.get("commercial_social_use") is not True:
                continue
            if not {"instagram","facebook","youtube","x","linkedin","pinterest"}.issubset(set(entry.get("platforms",[]))):
                continue
            file=(root/entry["file"]).resolve(strict=True)
            if not file.is_relative_to(root) or not file.is_file() or file.stat().st_size>100*1024**2:
                continue
            with file.open("rb") as f:sha=hashlib.file_digest(f,"sha256").hexdigest()
            if sha!=entry.get("sha256"):continue
            if mood not in entry.get("moods",[]):continue
            priority=int(style==entry.get("style"))
            tie=hashlib.sha256((seed+sha).encode()).hexdigest()
            choices.append((priority,trend_priority(entry),tie,file,entry))
        except (KeyError,OSError,ValueError,TypeError):continue
    if not choices:return None
    _,trend,_,file,entry=max(choices,key=lambda row:row[:3])
    try:
        subprocess.run(["ffmpeg","-nostdin","-v","error","-y","-stream_loop","-1","-i",str(file),
            "-vn","-t",str(seconds),"-af",f"loudnorm=I=-27:TP=-4:LRA=8,afade=t=out:st={max(0,seconds-.5)}:d=0.5",
            "-ar","24000","-ac","1","-c:a","pcm_s16le",str(output)],check=True,timeout=300,capture_output=True)
    except (OSError,subprocess.SubprocessError):return None
    return {"kind":"licensed_local_track","sha256":entry["sha256"],"permission_reference":entry["permission_reference"],"style":entry.get("style"),"mood":mood,
            "trend_evidence":entry.get("trend_evidence") if trend else None}
