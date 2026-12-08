#!/usr/bin/env python3
"""Fail-closed, account-verified cleanup of generated V14 story and news media.

Preview is the default. A preview records successful verification receipts but
never deletes media. Run from the project root with the existing .env loaded.
"""
import argparse
from collections import Counter, defaultdict
from contextlib import ExitStack, closing
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3

from ct_v14_scheduler import SCHEDULE, STATE, VIDEO_PLATFORMS, _jobs, _lock
import ct_v14_social_publish as image
import ct_v14_video_publish as video
from ct_v14_news_publish import DATABASE, JOURNAL as NEWS_JOURNAL, MEDIA, PLATFORMS
from social.meta_common import graph_get

RETENTION = timedelta(hours=24)
EVIDENCE = Path("data/v14_cleanup_verification.sqlite3")
EXTS = {".mp4", ".jpg", ".jpeg", ".png", ".webp", ".gif", ".wav",
        ".mp3", ".m4a", ".aac", ".srt", ".vtt"}
BUNDLE = re.compile(r"batches/(feed|video)/\d{4}-\d{2}-\d{2}/\d{2}(?:-alternate-\d+)?")
MAX_PAGES = 3
MAX_SINGLE_LOOKUPS = 60


def utcnow():
    return datetime.now(timezone.utc)


def timestamp(value):
    try:
        t = datetime.fromisoformat(value)
        return t.astimezone(timezone.utc) if t.tzinfo else None
    except (TypeError, ValueError):
        return None


def readonly(path):
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=10)


def account_for(platform):
    if platform.startswith("instagram"):
        return os.getenv("INSTAGRAM_USER_ID", "").strip()
    if platform.startswith("facebook"):
        return os.getenv("META_PAGE_ID", "").strip()
    if platform.startswith("youtube"):
        return os.getenv("YOUTUBE_CHANNEL_ID", "").strip()
    return ""


def attachment_ids(edge):
    for row in (edge or {}).get("data", []):
        target = (row.get("target") or {}).get("id")
        if target:
            yield str(target)
        yield from attachment_ids(row.get("subattachments"))


class Remote:
    def __init__(self):
        self.cache = {}
        self.single = 0
        self.token = os.getenv("META_PAGE_ACCESS_TOKEN", "")
        self.yt = {}

    def listing(self, account, edge, fields):
        key = (account, edge, fields)
        if key not in self.cache:
            rows = {}
            self.cache[key] = rows
            if not self.token or not account.isdigit():
                return rows
            params = {"fields": fields, "limit": 100}
            for _ in range(MAX_PAGES):
                page = graph_get(account + "/" + edge, self.token, params)
                for row in page.get("data", []):
                    if row.get("id"):
                        rows[str(row["id"])] = row
                after = ((page.get("paging") or {}).get("cursors") or {}).get("after")
                if not (page.get("paging") or {}).get("next") or not after or after == params.get("after"):
                    break
                params["after"] = after
        return self.cache[key]

    def prefetch_youtube(self, ids):
        account = account_for("youtube_short")
        if not re.fullmatch(r"UC[A-Za-z0-9_-]{22}", account):
            return
        ids = sorted(set(x for x in ids if re.fullmatch(r"[A-Za-z0-9_-]{11}", x)
                         and x not in self.yt))
        for i in range(0, len(ids), 50):
            self.yt.update(video.youtube_visibility(ids[i:i + 50]))

    def confirmed(self, platform, rid, account):
        if platform in video.YOUTUBE_PLATFORMS:
            row = self.yt.get(rid, {})
            return row.get("state") == "published" and row.get("channelId") == account
        if platform in {"instagram", "instagram_reel", "instagram_story"}:
            if platform == "instagram_story":
                return rid in self.listing(account, "stories", "id")
            row = self.listing(account, "media", "id,media_type,permalink").get(rid, {})
            wanted = "IMAGE" if platform == "instagram" else "VIDEO"
            return row.get("media_type") == wanted and bool(row.get("permalink"))
        if platform == "facebook":
            rows = self.listing(account, "published_posts",
                                "id,is_published,permalink_url,attachments{target{id},subattachments{target{id}}}")
            return any(row.get("is_published") is True and row.get("permalink_url")
                       and (rid == key or rid in set(attachment_ids(row.get("attachments"))))
                       for key, row in rows.items())
        if platform == "facebook_reel":
            if rid not in self.listing(account, "video_reels", "id"):
                return False
            if self.single >= MAX_SINGLE_LOOKUPS:
                return False
            self.single += 1
            return video._facebook_reel_status(rid) == "published"
        # Unimplemented platforms must never authorize deletion.
        return False


