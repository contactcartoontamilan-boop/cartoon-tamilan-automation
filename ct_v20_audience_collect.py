"""Bounded read-only provider analytics for owned published content.
No account mutation, upload, deletion, paid AI, or inferred CTR.
"""
from collections import defaultdict
from contextlib import closing
from datetime import datetime,timezone,timedelta
import json
import os
from pathlib import Path
import re
import sqlite3
from statistics import median

REPORT=Path("output/v20_audience_report.json")
YT={"youtube_short","youtube_full_episode"}

def read(p):
    try:
        q=json.loads(p.read_text())
        return q if isinstance(q,dict) else {}
    except (OSError,ValueError):return {}

def number(v):
    if type(v) is int and v>=0:return v
    if isinstance(v,str) and re.fullmatch(r"[0-9]{1,18}",v):return int(v)
    return None

def journal_ids(root):
    result={}
    for filename,kind in (("ct_v14_video_publish_journal.sqlite3","story"),("v14_news_deliveries.sqlite3","news")):
        p=root/"data"/filename
        if not p.is_file():continue
        with closing(sqlite3.connect(p.resolve().as_uri()+"?mode=ro",uri=True,timeout=5)) as db:
            for plat,rid,stamp in db.execute("SELECT platform,remote_id,attempted_at FROM deliveries WHERE status='published' AND remote_id IS NOT NULL ORDER BY attempted_at DESC LIMIT 100"):
                if plat not in YT|{"instagram_reel","facebook_reel"}:continue
                if not isinstance(rid,str):continue
                if plat in YT and not re.fullmatch(r"[A-Za-z0-9_-]{11}",rid):continue
                if plat not in YT and not re.fullmatch(r"[0-9]{1,30}",rid):continue
                key=(plat,rid)
                if key in result and result[key]["content_type"]!=kind:
                    result[key]["content_type"]="unknown"
                else:result.setdefault(key,{"platform":plat,"remote_id":rid,"content_type":kind,"attempted_at":stamp})
    return list(result.values())

def youtube_rows(entries,channel,fetch):
    result=[]
    if not re.fullmatch(r"UC[A-Za-z0-9_-]{22}",channel):return result
    by_id=defaultdict(list)
    for e in entries:
        if e["platform"] in YT:by_id[e["remote_id"]].append(e)
    by_id={k:v[0] for k,v in by_id.items() if len(v)==1}
    if not by_id:return result
    for row in fetch(list(by_id)[:50]):
        rid=row.get("id")
        if rid not in by_id or row.get("snippet",{}).get("channelId")!=channel:continue
        stats=row.get("statistics") or {}
        metrics={k:number(stats.get(k)) for k in ("viewCount","likeCount","commentCount")}
        if any(v is not None for v in metrics.values()):
            result.append(dict(by_id[rid],metrics=metrics,scope="lifetime",source="youtube_data_api"))
    return result

def verified_meta(root,entries,accounts):
    p=root/"data/v14_cleanup_verification.sqlite3"
    if not p.is_file():return []
    valid=[]
    with closing(sqlite3.connect(p.resolve().as_uri()+"?mode=ro",uri=True,timeout=5)) as db:
        for e in entries:
            platform=e["platform"];account=accounts.get(platform,"")
            if not account or not account.isdigit():continue
            if db.execute("SELECT 1 FROM verified WHERE platform=? AND account=? AND remote_id=?",
                          (platform,account,e["remote_id"])).fetchone():
                valid.append(e)
    return valid

def insight_values(payload,names):
    result={}
    for row in payload.get("data",[]):
        name=row.get("name")
        if name not in names:continue
        vals=row.get("values",[])
        if len(vals)==1:
            n=number(vals[0].get("value"))
            if n is not None:result[name]=n
    return result

def recommendations(rows):
    groups=defaultdict(list)
    for r in rows:
        key=(r["platform"],r["content_type"])
        metric={"youtube_short":"viewCount","youtube_full_episode":"viewCount",
                "instagram_reel":"views","facebook_reel":"total_video_views"}.get(key[0])
        value=r["metrics"].get(metric)
        if value is not None:groups[key].append(value)
    return [{"platform":p,"content_type":c,"sample_size":len(v),"median_lifetime_views":median(v),
             "status":"descriptive_only","reason":"Different publication ages; not a causal experiment"}
            for (p,c),v in sorted(groups.items())]

