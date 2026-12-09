"""Twelve bounded local intelligence workstreams.
Uses observed inputs and existing engines; missing evidence is reported as a hold.
No publishing, model training, credential reads, remote account calls or deletion.
"""
from collections import defaultdict
from datetime import datetime,timezone,timedelta
import hashlib
import json
import math
from pathlib import Path
import re
import unicodedata
from urllib.parse import urlsplit

from ct_v15_editorial import clean,fit,unique
from ct_v15_tamil_news import script
from ct_v15_music_library import family,trend_priority

PROFILES={
    "instagram_reel":{"target_seconds":90,"hook":"visual_first","cta":"follow_and_read","accent":"#65D6C4"},
    "facebook_reel":{"target_seconds":90,"hook":"context_first","cta":"read_and_share","accent":"#FFB86B"},
    "youtube_short":{"target_seconds":75,"hook":"story_first","cta":"subscribe_and_full_episode","accent":"#FFD166"},
    "youtube_full_episode":{"target_seconds":None,"hook":"complete_source_chapter","cta":"next_episode","accent":"#C6A8FF"},
}
GLOSSARY={"CartoonTamilan.in":"கார்ட்டூன் தமிழன் டாட் இன்",
          "Cartoon Tamilan":"கார்ட்டூன் தமிழன்","Donghua":"டோங்ஹுவா",
          "Anime":"அனிமே","YouTube":"யூடியூப்","Crunchyroll":"க்ரஞ்சிரோல்",
          "Netflix":"நெட்ஃப்ளிக்ஸ்"}
NEWS_TERMS={"டாங்குவா":"டோங்ஹுவா","டாங்குவா":"டோங்ஹுவா","டோங்குவா":"டோங்ஹுவா"}

def speech_text(value):
    # Only narration; never alter canonical title/episode/source identifiers.
    for src,dst in sorted(GLOSSARY.items(),key=lambda x:-len(x[0])):
        value=re.sub(r"(?<![A-Za-z0-9])"+re.escape(src)+r"(?![A-Za-z0-9])",lambda _:dst,value,flags=re.I)
    return value

def normalize_news(value):
    value=unicodedata.normalize("NFC",value)
    for a,b in NEWS_TERMS.items():
        value=value.replace(a,b)
    return value

def profile(platform,root=None):
    if platform not in PROFILES:raise ValueError("Unknown platform")
    result=dict(PROFILES[platform])
    # Change duration only for a well-supported controlled experiment of the
    # same platform and story format. Never change full chapter narration.
    if platform!="youtube_short":return result
    root=Path(root or Path.cwd())
    data=read(root/"output/v20_controlled_duration_experiments.json",{})
    if not isinstance(data,dict) or data.get("status")!="observed_data":return result
    rows=data.get("rows",[])
    if not isinstance(rows,list):return result
    for trial in rows[:100]:
        if not isinstance(trial,dict) or trial.get("platform")!=platform or trial.get("content_type")!="story":continue
        if trial.get("randomized_assignment_verified") is not True or not trial.get("source_reference"):continue
        try:
            t=datetime.fromisoformat(trial["observed_at"])
            if not timedelta(0)<=datetime.now(timezone.utc)-t<=timedelta(days=14):continue
            variants=trial["variants"]
            if len(variants)!=2:continue
            a,b=variants
            if any(type(v.get("seconds")) is not int or not 60<=v["seconds"]<=90 for v in variants):continue
            if a["seconds"]==b["seconds"]:continue
            if any(type(v.get("views")) is not int or type(v.get("completed_views")) is not int or not 0<=v["completed_views"]<=v["views"] or v["views"]<1000 for v in variants):continue
            win,lose=sorted(variants,key=lambda v:v["completed_views"]/v["views"],reverse=True)
            if wilson(win["completed_views"],win["views"])[0]>wilson(lose["completed_views"],lose["views"])[1]:
                result.update(target_seconds=win["seconds"],duration_policy="controlled_completion_experiment")
                break
        except (KeyError,TypeError,ValueError,OverflowError):continue
    return result

