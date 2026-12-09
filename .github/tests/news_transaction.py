"""News delivery transaction regression; no provider calls."""
import ast,sqlite3,hashlib,json,tempfile,subprocess
from contextlib import closing
from datetime import datetime,timezone,timedelta
from pathlib import Path
from unittest.mock import Mock

tree=ast.parse(Path("ct_v14_news_publish.py").read_text())
nodes=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in {"_connect","_publish_one","_deliver_job"}]
class UnsupportedHeadline(ValueError):pass
class SourcePhotoUnavailable(ValueError):pass
env=dict(sqlite3=sqlite3,hashlib=hashlib,json=json,Path=Path,closing=closing,timedelta=timedelta,subprocess=subprocess,UnsupportedHeadline=UnsupportedHeadline,SourcePhotoUnavailable=SourcePhotoUnavailable,YOUTUBE_INVALID_GRANT="invalid_grant")
exec(compile(ast.Module(body=nodes,type_ignores=[]),"<test>","exec"),env)
with tempfile.TemporaryDirectory() as d:
    db=env["_connect"](Path(d)/"news.db")
    j=Path(d)/"journal.db"
    link="https://example.invalid/news"
    p="instagram_reel"
    rid="12345"
    now=datetime.now(timezone.utc)
    with sqlite3.connect(j) as conn:
        conn.execute("CREATE TABLE deliveries(platform,draft_id,story_url,status,remote_id)")
        conn.execute("INSERT INTO deliveries VALUES (?,?,?,?,?)",(p,hashlib.sha256((p+"\n"+link).encode()).hexdigest()[:24],link,"published",rid))
    row={"source_link":link,"platform":p,"headline":"Example","prior_status":"pending"}
    env["render_bulletin"]=Mock(side_effect=AssertionError("unexpected rendering"))
    env["publish_verified_video"]=Mock(side_effect=AssertionError("unexpected resend"))
    assert env["_publish_one"](row,Path(d),j)["remote_id"]==rid
    assert not env["render_bulletin"].called and not env["publish_verified_video"].called
    db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?)",(link,p,"pending",now.isoformat(),now.isoformat(),None,None))
    db.commit()
    env["_publish_one"]=Mock(return_value={"published":True,"remote_id":rid,"news_media":{"format":"test","photo_origin":"original_editorial_graphic","photo_host":None,"music_mood":"test"}})
    assert env["_deliver_job"](db,row,now,Path(d),j)=="published"
    assert tuple(db.execute("SELECT status,remote_id FROM jobs").fetchone())==("published",rid)
    assert db.execute("SELECT photo_host FROM post_media").fetchone()[0]==""
    db.execute("CREATE TRIGGER reject_metadata BEFORE INSERT ON post_media BEGIN SELECT RAISE(ABORT,'mock metadata constraint'); END")
    db.execute("UPDATE jobs SET status='pending'")
    db.commit()
    assert env["_deliver_job"](db,row,now,Path(d),j)=="published"
    assert db.execute("SELECT status FROM jobs").fetchone()[0]=="published"
print("NEWS_JOURNAL_METADATA_REGRESSION_PASS")
