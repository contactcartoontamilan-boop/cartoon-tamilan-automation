"""Durable delivery of attributable anime and animation news to the three video channels."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import os
from pathlib import Path
import sqlite3
import subprocess

from ct_v14_news_media import BEATS, bulletin_text, render_bulletin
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
            if inserted.rowcount == 1:
                count += 1
                db.executemany("INSERT INTO jobs(source_link,platform,status,next_at,updated) VALUES (?,?,'pending',?,?)",
                               [(row["source_link"], p, now.isoformat(), now.isoformat()) for p in PLATFORMS])
    return count


def _publish_one(row, media, journal):
    link = row["source_link"]
    key = hashlib.sha256(link.encode()).hexdigest()
    item = dict(platform=row["platform"], story_url=link, story_title=row["headline"],
                id=hashlib.sha256((row["platform"]+"\n"+link).encode()).hexdigest()[:24])
    if row["prior_status"] == "processing":
        return publish_verified_video(item, confirm=CONFIRMATION, journal=journal,
                                      expected_remote_id=row["remote_id"] or "")
    video = render_bulletin(row, Path(media)/key[:24])
    with video.open("rb") as stream:
        digest = hashlib.sha256()
        for block in iter(lambda: stream.read(1024*1024), b""):
            digest.update(block)
    _, _, caption = bulletin_text(row)
    item.update(youtube_title=row["headline"][:100], youtube_tags=["CartoonTamilan",
                BEATS.get(row["category"], BEATS["animation"])[1], "Tamil", "Shorts"],
                caption=caption, video_file=str(video), video_sha256=digest.hexdigest())
    return publish_verified_video(item, confirm=CONFIRMATION, journal=journal)


def _deliver_job(db, row, now, media, journal):
    reason = remote = None
    try:
        result = _publish_one(row, media, journal)
        remote = result.get("remote_id")
        if remote and result.get("published") is True:
            state = "published"
        elif remote and result.get("status") == "processing":
            state = "processing"
        elif result.get("status") == "preflight_wait":
            state = "preflight_wait"
        else:
            state = "needs_reconciliation"
        reason = result.get("error") or result.get("error_type")
    except (PermissionError, ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        # A local error can retry through the same durable publisher claim.
        state = "processing" if row["prior_status"] == "processing" else "preparation_failed"
        reason = type(exc).__name__
    delay = {"processing": 2, "preparation_failed": 15, "preflight_wait": 15}.get(state, 0)
    next_at = (now + timedelta(minutes=delay)).isoformat()
    with db:
        db.execute("UPDATE jobs SET status=?,next_at=?,updated=?,remote_id=COALESCE(?,remote_id),reason=? "
                   "WHERE platform=? AND source_link=?",
                   (state, next_at, now.isoformat(), remote, reason, row["platform"], row["source_link"]))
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
                SELECT i.*,j.platform,j.status AS prior_status FROM jobs j JOIN items i USING(source_link)
                WHERE j.platform=? AND status IN ('pending','preflight_wait','preparation_failed')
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
    result = {"counts": {}, "latest_published": {}, "last_issue": {}}
    if not path.is_file():
        return result
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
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
    return result