def reference_scenes(story,cues,existing,root=None):
    """Use only registered, permission-marked portraits for exact name mentions.
    A portrait is a continuity cutaway, not evidence of a depicted plot event.
    Existing scene-specific artwork always wins.
    """
    root=Path(root or Path.cwd()).resolve()
    result=dict(existing or {})
    data=read(root/"data/v20_character_registry.json",{})
    if not isinstance(data,dict):return result
    key=story.get("parent_url")
    if not isinstance(key,str) or not key:return result
    characters=data.get(key,[])
    if not isinstance(characters,list):return result
    valid=[]
    for row in characters[:100]:
        if not isinstance(row,dict) or row.get("use_for_story_media") is not True or not row.get("permission_reference"):continue
        if not all(isinstance(row.get(k),str) and row[k].strip() for k in ("name","appearance","costume")):continue
        try:
            p=(root/row["reference_file"]).resolve(strict=True)
            if not p.is_relative_to(root) or not p.is_file() or p.suffix.lower() not in {".png",".jpg",".jpeg",".webp"} or p.stat().st_size>20*1024*1024:continue
            if not p.is_relative_to(root/"data"/"character-references"):continue
            if hashlib.sha256(p.read_bytes()).hexdigest()!=row["sha256"]:continue
            from PIL import Image
            with Image.open(p) as im:
                if min(im.size)<256 or max(im.size)>4096:continue
                im.verify()
            valid.append((row["name"],p))
        except (OSError,KeyError,TypeError,ValueError,ImportError):continue
    # Exact name matching, at most once per character per episode.
    used=set()
    for i,cue in enumerate(cues,1):
        if i in result:continue
        matches=[(name,p) for name,p in valid if re.search(r"(?<!\w)"+re.escape(name)+r"(?!\w)",cue) and name not in used]
        if len(matches)==1:
            name,p=matches[0];result[i]=p;used.add(name)
    return result

def read(path,default,max_bytes=4*1024*1024):
    try:
        if path.is_symlink() or path.stat().st_size>max_bytes:return default
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError,ValueError):return default

def safe_https(value):
    try:
        p=urlsplit(value)
        return p.scheme=="https" and bool(p.hostname) and not p.username and not p.password
    except (ValueError,TypeError,AttributeError):return False

def observed_metrics(root,now):
    """Optional trusted local analytics export. Never treat missing rows as zero.
    Schema: status=observed_data, rows with platform, experiment_id, variant,
    content_type, impressions, clicks, observed_at, source_reference.
    """
    data=read(root/"output/v20_platform_metrics.json",{})
    if not isinstance(data,dict) or data.get("status")!="observed_data":return []
    rows=data.get("rows",[])
    if not isinstance(rows,list):return []
    out=[];seen=set()
    for row in rows[:10000]:
        if not isinstance(row,dict):continue
        try:
            p=row["platform"];v=row["variant"];e=row["experiment_id"];kind=row["content_type"]
            if p not in PROFILES or not all(isinstance(x,str) and 0<len(x)<=100 for x in (v,e,kind)):continue
            stamp=datetime.fromisoformat(row["observed_at"])
            if stamp.tzinfo is None or not timedelta(0)<=now-stamp<=timedelta(days=30):continue
            n,k=row["impressions"],row["clicks"]
            if any(type(x) is not int for x in (n,k)) or not 0<=k<=n or n<1:continue
            ref=row["source_reference"]
            if not isinstance(ref,str) or not ref.strip() or len(ref)>200:continue
            key=(p,e,v,kind,ref)
            if key in seen:continue
            seen.add(key)
            out.append({"platform":p,"variant":v,"experiment_id":e,"content_type":kind,"impressions":n,"clicks":k})
        except (KeyError,ValueError,TypeError,OverflowError):continue
    return out

