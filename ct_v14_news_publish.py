"""Durable delivery of attributable anime and animation news to the three video channels."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess

from ct_v14_news_media import BEATS, FORMAT, bulletin_text, render_bulletin
from ct_v14_news_photos import SourcePhotoUnavailable
from ct_v15_tamil_news import UnsupportedHeadline
from ct_v14_video_publish import CONFIRMATION, ENABLE_FLAGS, YOUTUBE_INVALID_GRANT, publish_verified_video

DATABASE = Path("data/v14_news.sqlite3")
JOURNAL = Path("data/v14_news_deliveries.sqlite3")
MEDIA = Path("output/v14/news")
PLATFORMS = ("instagram_reel", "facebook_reel", "youtube_short")


def enabled():
    return os.getenv("CT_V14_NEWS_AUTOPUBLISH", "").strip().lower() == "true"


def _connect(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=30)
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE IF NOT EXISTS sources(feed TEXT PRIMARY KEY, since TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS items(
            source_link TEXT PRIMARY KEY, source TEXT NOT NULL, headline TEXT NOT NULL,
            published_at TEXT NOT NULL, category TEXT NOT NULL, studio_video INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS jobs(
            source_link TEXT NOT NULL, platform TEXT NOT NULL, status TEXT NOT NULL,
            next_at TEXT NOT NULL, updated TEXT NOT NULL, remote_id TEXT, reason TEXT,
            PRIMARY KEY (source_link, platform));
        CREATE INDEX IF NOT EXISTS runnable ON jobs(platform,status,next_at);
        CREATE TABLE IF NOT EXISTS pauses(platform TEXT PRIMARY KEY, until TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS item_photos(source_link TEXT PRIMARY KEY, candidates TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS post_media(
            source_link TEXT NOT NULL, platform TEXT NOT NULL, remote_id TEXT NOT NULL,
            format TEXT NOT NULL, photo_origin TEXT NOT NULL, photo_host TEXT NOT NULL, music_mood TEXT NOT NULL,
            PRIMARY KEY(source_link,platform));
    """)
    return db


def admit(source, drafts, now, database=DATABASE):
    """Remember the activation date per feed. Subsequent outages do not reset it."""
    if source.get("auto_publish") is not True or source.get("official_source_confirmed") is not True:
        return 0
    now = now.astimezone(timezone.utc)
    feed = source["url"]
    count = 0
    with closing(_connect(database)) as db, db:
        db.execute("INSERT OR IGNORE INTO sources VALUES (?,?)", (feed, (now-timedelta(days=1)).isoformat()))
        cutoff = db.execute("SELECT since FROM sources WHERE feed=?", (feed,)).fetchone()[0]
        for row in drafts:
            if row.get("news_autopublish") is not True or row.get("source_feed") != feed:
                continue
            when = datetime.fromisoformat(row["published_at"]).astimezone(timezone.utc)
            if when > now or when < datetime.fromisoformat(cutoff):
                continue
            inserted = db.execute("INSERT OR IGNORE INTO items VALUES (?,?,?,?,?,?)", (
                row["source_link"], row["source"], row["headline"], when.isoformat(), row["category"],
                int(row["studio_video"])))
            if row.get("photo_candidates"):
                db.execute("INSERT OR REPLACE INTO item_photos VALUES (?,?)",
                           (row["source_link"], json.dumps(row["photo_candidates"], ensure_ascii=False)))
            if inserted.rowcount == 1:
                count += 1
                db.executemany("INSERT INTO jobs(source_link,platform,status,next_at,updated) VALUES (?,?,'pending',?,?)",
                               [(row["source_link"], p, now.isoformat(), now.isoformat()) for p in PLATFORMS])
    return count


