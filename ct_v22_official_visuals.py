"""Official poster preferred; licensed same-series HD artwork may supply an editorial design."""
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

POSTER={"poster","key_visual"}
OTHER={"official_still","character_art","announcement_image","related_still","licensed_character_art"}
RELATED={"related_still","licensed_character_art"}
def synthetic_item(item):
    return os.getenv("DRY_RUN","true").lower()=="true" and urlsplit(item["source_link"]).hostname=="example.invalid"

def title_key(title):
    import unicodedata
    return " ".join(unicodedata.normalize("NFKC",str(title)).casefold().split())

def series_title(item):
    script=item.get("tamil_script")
    if isinstance(script,dict):
        return str(script.get("title") or "").strip()[:160]
    return ""

def load_registry(path):
    try:
        data=json.loads(Path(path).read_text(encoding="utf-8"))
        return data if isinstance(data,dict) else {}
    except (OSError,ValueError,TypeError):return {}

def official_records(item):
    from ct_v14_news_photos import _web
    path=Path(os.getenv("CT_V15_NEWS_PHOTO_RIGHTS","data/v15_news_photo_rights.json"))
    entry=load_registry(path).get(item["source_link"],{})
    if not isinstance(entry,dict):entry={}
    series=entry.get("series_id")
    rows=entry.get("assets",[])
    rows=list(rows[:30]) if isinstance(rows,list) else []
    # Reuse a separately reviewed series-wide HD library for future news
    # of that exact title. This is not permission inferred from a search result.
    title=title_key(series_title(item))
    library=load_registry(os.getenv("CT_V22_SERIES_HD_LIBRARY","data/v22_series_hd_library.json"))
    matches=[]
    if title:
        for key,value in list(library.items())[:1000]:
            if not isinstance(value,dict) or value.get("all_series_updates") is not True:continue
            aliases=value.get("titles",[])
            if not isinstance(aliases,list):continue
            if title in {title_key(a) for a in aliases if isinstance(a,str)}:
                matches.append((key,value))
    if len(matches)==1:
        key,value=matches[0]
        if not series or series==key:
            series=key
            shared=value.get("assets",[])
            if isinstance(shared,list):rows+=shared[:30]
    if not isinstance(series,str) or not series.strip():return []
    approved=[];seen=set()
    for r in rows[:60]:
        if not isinstance(r,dict) or r.get("role") not in POSTER|OTHER:continue
        if r.get("series_id")!=series:continue
        if r.get("role") in RELATED:
            if r.get("identity_verified") is not True or r.get("editorial_design_allowed") is not True:continue
        elif r.get("official_source") is not True:continue
        if r.get("commercial_social_use") is not True:continue
        if not isinstance(r.get("platforms"),list) or not {"instagram","facebook","youtube"}.issubset(r["platforms"]):continue
        if not all(isinstance(r.get(k),str) and r[k].strip() for k in ("url","source_reference","permission_reference","credit")):continue
        if not _web(r["url"]) or not _web(r["source_reference"]) or r["url"] in seen:continue
        seen.add(r["url"])
        approved.append(dict(r,origin="licensed_related_series_asset" if r["role"] in RELATED else "official_series_asset",permission=r["permission_reference"]))
    return sorted(approved,key=lambda r:r["role"] not in POSTER)

