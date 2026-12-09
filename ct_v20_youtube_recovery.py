"""Conservative YouTube news recovery; no uploads, deletes, or blind retries."""
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
import hashlib
from pathlib import Path
import re
import sqlite3

SAFE_ERRORS={"YouTube OAuth refresh failed: HTTP 400 (invalid_grant)",
             "YouTube uploadLimitExceeded"}
STATES={"needs_reconciliation","preflight_wait"}
ID=re.compile(r"[A-Za-z0-9_-]{11}",re.ASCII)

def draft_id(platform,link):
    return hashlib.sha256((platform+"\n"+link).encode()).hexdigest()[:24]

def classify(job, receipt):
    """job=(status,remote_id,reason), receipt=(status,remote_id,error)."""
    status,remote,reason=job
    if status not in STATES:return "not_eligible"
    if receipt is None:return "hold_missing_journal"
    state,rid,error=receipt
    if remote and rid and remote!=rid:return "hold_conflicting_ids"
    if rid and ID.fullmatch(str(rid)):
        return "verify_existing_id"
    if remote or rid:return "hold_unconfirmed_id"
    if state in {"preflight_wait","uncertain"} and error in SAFE_ERRORS:
        return "safe_preflight" if reason==error else "hold_receipt_mismatch"
    return "hold_uncertain"

def rows(db,journal):
    for link,status,remote,reason in db.execute(
            "SELECT source_link,status,remote_id,reason FROM jobs WHERE platform='youtube_short' AND status IN ('needs_reconciliation','preflight_wait') ORDER BY updated"):
        receipt=journal.execute("SELECT status,remote_id,error FROM deliveries WHERE platform=? AND draft_id=? AND story_url=?",
                                ("youtube_short",draft_id("youtube_short",link),link)).fetchone()
        yield link,(status,remote,reason),receipt,classify((status,remote,reason),receipt)

def summary(root):
    root=Path(root)
    try:
        with closing(sqlite3.connect((root/"data/v14_news.sqlite3").resolve().as_uri()+"?mode=ro",uri=True,timeout=5)) as db, \
             closing(sqlite3.connect((root/"data/v14_news_deliveries.sqlite3").resolve().as_uri()+"?mode=ro",uri=True,timeout=5)) as journal:
            counts=Counter(row[3] for row in rows(db,journal))
        return {"status":"classified","counts":dict(counts),"uploads":0,"scope":"YouTube news journal only"}
    except sqlite3.Error as exc:
        return {"status":"hold","error_type":type(exc).__name__,"uploads":0}

def requeue_preflight(db,journal_path,now):
    """Called inside existing news lock. Only changes queue classification.
    The original publisher retains its own journal claim and cooldown checks.
    """
    counts=Counter()
    try:
        with closing(sqlite3.connect(Path(journal_path).resolve().as_uri()+"?mode=ro",uri=True,timeout=5)) as journal:
            entries=list(rows(db,journal))
        with db:
            for link,job,receipt,kind in entries:
                if kind!="safe_preflight" or job[0]!="needs_reconciliation":
                    counts[kind]+=1;continue
                # Compare exact previous status and reason; do not clear remote IDs.
                changed=db.execute("UPDATE jobs SET status='preflight_wait',next_at=?,updated=? WHERE platform='youtube_short' AND source_link=? AND status='needs_reconciliation' AND remote_id IS NULL AND reason=?",
                    (now.isoformat(),now.isoformat(),link,job[2])).rowcount
                counts["requeued_preflight"]+=changed
        return dict(counts)
    except sqlite3.Error as exc:
        return {"hold":type(exc).__name__}

if __name__=="__main__":
    import argparse
    p=argparse.ArgumentParser()
    p.add_argument("--root",type=Path,default=Path("."))
    p.add_argument("--self-test",action="store_true")
    a=p.parse_args()
    if a.self_test:
        for error in SAFE_ERRORS:
            assert classify(("needs_reconciliation",None,error),("uncertain",None,error))=="safe_preflight"
            assert classify(("needs_reconciliation",None,error),("uncertain",None,"timeout"))=="hold_uncertain"
            assert classify(("needs_reconciliation",None,None),("uncertain",None,error))=="hold_receipt_mismatch"
        assert classify(("needs_reconciliation",None,None),None)=="hold_missing_journal"
        assert classify(("needs_reconciliation","abcdefghijk",None),("uncertain","abcdefghijl",None))=="hold_conflicting_ids"
        assert classify(("needs_reconciliation",None,None),("uncertain","abcdefghijk",None))=="verify_existing_id"
        print("NEWS_RECOVERY_GUARDS_PASS")
    else:
        import json
        print(json.dumps(summary(a.root),indent=2))