def _publish_one(row, media, journal):
    # sqlite3.Row supports indexing, not .get(); Tamil caption scripting needs a mapping.
    row = dict(row)
    link = row["source_link"]
    key = hashlib.sha256(link.encode()).hexdigest()
    item = dict(platform=row["platform"], story_url=link, story_title=row["headline"],
                id=hashlib.sha256((row["platform"]+"\n"+link).encode()).hexdigest()[:24])
    # A remote upload may have succeeded before the news metadata transaction
    # committed. Reuse only an exact published journal receipt, never a guess.
    path = Path(journal) if journal is not None else None
    if path is not None and path.is_file():
        with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True, timeout=5)) as db:
            prior = db.execute("SELECT status,remote_id FROM deliveries WHERE platform=? AND draft_id=? AND story_url=?",
                               (item["platform"],item["id"],link)).fetchone()
        saved = row.get("remote_id")
        if prior and prior[1] and saved and str(saved)!=str(prior[1]):
            return {"status":"needs_reconciliation","published":False,"error":"conflicting_remote_ids"}
        if prior and prior[0]=="published" and prior[1]:
            return {"status":"already_attempted","published":True,"remote_id":prior[1]}
        if prior and prior[0]=="processing" and prior[1]:
            return publish_verified_video(item, confirm=CONFIRMATION, journal=journal,
                                          expected_remote_id=prior[1])
    # A successful upload can outlive a failed news database transaction.
    # Reuse the exact durable journal claim before rendering or sending again.
    prior = None
    if journal is not None and Path(journal).is_file():
        with closing(sqlite3.connect(Path(journal).resolve().as_uri()+"?mode=ro",uri=True,timeout=5)) as receipts:
            prior = receipts.execute(
                "SELECT status,remote_id FROM deliveries WHERE platform=? AND draft_id=? AND story_url=?",
                (item["platform"],item["id"],link)).fetchone()
    if prior and prior[0] in {"published","processing"} and prior[1]:
        saved = row.get("remote_id")
        if saved and str(saved)!=str(prior[1]):
            return {"status":"needs_reconciliation","published":False,"error":"Conflicting saved remote IDs"}
        if prior[0]=="published":
            return {"status":"already_attempted","published":True,"remote_id":str(prior[1])}
        return publish_verified_video(item,confirm=CONFIRMATION,journal=journal,expected_remote_id=str(prior[1]))
    if row["prior_status"] == "processing":
        return publish_verified_video(item, confirm=CONFIRMATION, journal=journal,
                                      expected_remote_id=row["remote_id"] or "")
    video = render_bulletin(row, Path(media)/key[:24])
    record = json.loads(video.with_name("media.json").read_text(encoding="utf-8"))
    _, _, caption = bulletin_text(row, photo_credit=record["photo_credit"])
    with video.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    item.update(youtube_title=row["headline"][:100], youtube_tags=["CartoonTamilan",
                BEATS.get(row["category"], BEATS["animation"])[1], "Tamil", "Shorts"],
                caption=caption, video_file=str(video), video_sha256=digest, thumb_offset=0)
    result = publish_verified_video(item, confirm=CONFIRMATION, journal=journal)
    if result.get("remote_id") and result.get("submitted_sha256") == digest:
        result["news_media"] = record
    return result


def preview_latest(database=DATABASE, media=MEDIA, *, stage=False):
    """Render a currently admitted update without adding a job or calling a social channel."""
    path = Path(database)
    if not path.is_file():
        return {"status": "no_news_yet"}
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        photos = db.execute("SELECT 1 FROM sqlite_master WHERE name='item_photos' AND type='table'").fetchone()
        if photos:
            rows = db.execute("SELECT i.*,p.candidates AS photo_candidates FROM items i "
                              "LEFT JOIN item_photos p USING(source_link) ORDER BY published_at DESC LIMIT 5").fetchall()
        else:
            rows = db.execute("SELECT * FROM items ORDER BY published_at DESC LIMIT 5").fetchall()
    for row in rows:
        key = hashlib.sha256(row["source_link"].encode()).hexdigest()[:24]
        try:
            video = render_bulletin(row, Path(media)/key)
        except (SourcePhotoUnavailable, UnsupportedHeadline):
            continue
        record = json.loads(video.with_name("media.json").read_text(encoding="utf-8"))
        streams = json.loads(subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,codec_name,width,height,channels",
             "-of", "json", str(video)], timeout=30))["streams"]
        preview = dict(record, status="rendered", headline=row["headline"], source=row["source"],
                       file=str(video), streams=streams)
        if stage:
            from ct_v14_video_publish import _publish_video_media_url
            with video.open("rb") as asset:
                digest = hashlib.file_digest(asset, "sha256").hexdigest()
            preview["preview_url"] = _publish_video_media_url({"video_file": str(video), "video_sha256": digest})
        return preview
    return {"status": "waiting_source_photo" if rows else "no_news_yet"}


