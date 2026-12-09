"""Official poster-first news policy. No random or generated visuals."""
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

POSTER={"poster","key_visual"}
OTHER={"official_still","character_art","announcement_image"}
def synthetic_item(item):
    return os.getenv("DRY_RUN","true").lower()=="true" and urlsplit(item["source_link"]).hostname=="example.invalid"

def official_records(item):
    from ct_v14_news_photos import _web
    path=Path(os.getenv("CT_V15_NEWS_PHOTO_RIGHTS","data/v15_news_photo_rights.json"))
    try:
        entry=json.loads(path.read_text()).get(item["source_link"],{})
        series=entry.get("series_id")
        rows=entry.get("assets",[])
        if not isinstance(series,str) or not series.strip() or not isinstance(rows,list):return []
    except (OSError,ValueError,TypeError,AttributeError):return []
    approved=[];seen=set()
    for r in rows[:30]:
        if not isinstance(r,dict) or r.get("role") not in POSTER|OTHER:continue
        if r.get("series_id")!=series or r.get("official_source") is not True:continue
        if r.get("commercial_social_use") is not True:continue
        if not isinstance(r.get("platforms"),list) or not {"instagram","facebook","youtube"}.issubset(r["platforms"]):continue
        if not all(isinstance(r.get(k),str) and r[k].strip() for k in ("url","source_reference","permission_reference","credit")):continue
        if not _web(r["url"]) or not _web(r["source_reference"]) or r["url"] in seen:continue
        seen.add(r["url"])
        approved.append(dict(r,origin="official_series_asset",permission=r["permission_reference"]))
    return sorted(approved,key=lambda r:r["role"] not in POSTER)

def official_plan(photos):
    from ct_v14_news_photos import SourcePhotoUnavailable
    posters=[p for p in photos if p[1].get("role") in POSTER]
    if not posters:raise SourcePhotoUnavailable("Official poster required")
    first=posters[0]
    rest=[p for p in photos if p[1].get("role") in OTHER and p[1].get("series_id")==first[1].get("series_id")]
    if not rest:raise SourcePhotoUnavailable("Additional same-series official image required")
    chosen=[first]+rest[:3]
    if len(chosen)==2:return [first,rest[0],rest[0],first]
    if len(chosen)==3:return chosen+[first]
    return chosen

def permitted_photos(item,candidates):
    from ct_v14_news_photos import _first_usable
    from ct_v15_creative_review import visual_signature
    result=[];seen=[];tried=set()
    for r in official_records(item):
        found=_first_usable([r],tried)
        if not found:continue
        photo,meta=found
        if meta["url"]!=r["url"]:continue
        sig=visual_signature(photo)
        if any((sig^old).bit_count()<=9 for old in seen):continue
        seen.append(sig);result.append((photo,r))
        if len(result)==8:break
    if synthetic_item(item) and not result:return []
    official_plan(result)
    return result

def cached_official(item,record):
    if synthetic_item(item):return True
    by_url={r["url"]:r for r in official_records(item)}
    slides=record.get("slides",[])
    if not isinstance(slides,list) or len(slides)!=4:return False
    for s in slides:
        if not isinstance(s,dict):return False
        r=by_url.get(s.get("approved_url"))
        if not r or s.get("kind")!="licensed_source_photo":return False
        if any(s.get(k)!=r.get(k) for k in ("role","series_id","permission","source_reference")):return False
    return slides[0]["role"] in POSTER and len({s["approved_url"] for s in slides})>=2 and any(s["role"] in OTHER for s in slides[1:])