def audience(rows):
    totals=defaultdict(lambda:[0,0])
    for r in rows:
        a=totals[r["platform"]];a[0]+=r["impressions"];a[1]+=r["clicks"]
    return {p:{"impressions":a[0],"clicks":a[1],"ctr_percent":round(100*a[1]/a[0],2)}
            for p,a in sorted(totals.items()) if a[0]}

def wilson(k,n):
    p=k/n;z=1.96;d=1+z*z/n
    mid=(p+z*z/(2*n))/d
    radius=z*math.sqrt(p*(1-p)/n+z*z/(4*n*n))/d
    return mid-radius,mid+radius

def experiments(rows):
    grouped=defaultdict(lambda:defaultdict(lambda:[0,0]))
    for r in rows:
        g=grouped[(r["platform"],r["content_type"],r["experiment_id"])][r["variant"]]
        g[0]+=r["impressions"];g[1]+=r["clicks"]
    result=[]
    for (p,kind,e),variants in sorted(grouped.items()):
        if len(variants)!=2:continue
        ranked=sorted(variants.items(),key=lambda x:x[1][1]/x[1][0],reverse=True)
        (winner,(n,k)),(other,(m,j))=ranked
        distinct=min(n,m)>=1000 and wilson(k,n)[0]>wilson(j,m)[1]
        result.append({"platform":p,"content_type":kind,"experiment_id":e,
                       "status":"candidate_for_review" if distinct else "insufficient_evidence",
                       "candidate":winner if distinct else None,"impressions":{winner:n,other:m},
                       "scope":"CTR only; controlled assignment and retention not verified"})
    return result[:100]

def character_registry(root):
    """Read registered continuity references, not infer identities from images."""
    data=read(root/"data/v20_character_registry.json",{})
    if not isinstance(data,dict):return {"series":0,"references":0}
    series=refs=0
    for key,characters in list(data.items())[:100]:
        if not isinstance(key,str) or not isinstance(characters,list):continue
        valid=0
        for c in characters[:100]:
            if not isinstance(c,dict):continue
            if not all(isinstance(c.get(k),str) and c[k].strip() for k in ("name","appearance","costume")):continue
            try:
                p=(root/c["reference_file"]).resolve(strict=True)
                if not p.is_relative_to(root.resolve()) or not p.is_file() or p.stat().st_size>20*1024*1024:continue
                if hashlib.sha256(p.read_bytes()).hexdigest()!=c["sha256"]:continue
            except (OSError,KeyError,ValueError,TypeError):continue
            valid+=1
        if valid:series+=1;refs+=valid
    return {"series":series,"references":refs,"scope":"registry integrity, not generated-face similarity"}

def music_evidence(stack,now):
    root=stack/"music-library"
    rows=read(root/"tracks.json",[])
    valid=trends=0;styles=set()
    if not isinstance(rows,list):rows=[]
    for r in rows[:500]:
        if not isinstance(r,dict) or r.get("commercial_social_use") is not True or not r.get("permission_reference"):continue
        try:
            path=(root/r["file"]).resolve(strict=True)
            if not path.is_relative_to(root.resolve()) or not path.is_file() or path.stat().st_size>100*1024**2:continue
            with path.open("rb") as f: digest=hashlib.file_digest(f,"sha256").hexdigest()
            if digest!=r["sha256"]:continue
            if not {"instagram","facebook","youtube","x","linkedin","pinterest"}.issubset(set(r.get("platforms",[]))):continue
        except (OSError,ValueError,KeyError,TypeError):continue
        valid+=1
        if trend_priority(r,now):trends+=1
        if isinstance(r.get("style"),str):styles.add(r["style"])
    return {"eligible_registered_tracks":valid,"recent_trend_evidence":trends,"styles":sorted(styles),
            "fallback":"original_synthesis","scope":"recorded permission evidence; not independent license verification"}

def last_pilot(stack):
    root=stack/"v15-master/runs"
    paths=sorted(root.glob("*/report.json"),reverse=True)[:1]
    return read(paths[0],{}) if paths else {}