def _deliver_job(db, row, now, media, journal):
    reason = remote = None
    evidence = None
    try:
        result = _publish_one(row, media, journal)
        remote = result.get("remote_id")
        evidence = result.get("news_media")
        if remote and result.get("published") is True:
            state = "published"
        elif remote and result.get("status") == "processing":
            state = "processing"
        elif result.get("status") == "preflight_wait":
            state = "preflight_wait"
        else:
            state = "needs_reconciliation"
        reason = result.get("error") or result.get("error_type")
    except UnsupportedHeadline:
        state, reason = "preparation_failed", "editorial_translation_hold"
    except SourcePhotoUnavailable:
        state, reason = "waiting_source_photo", "No usable photo from the official update"
    except (PermissionError, ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        # A local error can retry through the same durable publisher claim.
        state = "processing" if row["prior_status"] == "processing" else "preparation_failed"
        reason = type(exc).__name__
    delay = {"processing": 2, "preparation_failed": 15, "preflight_wait": 15, "waiting_source_photo": 30}.get(state, 0)
    if reason == "editorial_translation_hold":
        delay = 24 * 60  # keep the job; allow other news to progress
    next_at = (now + timedelta(minutes=delay)).isoformat()
    with db:
        db.execute("UPDATE jobs SET status=?,next_at=?,updated=?,remote_id=COALESCE(?,remote_id),reason=? "
                   "WHERE platform=? AND source_link=?",
                   (state, next_at, now.isoformat(), remote, reason, row["platform"], row["source_link"]))
        if evidence and remote and state in {"published", "processing"}:
            # Original graphics have no external hostname. The historical
            # post_media schema is NOT NULL; an empty string represents no host.
            # Optional metadata failure must never undo a durable upload state.
            origin=evidence.get("photo_origin")
            host=evidence.get("photo_host")
            if origin=="original_editorial_graphic" and host is None:
                host=""
            fields=(evidence.get("format"),origin,host,evidence.get("music_mood"))
            if all(isinstance(v,str) for v in fields):
                db.execute("SAVEPOINT news_media_evidence")
                try:
                    db.execute("INSERT OR REPLACE INTO post_media VALUES (?,?,?,?,?,?,?)",
                               (row["source_link"],row["platform"],remote,*fields))
                except sqlite3.IntegrityError:
                    db.execute("ROLLBACK TO news_media_evidence")
                finally:
                    db.execute("RELEASE news_media_evidence")
        if row["platform"] == "youtube_short" and state == "preflight_wait" and reason == YOUTUBE_INVALID_GRANT:
            db.execute("INSERT OR REPLACE INTO pauses VALUES (?,?)", (row["platform"], next_at))
    return state


def deliver_news(now=None, *, database=DATABASE, media=MEDIA, journal=JOURNAL):
    # The caller holds the news cron lock. The publisher also journals the claim before network I/O.
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    if (not enabled() or os.getenv("CT_V14_LIVE_PUBLISH") != "YES_I_APPROVE_V14"
            or os.getenv("DRY_RUN", "true").strip().lower() != "false"):
        return {"status": "paused"}
    outcomes = {}
    with closing(_connect(database)) as db:
        # Only enable reclassification with the tested merged cooldown publisher.
        # Without it, leave the queue unchanged.
        import ct_v14_video_publish as publisher
        if (getattr(publisher,"YOUTUBE_UPLOAD_LIMIT",None)=="YouTube uploadLimitExceeded"
                and callable(getattr(publisher,"_youtube_session_post",None))
                and os.getenv(ENABLE_FLAGS["youtube_short"],"").strip().lower()=="true"):
            from ct_v20_youtube_recovery import requeue_preflight
            outcomes["youtube_recovery"]=requeue_preflight(db,journal,now)
        for platform in PLATFORMS:
            if os.getenv(ENABLE_FLAGS[platform], "").strip().lower() != "true":
                outcomes[platform] = "disabled"
                continue
            # Poll an accepted remote ID even when fresh releases keep filling the queue.
            poll = db.execute("""
                SELECT i.*,j.platform,j.status AS prior_status,j.remote_id FROM jobs j JOIN items i USING(source_link)
                WHERE platform=? AND status='processing' AND next_at<=?
                ORDER BY next_at,published_at,source_link LIMIT 1
            """, (platform, now.isoformat())).fetchone()
            if poll:
                outcomes[platform] = _deliver_job(db, poll, now, media, journal)
            fresh = db.execute("""
                SELECT i.*,j.platform,j.status AS prior_status,a.candidates AS photo_candidates
                FROM jobs j JOIN items i USING(source_link) LEFT JOIN item_photos a USING(source_link)
                WHERE j.platform=? AND status IN ('pending','preflight_wait','preparation_failed','waiting_source_photo')
                  AND next_at<=? AND NOT EXISTS(SELECT 1 FROM pauses WHERE platform=j.platform AND until>?)
                ORDER BY (status='preflight_wait') DESC,next_at,published_at,source_link LIMIT 1
            """, (platform, now.isoformat(), now.isoformat())).fetchone()
            if fresh:
                outcomes[platform] = _deliver_job(db, fresh, now, media, journal)
    return outcomes


def _permalink(platform, remote_id):
    from urllib.parse import urljoin, urlsplit
    import requests
    from social.meta_common import graph_get, MetaAPIError
    if platform == "youtube_short":
        return "https://www.youtube.com/shorts/" + remote_id
    token = os.getenv("META_PAGE_ACCESS_TOKEN")
    if not token or not str(remote_id).isdigit():
        return None
    field, domain = (("permalink", "instagram.com") if platform == "instagram_reel"
                     else ("permalink_url", "facebook.com"))
    try:
        data = graph_get(str(remote_id), token, {"fields": field})
        value = data.get(field)
        if value:
            url = urljoin("https://www."+domain, value)
            parts = urlsplit(url)
            if parts.scheme == "https" and parts.hostname in {domain, "www."+domain} and not parts.username:
                return url
    except (ValueError, requests.RequestException, MetaAPIError):
        pass
    return None


def delivery_report(database=DATABASE, *, provider_links=False):
    path = Path(database)
    result = {"counts": {}, "latest_published": {}, "source_photo_music": {}, "last_issue": {}}
    if not path.is_file():
        return result
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        has_media = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='post_media'").fetchone()
        for p, s, count in db.execute("SELECT platform,status,count(*) FROM jobs GROUP BY platform,status"):
            result["counts"].setdefault(p, {})[s] = count
        for platform in PLATFORMS:
            row = db.execute("SELECT updated,remote_id,source,headline,source_link FROM jobs JOIN items USING(source_link) "
                             "WHERE platform=? AND status='published' AND remote_id IS NOT NULL ORDER BY updated DESC LIMIT 1",
                             (platform,)).fetchone()
            if row:
                result["latest_published"][platform] = dict(row)
                if provider_links:
                    link = _permalink(platform, row["remote_id"])
                    if link:
                        result["latest_published"][platform]["permalink"] = link
            issue = db.execute("SELECT updated,status,reason FROM jobs WHERE platform=? AND reason IS NOT NULL "
                               "ORDER BY updated DESC LIMIT 1", (platform,)).fetchone()
            if issue:
                result["last_issue"][platform] = dict(issue)
            if has_media:
                receipt = db.execute("""
                    SELECT j.remote_id,j.updated,i.headline,m.photo_origin,m.photo_host,m.music_mood
                    FROM jobs j JOIN items i USING(source_link) JOIN post_media m USING(source_link,platform,remote_id)
                    WHERE j.platform=? AND j.status='published' AND m.format=?
                    ORDER BY j.updated DESC LIMIT 1
                """, (platform, FORMAT)).fetchone()
                if receipt:
                    record = dict(receipt)
                    if provider_links:
                        latest = result["latest_published"].get(platform, {})
                        link = (latest.get("permalink") if latest.get("remote_id") == record["remote_id"]
                                else _permalink(platform, record["remote_id"]))
                        if link:
                            record["permalink"] = link
                    result["source_photo_music"][platform] = record
    return result


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Preview the latest official news Reel")
    parser.add_argument("--stage-preview", action="store_true", help="Also verify the MP4 on the public media host")
    args = parser.parse_args()
    print(json.dumps({"news_preview": preview_latest(stage=args.stage_preview)}, ensure_ascii=False))