def journal_confirms(journal, platform, link, rid):
    return bool(journal.execute(
        "SELECT 1 FROM deliveries WHERE platform=? AND story_url=? AND remote_id=? AND status='published'",
        (platform, link, rid)).fetchone())


class Guard:
    def __init__(self, proof, remote, report):
        self.proof, self.remote, self.report = proof, remote, report
        proof.execute("""CREATE TABLE IF NOT EXISTS verified (
            platform TEXT, account TEXT, remote_id TEXT, first_seen TEXT NOT NULL,
            last_seen TEXT NOT NULL, PRIMARY KEY(platform,account,remote_id))""")
        proof.commit()

    def ready(self, platform, link, status, updated, rid, journal):
        updated = timestamp(updated)
        account = account_for(platform)
        if status != "published" or not updated or not rid or not account:
            self.report["held_local_or_account"] += 1
            return False
        if not journal_confirms(journal, platform, link, rid):
            self.report["held_journal"] += 1
            return False
        key = (platform, account, rid)
        old = self.proof.execute(
            "SELECT first_seen FROM verified WHERE platform=? AND account=? AND remote_id=?", key).fetchone()
        first = timestamp(old[0]) if old else None
        # A Story expires naturally; an earlier positive account listing is required.
        # Non-ephemeral content must be positively verified again before deletion.
        if platform == "instagram_story" and first and utcnow() >= max(first, updated) + RETENTION:
            self.report["verified_story_receipt"] += 1
            return True
        try:
            ok = self.remote.confirmed(platform, rid, account)
        except Exception:
            self.report["held_api_error"] += 1
            return False
        if not ok:
            self.report["held_not_visible"] += 1
            return False
        now = utcnow()
        with self.proof:
            self.proof.execute(
                """INSERT INTO verified VALUES (?,?,?,?,?)
                ON CONFLICT(platform,account,remote_id) DO UPDATE SET last_seen=excluded.last_seen""",
                (*key, now.isoformat(), now.isoformat()))
        if now < max(first or now, updated) + RETENTION:
            self.report["held_24h"] += 1
            return False
        self.report["verified_for_cleanup"] += 1
        return True


def remote_id(job, detail):
    if not isinstance(detail, dict):
        return ""
    if detail.get("remote_id"):
        return str(detail["remote_id"])
    matches = [r for r in detail.get("results", []) if isinstance(r, dict)
               and r.get("platform") == job["platform"] and r.get("remote_id")
               and (r.get("status") == "published" or
                    (r.get("status") == "already_attempted" and r.get("previous_status") == "published"))]
    return str(matches[0]["remote_id"]) if len(matches) == 1 else ""


def eligible_files(folder, paths):
    for f in paths:
        if f.suffix.lower() not in EXTS or f.is_symlink() or not f.is_file():
            continue
        # Refuse symlinked ancestors, out-of-bundle paths and hardlinked assets.
        if f.resolve() != f.absolute() or not f.resolve().is_relative_to(folder):
            continue
        st = f.stat()
        if st.st_nlink == 1 and st.st_mtime <= (utcnow() - RETENTION).timestamp():
            yield f


def clean(files, report, apply):
    for f in files:
        st = f.stat()
        if apply:
            f.unlink()
        report["files"] += 1
        report["bytes"] += st.st_size