def collect(root=Path("."),now=None):
    root=Path(root)
    path=root/REPORT
    now=now or datetime.now(timezone.utc)
    prior=read(path)
    try:
        if timedelta(0)<=now-datetime.fromisoformat(prior["checked_at"])<timedelta(hours=6):
            return {"status":"cached","rows":len(prior.get("rows",[]))}
    except (KeyError,ValueError,TypeError):pass
    report={"checked_at":now.isoformat(),"rows":[],"providers":{},
            "ctr":None,"watch_time":None,"auto_apply":False,"scope":"owned media, read-only provider metrics"}
    try:entries=journal_ids(root)
    except sqlite3.Error as exc:
        entries=[];report["journal_error"]=type(exc).__name__
    channel=os.getenv("YOUTUBE_CHANNEL_ID","").strip()
    try:
        if not re.fullmatch(r"UC[A-Za-z0-9_-]{22}",channel):raise ValueError("Configured channel required")
        if not any(e["platform"] in YT for e in entries):
            report["providers"]["youtube"]="no_published_ids"
        else:
            import requests
            from ct_v14_video_publish import _youtube_access_token
            token=_youtube_access_token()
            def fetch(ids):
                r=requests.get("https://www.googleapis.com/youtube/v3/videos",
                    headers={"Authorization":"Bearer "+token},params={"part":"snippet,statistics","id":",".join(ids),
                    "fields":"items(id,snippet(channelId),statistics(viewCount,likeCount,commentCount))"},
                    timeout=(5,20),allow_redirects=False)
                r.raise_for_status()
                return r.json()["items"]
            rows=youtube_rows(entries,channel,fetch)
            report["rows"].extend(rows)
            report["providers"]["youtube"]="observed" if rows else "no_owned_metrics"
    except Exception as exc:
        report["providers"]["youtube"]={"status":"hold","error_type":type(exc).__name__}
    try:
        from social.meta_common import graph_get
        token=os.getenv("META_PAGE_ACCESS_TOKEN","").strip()
        accounts={"instagram_reel":os.getenv("INSTAGRAM_USER_ID","").strip(),
                  "facebook_reel":os.getenv("META_PAGE_ID","").strip()}
        verified=verified_meta(root,entries,accounts)
        for platform in accounts:
            if not token or not accounts[platform]:
                report["providers"][platform]="hold_missing_permissions_or_account";continue
            candidates=[e for e in verified if e["platform"]==platform][:3]
            count=0;errors=0
            names=("views","reach","likes","comments","shares","saved") if platform=="instagram_reel" else ("total_video_views",)
            endpoint="/insights" if platform=="instagram_reel" else "/video_insights"
            for e in candidates:
                try:
                    vals=insight_values(graph_get(e["remote_id"]+endpoint,token,{"metric":",".join(names)}),names)
                    if vals:
                        report["rows"].append(dict(e,metrics=vals,scope="provider_insight",source="meta_graph_api"));count+=1
                except Exception:errors+=1
            report["providers"][platform]={"status":"observed" if count else "hold_no_metrics","errors":errors}
    except Exception as exc:report["providers"]["meta"]={"status":"hold","error_type":type(exc).__name__}
    report["recommendations"]=recommendations(report["rows"])
    report["status"]="observed_data" if report["rows"] else "hold_no_metrics"
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_suffix(".tmp")
    tmp.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n")
    tmp.replace(path)
    return {"status":report["status"],"rows":len(report["rows"]),"providers":report["providers"]}

if __name__=="__main__":
    import sys
    if "--self-test" not in sys.argv:raise SystemExit("Use scheduled collector")
    assert number("10")==10 and number(None) is None and number(True) is None
    e={"platform":"youtube_short","remote_id":"abcdefghijk","content_type":"story"}
    channel="UC"+"a"*22
    data={"id":e["remote_id"],"snippet":{"channelId":channel},"statistics":{"viewCount":"17"}}
    rows=youtube_rows([e],channel,lambda ids:[data])
    assert rows[0]["metrics"]=={"viewCount":17,"likeCount":None,"commentCount":None}
    assert youtube_rows([e],"UC"+"b"*22,lambda ids:[data])==[]
    assert insight_values({"data":[{"name":"views","values":[{"value":0}]}]},("views",))=={"views":0}
    assert recommendations(rows)[0]["median_lifetime_views"]==17
    print("AUDIENCE_METRIC_GUARDS_PASS")
