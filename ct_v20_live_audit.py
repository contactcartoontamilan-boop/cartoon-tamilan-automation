"""Live run evidence for the existing scheduler. No additional uploads or deletion."""
from collections import Counter
from contextlib import closing
from datetime import datetime,timezone,timedelta
import json
import os
from pathlib import Path
import sqlite3
import tempfile

BASE=Path.home()/"ct-ai/v15-master"
REPORT=BASE/"live-test-report.json"

def utc():return datetime.now(timezone.utc)
def read(path):
    try:
        q=json.loads(path.read_text())
        return q if isinstance(q,dict) else {}
    except (OSError,ValueError):return {}
def save(path,value):
    fd,tmp=tempfile.mkstemp(prefix=path.name+".",dir=path.parent)
    try:
        with os.fdopen(fd,"w",encoding="utf-8") as f:
            json.dump(value,f,ensure_ascii=False,indent=2);f.write("\n")
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)

def receipts(since,remote_factory=None):
    """Require both a local published journal and an owned-account response.
    Only examine the latest post per platform per content type."""
    from ct_v14_verified_cleanup import Remote,account_for
    remote=(remote_factory or Remote)()
    results=[]
    for filename,kind in (("ct_v14_video_publish_journal.sqlite3","story"),
                          ("v14_news_deliveries.sqlite3","news")):
        path=Path("data")/filename
        if not path.is_file():continue
        with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=5)) as db:
            rows=db.execute("SELECT platform,remote_id,attempted_at FROM deliveries WHERE status='published' AND remote_id IS NOT NULL AND julianday(attempted_at)>=julianday(?) ORDER BY attempted_at DESC LIMIT 100",(since,)).fetchall()
        seen=set()
        for p,rid,stamp in rows:
            if p in seen or p not in {"instagram_reel","facebook_reel","youtube_short","youtube_full_episode"}:continue
            seen.add(p)
            results.append({"platform":p,"content_type":kind,"remote_id":str(rid),"attempted_at":stamp})
    remote.prefetch_youtube([r["remote_id"] for r in results if r["platform"].startswith("youtube")])
    for r in results:
        try:
            account=account_for(r["platform"])
            r["provider_verified"]=bool(account and remote.confirmed(r["platform"],r["remote_id"],account))
        except Exception as exc:
            r["provider_verified"]=False;r["error_type"]=type(exc).__name__
    return results

def record(result,commit,since):
    prior=read(REPORT)
    same=prior.get("commit")==commit and prior.get("activated_at")==since
    now=utc()
    out={"commit":commit,"activated_at":since,"checked_at":now.isoformat(),
         "scheduler_result":"returned","delivery_states":{},"provider_receipts":[]}
    for k in ("feed","video","verified_cleanup"):
        row=result.get(k)
        if isinstance(row,dict):
            out[k]={key:row[key] for key in ("status","mode","deleted","files","jobs","error_type","checks") if key in row}
    rows=result.get("results",[])
    out["delivery_states"]=dict(Counter(str(r.get("status","unknown")) for r in rows if isinstance(r,dict)))
    news=result.get("news_deliveries",{})
    if isinstance(news,dict):
        out["news_delivery_states"]={k:v for k,v in news.items() if isinstance(v,str)}
    intelligence=result.get("intelligence",{})
    if isinstance(intelligence,dict):
        audience=intelligence.get("audience",{})
        if isinstance(audience,dict):out["audience_status"]=audience.get("status")
    try:
        recent=same and timedelta(0)<=now-datetime.fromisoformat(prior["provider_checked_at"])<timedelta(hours=1)
    except (KeyError,ValueError,TypeError):recent=False
    if recent:
        out["provider_receipts"]=prior.get("provider_receipts",[])
        out["provider_checked_at"]=prior["provider_checked_at"]
    else:
        try:out["provider_receipts"]=receipts(since)
        except Exception as exc:out["provider_error_type"]=type(exc).__name__
        out["provider_checked_at"]=now.isoformat()
    out["provider_verified_count"]=sum(r.get("provider_verified") is True for r in out["provider_receipts"])
    save(REPORT,out)
    return out

def failed(exc,commit,since):
    save(REPORT,{"commit":commit,"activated_at":since,"checked_at":utc().isoformat(),
        "scheduler_result":"error","error_type":type(exc).__name__,"provider_verified_count":None})