def story_cleanup(guard, apply):
    root = Path("output/v14/image_posts").resolve()
    groups = defaultdict(list)
    with ExitStack() as stack:
        for name in ("feed", "video", "delivery", "schedule"):
            if not stack.enter_context(_lock(SCHEDULE, name)):
                guard.report["story_busy"] += 1
                return
        db = stack.enter_context(closing(readonly(STATE)))
        journals = {
            True: stack.enter_context(closing(readonly(video.JOURNAL))),
            False: stack.enter_context(closing(readonly(image.JOURNAL)))}
        states = {k: (s, t, json.loads(d or "{}")) for k, s, t, d in
                  db.execute("SELECT job_id,status,updated_at,detail FROM jobs")}
        for job in _jobs(SCHEDULE):
            bundle = job.get("bundle")
            if isinstance(bundle, str) and BUNDLE.fullmatch(bundle):
                folder = root / bundle
                if folder.is_dir() and folder.resolve() == folder:
                    groups[folder].append(job)
        candidates = []
        for folder, jobs in groups.items():
            files = list(eligible_files(folder, folder.rglob("*")))
            # Still verify recent media, especially ephemeral Stories, before 24h elapses.
            if files or any(f.is_file() and f.suffix.lower() in EXTS for f in folder.rglob("*")):
                candidates.append((folder, jobs, files))
        guard.remote.prefetch_youtube([remote_id(j, states.get(j["id"], ("", "", {}))[2])
            for _, jobs, _ in candidates for j in jobs if j["platform"] in video.YOUTUBE_PLATFORMS
            and states.get(j["id"], ("", "", {}))[0] == "published"])
        for folder, jobs, files in candidates:
            checks = []
            for j in jobs:
                s, t, d = states.get(j["id"], ("", "", {}))
                checks.append(guard.ready(j["platform"], j["story_url"], s, t,
                                          remote_id(j, d), journals[j["platform"] in VIDEO_PLATFORMS]))
            if checks and all(checks):
                clean(files, guard.report, apply)


def news_cleanup(guard, apply):
    root = MEDIA.resolve()
    with ExitStack() as stack:
        if not stack.enter_context(_lock(SCHEDULE, "news")):
            guard.report["news_busy"] += 1
            return
        db = stack.enter_context(closing(readonly(DATABASE)))
        journal = stack.enter_context(closing(readonly(NEWS_JOURNAL)))
        groups = defaultdict(list)
        for row in db.execute("SELECT source_link,platform,status,updated,remote_id FROM jobs"):
            groups[row[0]].append(row)
        candidates = []
        for link, rows in groups.items():
            folder = root / hashlib.sha256(link.encode()).hexdigest()[:24]
            if folder.is_dir() and folder.resolve() == folder and any(folder.glob("*/bulletin.mp4")):
                candidates.append((folder, link, rows))
        guard.remote.prefetch_youtube([str(r[4]) for _, _, rows in candidates for r in rows
                                      if r[1] in video.YOUTUBE_PLATFORMS and r[2] == "published" and r[4]])
        for folder, link, rows in candidates:
            checks = [guard.ready(r[1], link, r[2], r[3], str(r[4] or ""), journal) for r in rows]
            if {r[1] for r in rows} != set(PLATFORMS) or not all(checks):
                continue
            for manifest in folder.glob("*/media.json"):
                if manifest.resolve() != manifest.absolute():
                    continue
                record = json.loads(manifest.read_text())
                if record.get("source_link") != link or record.get("format") != manifest.parent.name:
                    continue
                lockpath = manifest.parent / ".render.lock"
                if lockpath.is_symlink():
                    continue
                with lockpath.open("a") as lock:
                    try:
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        continue
                    clean(eligible_files(manifest.parent, (manifest.parent / n for n in
                          ("bulletin.mp4", "cover.jpg"))), guard.report, apply)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Delete verified media; preview is default")
    args = parser.parse_args()
    report = Counter()
    EVIDENCE.parent.mkdir(exist_ok=True)
    with _lock(SCHEDULE, "verified_cleanup") as acquired:
        if not acquired:
            print("Cleanup already running")
            return
        with closing(sqlite3.connect(EVIDENCE, timeout=10)) as proof:
            guard = Guard(proof, Remote(), report)
            for worker in (story_cleanup, news_cleanup):
                try:
                    worker(guard, args.apply)
                except Exception as exc:
                    report[worker.__name__ + "_error_" + type(exc).__name__] += 1
    print(json.dumps({"mode": "apply" if args.apply else "preview",
          "files": report["files"], "GiB": round(report["bytes"] / 1024**3, 3),
          "deleted": report["files"] if args.apply else 0,
          "checks": dict(report)}, sort_keys=True))


if __name__ == "__main__":
    main()