def discover_hd(item,candidates):
    """Search public sources for candidates, never auto-certify identity or rights."""
    title=series_title(item)
    if not title or synthetic_item(item):return
    import hashlib,time
    import requests
    from ct_v14_news_photos import _web,_article_photos,_read,_studio_photos
    root=Path("data/v22_visual_discovery")
    root.mkdir(parents=True,exist_ok=True)
    path=root/(hashlib.sha256(item["source_link"].encode()).hexdigest()[:24]+".json")
    if path.is_file() and time.time()-path.stat().st_mtime<21600:return
    report={"series_title":title,"source_link":item["source_link"],"status":"review_required","candidates":[]}
    supplied=[r for r in candidates if isinstance(r,dict) and _web(r.get("url"))] if isinstance(candidates,list) else []
    try:
        if item.get("studio_video"):
            supplied=_studio_photos(item["source_link"],supplied)
        else:
            raw,final=_read(item["source_link"],photo=False)
            if urlsplit(final).path.rstrip("/")==urlsplit(item["source_link"]).path.rstrip("/"):
                supplied+=_article_photos(raw,final)
    except (OSError,ValueError,requests.RequestException):pass
    for r in supplied[:12]:
        report["candidates"].append({"url":r["url"],"source_reference":item["source_link"],
            "credit":r.get("credit",""),"origin":"source_article_candidate","publish_approved":False})
    try:
        resp=requests.get("https://commons.wikimedia.org/w/api.php",params={
            "action":"query","generator":"search","gsrsearch":'"'+title.replace('"',"")+'"',
            "gsrnamespace":6,"gsrlimit":12,"prop":"imageinfo",
            "iiprop":"url|size|mime|extmetadata","format":"json","formatversion":2,
            "iiextmetadatafilter":"LicenseShortName|LicenseUrl|Artist"},
            headers={"User-Agent":"CartoonTamilanVisualDiscovery/1.0 (https://cartoontamilan.in/)"},
            timeout=(5,15),allow_redirects=False)
        resp.raise_for_status()
        for page in resp.json().get("query",{}).get("pages",[]):
            for info in page.get("imageinfo",[])[:1]:
                if info.get("mime") not in {"image/jpeg","image/png","image/webp"}:continue
                if max(info.get("width",0),info.get("height",0))<1080 or min(info.get("width",0),info.get("height",0))<540:continue
                url=info.get("url");ref=info.get("descriptionurl")
                if not _web(url) or not _web(ref):continue
                meta=info.get("extmetadata",{})
                report["candidates"].append({"url":url,"source_reference":ref,"title":page.get("title",""),
                    "width":info["width"],"height":info["height"],"license":meta.get("LicenseShortName",{}).get("value"),
                    "license_url":meta.get("LicenseUrl",{}).get("value"),"credit":meta.get("Artist",{}).get("value"),
                    "origin":"commons_search_candidate","publish_approved":False})
    except (OSError,ValueError,TypeError,KeyError,requests.RequestException):
        report["search_status"]="provider_hold"
    temp=path.with_suffix(".tmp")
    temp.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    temp.replace(path)

def official_plan(photos):
    from ct_v14_news_photos import SourcePhotoUnavailable
    # An existing authorized image can be the hero of a newly designed
    # editorial news poster even if there is no new announcement key visual.
    usable=[p for p in photos if p[1].get("role") in POSTER|OTHER and p[1].get("series_id")]
    if not usable:raise SourcePhotoUnavailable("Same-series HD visual required")
    first=next((p for p in usable if p[1]["role"] in POSTER),usable[0])
    rest=[p for p in usable if p[1]["series_id"]==first[1]["series_id"] and p[1]["url"]!=first[1]["url"]]
    # Avoid a fake multi-image reel: two actual images minimum.
    if not rest:raise SourcePhotoUnavailable("Additional same-series HD visual required")
    chosen=[first]+rest[:3]
    if len(chosen)==2:return [first,rest[0],rest[0],first]
    if len(chosen)==3:return chosen+[first]
    return chosen

def permitted_photos(item,candidates,*,poster_only=False):
    from ct_v14_news_photos import _first_usable
    from ct_v15_creative_review import visual_signature
    result=[];seen=[];tried=set()
    for r in official_records(item):
        found=_first_usable([r],tried)
        if not found:continue
        photo,meta=found
        if meta["url"]!=r["url"]:continue
        # Real HD source required; avoid enlarging tiny thumbnails as HD.
        if max(photo.size)<1080 or min(photo.size)<540:continue
        sig=visual_signature(photo)
        if any((sig^old).bit_count()<=9 for old in seen):continue
        seen.append(sig);result.append((photo,r))
        if len(result)==8:break
    if synthetic_item(item) and not result:return []
    if poster_only and result:return result
    try:official_plan(result)
    except ValueError:
        discover_hd(item,candidates)
        raise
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
    return (slides[0]["role"] in POSTER|OTHER and len({s["approved_url"] for s in slides})>=2
            and len({s["series_id"] for s in slides})==1
            and (slides[0]["role"] in POSTER or slides[0].get("editorial_visual_label")=="series_reference"))