def inspect_quality(pilot):
    if not isinstance(pilot,dict):pilot={}
    stages=pilot.get("stages",{})
    if not isinstance(stages,dict):stages={}
    result={}
    for name,v in stages.items():
        if isinstance(v,dict) and name in ("reel_qa","full_episode_qa","tamil_asr_sample"):
            q=v.get("result",{})
            if not isinstance(q,dict):q={}
            result[name]={"stage_status":v.get("status"),"technical_gate":q.get("technical_gate"),
                          "warnings":q.get("warnings",[]),"errors":q.get("errors",[])}
    return {"tests":result,"technical_holds":pilot.get("technical_holds",[]),
            "semantic_and_rights_approval":False}

def build(root,operations,stack=None,now=None):
    root=Path(root);stack=Path(stack or Path.home()/"ct-ai");now=now or datetime.now(timezone.utc)
    rows=observed_metrics(root,now);aud=audience(rows);ab=experiments(rows)
    provider=read(root/"output/v20_audience_report.json",{})
    if not isinstance(provider,dict):provider={}
    provider_summary={"status":provider.get("status","not_collected"),"checked_at":provider.get("checked_at"),"providers":provider.get("providers",{}),"recommendations":provider.get("recommendations",[]),"auto_apply":False}
    chars=character_registry(root);music=music_evidence(stack,now)
    pilot=last_pilot(stack);quality=inspect_quality(pilot)
    news=[]
    candidates=operations.get("news_research_candidates",[])
    for item in candidates[:20] if isinstance(candidates,list) else []:
        if not isinstance(item,dict) or not safe_https(item.get("source_link")):continue
        try:
            translated=script(item)
            news.append({"source_link":item["source_link"],"heading":normalize_news(translated["heading"]),
                "facts":translated["facts"],"music_style":family(item["headline"]+" "+item["source"]),
                "status":"draft_only","scope":"supported headline facts"})
        except (KeyError,ValueError,TypeError):
            news.append({"source_link":item["source_link"],"status":"hold_unsupported_translation"})
    translation=read(stack/"free-stack/translation/translation-report.json",{})
    if not isinstance(translation,dict):translation={}
    translation_summary={"status":translation.get("status","not_tested"),
                         "checked_at":translation.get("checked_at"),
                         "draft_count":len(translation.get("drafts",[])),
                         "publish_approved":False}
    storage=operations.get("storage",{})
    health={"storage":storage,"queue":operations.get("story_queue",{}),
            "youtube_cooldown_hours":operations.get("youtube_cooldown_remaining_hours"),
            "actions":operations.get("actions",[]),"production_changes":False}
    def module(status,**data):return {"status":status,**data}
    return {"scope":"local intelligence and recommendations; not independent autonomous agents",
            "production_activated":False,"paid_ai_api":False,"checked_at":now.isoformat(),
            "modules":{
              "chief_manager":module("active_report",priorities=operations.get("actions",[])),
              "trend_intelligence":module("freshness_only",news=news,live_popularity_feed=False),
              "audience_intelligence":module("observed_export" if aud else "hold_no_metrics",platforms=aud,provider_report=provider_summary),
              "creative_director":module("profiles_ready",profiles=PROFILES),
              "character_memory":module("registry_checked" if chars["references"] else "hold_no_references",**chars),
              "voice_director":module("glossary_ready",voice="local Tamil female",speed=1.3,asr=quality["tests"].get("tamil_asr_sample"),emotion_control_verified=False),
              "music_intelligence":module("registered_tracks" if music["eligible_registered_tracks"] else "original_fallback",**music),
              "tamil_language":module("rules_ready",glossary=GLOSSARY,drafts=news,full_translation_verified=False,local_translation=translation_summary),
              "seo_expert":module("draft_metadata_rules",news_titles=[fit(x["heading"],100) for x in news if x.get("heading")],website_traffic=operations.get("traffic",{})),
              "ab_testing":module("evidence_review" if ab else "hold_no_experiments",experiments=ab,auto_apply=False),
              "quality_copyright":module("technical_report_only",**quality),
              "self_healing":module("health_report",**health)
            }}
