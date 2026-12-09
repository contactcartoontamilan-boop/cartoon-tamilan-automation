#!/usr/bin/env python3
"""Oracle cron worker for automatically scheduled V14 Instagram/Facebook drafts.

Plan one feed story each IST hour and three ordered episode releases per day.
Both use the verified assets saved with their slot and the existing journals.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import socket
import sqlite3
import time
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from ct_v14_social_publish import CONFIRMATION, run
from ct_episode_discovery import NoReadyEpisode, canonical_story, next_feed_episode, next_ongoing_episode
from ct_v14_video_publish import (ENABLE_FLAGS, SOURCE_PLATFORMS, YOUTUBE_INVALID_GRANT,
                                  YOUTUBE_PLATFORMS, VideoPreparationError, run as run_video)
from v12_story_reader import owned_story_url

SCHEDULE = Path("data/v14_scheduled_posts.json")
STATE = Path("data/v14_scheduler.sqlite3")
ALLOWED = {"instagram", "facebook", "x"}
REQUIRED_IMAGE_PLATFORMS = {"instagram", "facebook"}
VIDEO_PLATFORMS = {"instagram_reel", "instagram_story", "facebook_reel", "youtube_short", "youtube_full_episode"}
IST = ZoneInfo("Asia/Kolkata")
VIDEO_HOURS = (9, 12, 18)


def _video_times(local):
    midnight = local.astimezone(IST).replace(hour=0, minute=0, second=0, microsecond=0)
    return [midnight + timedelta(days=day, hours=hour) for day in (0, 1) for hour in VIDEO_HOURS]


def _video_due(job):
    when = datetime.fromisoformat(job["scheduled_at"]).astimezone(IST)
    # Already-commissioned episodes take the corresponding slot on the new timetable.
    return when.replace(hour={0: 9, 8: 12, 16: 18}.get(when.hour, when.hour))


def read_jobs(path: Path = SCHEDULE) -> list[dict]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or payload.get("published") is not False:
        raise ValueError("Schedule must be an unpublished JSON object")
    jobs = payload.get("jobs")
    if not isinstance(jobs, list):
        raise ValueError("Schedule jobs must be a list")
    seen = set()
    for job in jobs:
        if not isinstance(job, dict):
            raise ValueError("Each scheduled job must be an object")
        job_id = job.get("id")
        platform = job.get("platform")
        story_url = job.get("story_url")
        scheduled_at = job.get("scheduled_at")
        if not isinstance(job_id, str) or not job_id.strip() or job_id in seen:
            raise ValueError("Each job needs a unique non-empty id")
        seen.add(job_id)
        if platform not in ALLOWED | VIDEO_PLATFORMS:
            raise ValueError("Unsupported scheduled platform")
        if not owned_story_url(story_url):
            raise ValueError("Scheduled story must be an owned CartoonTamilan URL")
        if job.get("published") is not False:
            raise ValueError("Schedule entries must begin unpublished")
        try:
            dt = datetime.fromisoformat(scheduled_at)
        except (TypeError, ValueError) as exc:
            raise ValueError("scheduled_at must be an ISO timestamp with timezone") from exc
        if dt.tzinfo is None or dt.utcoffset() is None:
            raise ValueError("scheduled_at must include a timezone offset")
    return jobs


def init_state(path: Path = STATE) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=30)
    db.execute("""CREATE TABLE IF NOT EXISTS jobs (
        job_id TEXT PRIMARY KEY, status TEXT NOT NULL,
        updated_at TEXT NOT NULL, detail TEXT
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS preparation (
        slot TEXT PRIMARY KEY, story TEXT, attempted_at TEXT NOT NULL, message TEXT
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS video_slots (
        slot TEXT NOT NULL, platform TEXT NOT NULL, job_id TEXT NOT NULL,
        PRIMARY KEY (slot,platform)
    )""")
    db.commit()
    return db


@contextmanager
def _lock(path, name, *, wait=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_name(path.name + "." + name + ".lock").open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
        else:
            yield True


def _jobs(path):
    return read_jobs(path) if path.exists() else []


def _append(path, new, *, updates=None):
    # Feed and long video preparation can finish in different cron processes.
    with _lock(path, "schedule", wait=True):
        payload = (json.loads(path.read_text()) if path.exists()
                   else {"version": 14, "published": False, "jobs": []})
        ids = {j["id"] for j in _jobs(path)}
        if updates:
            if not updates.keys() <= ids:
                raise ValueError("Scheduled bundle changed before assignment")
            for job in payload["jobs"]:
                if job["id"] in updates:
                    job.update(updates[job["id"]])
        payload["jobs"].extend(j for j in new if j["id"] not in ids)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(path)


def _slot_key(kind, when):
    return f"batches/{kind}/{when:%Y-%m-%d/%H}"


def _episode_history(jobs):
    history = {}
    for job in jobs:
        if job.get("program") == "video":
            history.setdefault(job["series_key"], set()).add(job["episode_number"])
    return history


def _feed_story(jobs, reserved):
    usage = {}
    for job in jobs:
        if job["platform"] in REQUIRED_IMAGE_PLATFORMS:
            key = canonical_story(job["story_url"])
            usage[key] = max(usage.get(key, 0), int(job.get("repost_round", 0)) + 1)
    story = next_feed_episode(usage, reserved["story_url"] if reserved else None)
    cycle = (int(reserved.get("repost_round", 0)) if reserved
             else usage.get(canonical_story(story["link"]), 0))
    return story, cycle


def _prepare_bundle(folder, story, kind, platforms, cycle):
    from ct_v14_image_post import prepare_image_posts
    from ct_v14_social_queue import prepare_social_queue

    # A verified queue is the final on-disk checkpoint before the schedule commit.
    index = folder / "social_queue.json"
    # Keep both the existing production limit and the stricter local-scenes guard.
    if not index.is_file() and os.getenv("CT_V15_AUTO_LOCAL_SCENES", "").lower() == "true":
        from ct_v15_auto_scenes import disk_guard
        disk_guard(folder.parent if folder.parent.is_dir() else Path.cwd())
    if index.is_file():
        queue = json.loads(index.read_text(encoding="utf-8"))
    else:
        import shutil
        disk = shutil.disk_usage(Path("."))
        if disk.used / disk.total >= 0.80:
            raise ValueError("Storage protection: disk usage >= 80%")
        preview = prepare_image_posts(outdir=folder, story=story, repost_round=cycle)
        if preview["stories_prepared"] != 1:
            failures = preview.get("failures") or []
            raise ValueError(failures[0]["reason"] if failures else "No episode artwork prepared")
        if kind == "video":
            from ct_v14_hourly_media import prepare_hourly_media
            if os.getenv("CT_V14_LOCAL_VOICE_ENABLED", "true").lower() != "true":
                raise ValueError("Daily episode videos require narration")
            media = prepare_hourly_media(folder)
            if media.get("generated_media_count") != 1:
                failures = media.get("errors") or []
                raise ValueError(str(failures[0] if failures else media["status"])[:350])
        queue = prepare_social_queue(folder, repost_round=cycle)
    items = {}
    for platform in platforms:
        video = platform in VIDEO_PLATFORMS
        rows = queue["reel_short_requirements" if video else "image_post_queue"]
        source = SOURCE_PLATFORMS[platform] if video else platform
        matches = [r for r in rows if r.get("platform") == source
                   and r.get("story_url") == story["link"] and r.get("published") is False]
        if len(matches) != 1:
            raise ValueError("Missing unique verified asset for " + platform)
        item = matches[0]
        if video and (item["status"] != "draft_video_ready_review" or not item.get("video_sha256")):
            # This bundle has not been committed or delivered and can be rebuilt.
            index.unlink(missing_ok=True)
            raise ValueError(platform + ": " + str(item.get("video_validation_error") or item["status"]))
        items[platform] = ({"video_sha256": item["video_sha256"]} if video
                           else {"source_draft_id": item["id"]})
    return items


def _video_assignment(jobs, states, platforms, local, now):
    active = [j for j in jobs if not j.get("held_for_series")]
    occupied = {_video_due(j) for j in active}
    legacy = {_video_due(j) for j in active if datetime.fromisoformat(j["scheduled_at"]) <= now
              and _video_due(j) != datetime.fromisoformat(j["scheduled_at"])}
    times = _video_times(local)
    current = next((t for t in times if t == local and t not in occupied), None)
    when = current or next(t for t in times if t > local and t not in legacy)
    stalled = {j["series_key"] for j in jobs if j["platform"] in platforms and
               states.get(j["id"]) in {"blocked", "needs_reconciliation", "waiting_previous_episode",
                                       "retry_shortened", "finish_pending"}}
    existing = [j for j in active if _video_due(j) == when]
    if existing and (when <= now or any(j["series_key"] not in stalled or j["id"] in states for j in existing)):
        return None
    held = [j for j in jobs if j.get("held_for_series")]
    resume = []
    for first in held:
        if first["series_key"] in stalled:
            continue
        bundle = [j for j in held if j["bundle"] == first["bundle"]]
        earlier = [j for j in jobs if j["series_key"] == first["series_key"]
                   and j["episode_number"] < first["episode_number"] and j["platform"] in platforms]
        if {j["platform"] for j in bundle} == set(platforms) and all(states.get(j["id"]) == "published" for j in earlier):
            resume = bundle
            break
    suffix = ""
    if existing:
        versions = {j["bundle"] for j in jobs if _video_due(j) == when}
        suffix = f"-alternate-{len(versions)}"
    return when, stalled | {j["series_key"] for j in held}, existing, resume, suffix


def _assign_verified(schedule, db, rows, hold, resume, when):
    # No live delivery can start between checking receipts and replacing the slot.
    updates = {j["id"]: {"held_for_series": True} for j in hold}
    updates.update({j["id"]: {"held_for_series": False, "scheduled_at": when.isoformat()} for j in resume})
    with _lock(schedule, "delivery", wait=True):
        if any(db.execute("SELECT 1 FROM jobs WHERE job_id=?", (key,)).fetchone() for key in updates):
            return False
        _append(schedule, rows, updates=updates)
        return True


def _partially_ready_video(jobs, states, platforms, hold):
    """Find the earliest reserved episode that can progress on at least one channel."""
    by_stream = {}
    for job in jobs:
        if job["platform"] in platforms and states.get(job["id"]) != "published":
            channel = (job["series_key"], job["platform"])
            by_stream[channel] = min(job["episode_number"], by_stream.get(channel, job["episode_number"]))
    def ready(bundle):
        return any(job["episode_number"] <= by_stream.get((job["series_key"], job["platform"]), job["episode_number"])
                   for job in bundle if job["platform"] in platforms)
    if hold and ready(hold):
        return hold, set()
    held = {}
    for job in jobs:
        if job.get("held_for_series"):
            held.setdefault(job["bundle"], []).append(job)
    for bundle in sorted(held.values(), key=lambda rows: (rows[0]["episode_number"], rows[0]["scheduled_at"])):
        if {j["platform"] for j in bundle} == set(platforms) and ready(bundle):
            return bundle, set()
    unavailable = {s for s, _ in by_stream if all((s, p) in by_stream for p in platforms)}
    unavailable.update(rows[0]["series_key"] for rows in held.values())
    return [], unavailable


def _plan(kind, outdir, schedule_path, db, now):
    with _lock(schedule_path, kind) as acquired:
        if not acquired:
            return {"status": "preparing"}
        jobs = _jobs(schedule_path)
        states = dict(db.execute("SELECT job_id,status FROM jobs"))
        local = now.astimezone(IST).replace(minute=0, second=0, microsecond=0)
        reserved = None
        hold, suffix = [], ""
        if kind == "feed":
            when = local
            platforms = ["instagram", "facebook"]
            if os.getenv("CT_V14_ENABLE_X", "").lower() == "true":
                platforms.append("x")
            # Honour legacy jobs in this very hour, including an uncertain send.
            occupied = [j for j in jobs if j["platform"] in platforms
                        and datetime.fromisoformat(j["scheduled_at"]).astimezone(IST)
                        .replace(minute=0, second=0, microsecond=0) == when
                        and (j.get("program") == "feed" or states.get(j["id"]) != "blocked")]
            platforms = [p for p in platforms if all(j["platform"] != p for j in occupied)]
            if not platforms:
                return {"status": "scheduled_this_hour"}
            reserved = next(iter(occupied), None)
        else:
            platforms = [p for p, flag in ENABLE_FLAGS.items()
                         if os.getenv(flag, "").strip().lower() == "true"]
            if not platforms:
                return {"status": "video_platforms_disabled"}
            video_jobs = [j for j in jobs if j.get("program") == "video"]
            assignment = _video_assignment(video_jobs, states, platforms, local, now)
            if assignment is None:
                return {"status": "scheduled_due_video_slots"}
            when, deferred, hold, resume, suffix = assignment
            if resume:
                changed = _assign_verified(schedule_path, db, [], hold, resume, when)
                return {"status": "scheduled" if changed else "delivery_started",
                        "slot": when.isoformat(), "reused_bundle": resume[0]["bundle"]}
        key = _slot_key(kind, when) + suffix
        row = db.execute("SELECT story,attempted_at,message FROM preparation WHERE slot=?",
                         (key,)).fetchone()
        if row and now - datetime.fromisoformat(row[1]) < timedelta(minutes=5):
            return {"status": "preparation_retry_wait", "slot": key, "reason": row[2]}
        saved = json.loads(row[0]) if row and row[0] else None
        db.execute("INSERT INTO preparation(slot,attempted_at) VALUES (?,?) "
                   "ON CONFLICT(slot) DO UPDATE SET attempted_at=excluded.attempted_at",
                   (key, now.isoformat()))
        db.commit()
        try:
            if saved:
                story, cycle = saved
            else:
                if kind == "video":
                    history = _episode_history(jobs)
                    try:
                        story = next_ongoing_episode(history, deferred_series=deferred)
                    except NoReadyEpisode:
                        if not deferred:
                            raise
                        batch, unavailable = _partially_ready_video(video_jobs, states, platforms, hold)
                        if batch:
                            if batch == hold:
                                return {"status": "scheduled_due_video_slots"}
                            changed = _assign_verified(schedule_path, db, [], hold, batch, when)
                            return {"status": "scheduled" if changed else "delivery_started",
                                    "slot": when.isoformat(), "reused_bundle": batch[0]["bundle"]}
                        if unavailable == deferred:
                            raise
                        story = next_ongoing_episode(history, deferred_series=unavailable)
                    cycle = 0
                else:
                    story, cycle = _feed_story(jobs, reserved)
                db.execute("UPDATE preparation SET story=? WHERE slot=?",
                           (json.dumps([story, cycle], ensure_ascii=False), key))
                db.commit()
            items = _prepare_bundle(Path(outdir) / key, story, kind, platforms, cycle)
            rows = [{"id": f"v14-{platform}-{kind}-{when:%Y%m%d%H}{suffix}",
                     "platform": platform, "program": kind, "bundle": key,
                     "scheduled_at": when.isoformat(), "published": False,
                     "story_url": story["link"], "series_key": story.get("parent_url"),
                     "series_title": story.get("parent_title"),
                     "episode_number": story.get("episode_number"),
                     "repost_round": cycle, **fields} for platform, fields in items.items()]
            if hold:
                if not _assign_verified(schedule_path, db, rows, hold, [], when):
                    return {"status": "delivery_started", "slot": key}
            else:
                _append(schedule_path, rows)
            db.execute("UPDATE preparation SET message=NULL WHERE slot=?", (key,))
            db.commit()
            return {"status": "scheduled", "slot": key, "jobs": len(rows),
                    "series": story.get("parent_title"), "episode": story.get("episode_number")}
        except Exception as exc:
            message = str(exc)[:350]
            db.execute("UPDATE preparation SET message=? WHERE slot=?", (message, key))
            db.commit()
            return {"status": "preparation_failed", "slot": key, "reason": message}


def _deliver(outdir, job):
    folder = Path(outdir).resolve()
    if "bundle" in job:
        bundle = (folder / job["bundle"]).resolve()
        if not bundle.is_relative_to(folder / "batches"):
            raise ValueError("Scheduled bundle lies outside the batch directory")
        folder = bundle
    args = dict(platform=job["platform"], story_url=job["story_url"], live=True,
                confirm=CONFIRMATION, delivery_cycle=int(job.get("repost_round", 0)))
    if job["platform"] in VIDEO_PLATFORMS:
        result = run_video(folder, expected_digest=job.get("video_sha256"),
                           episode_once=job.get("program") == "video", **args)
        if result.get("status") == "preflight_wait":
            return "preflight_wait", result
        if result.get("status") == "processing" and result.get("remote_id"):
            return "processing", result
        confirmed = result.get("published") is True and result.get("remote_id")
    else:
        result = run(folder, expected_draft_id=job.get("source_draft_id"), **args)
        receipts = result.get("results") or []
        if result.get("status") == "preparation_failed":
            return "preparation_failed", result
        confirmed = (len(receipts) == 1 and receipts[0].get("remote_id")
                     and (receipts[0].get("status") == "published" or
                          (receipts[0].get("status") == "already_attempted"
                           and receipts[0].get("previous_status") == "published")))
    return ("published" if confirmed else "needs_reconciliation"), result


def _deliver_due(outdir, schedule_path, db, now):
    results = []
    with _lock(schedule_path, "delivery") as acquired:
        if not acquired:
            return results
        # Older releases recorded explicitly rejected OAuth exchanges as uncertain uploads.
        with db:
            for key, raw in db.execute("SELECT job_id, detail FROM jobs WHERE status='needs_reconciliation' "
                                       "AND instr(detail,?)>0", (YOUTUBE_INVALID_GRANT,)).fetchall():
                try:
                    receipt = json.loads(raw)
                except (ValueError, TypeError):
                    continue
                if (isinstance(receipt, dict) and receipt.get("platform") in YOUTUBE_PLATFORMS
                        and receipt.get("error") == YOUTUBE_INVALID_GRANT
                        and receipt.get("published") is False and receipt.get("remote_id") is None):
                    db.execute("UPDATE jobs SET status='preflight_wait' WHERE job_id=?", (key,))
        previous = {r[0]: r[1:] for r in db.execute("SELECT job_id,status,updated_at FROM jobs")}
        jobs = _jobs(schedule_path)
        local = now.astimezone(IST)
        slot = local.strftime("%Y-%m-%dT%H")
        taken = {p: key for p,key in db.execute("SELECT platform,job_id FROM video_slots WHERE slot=?", (slot,))}
        sent_today, later_today = {}, {}
        for entry in jobs:
            prior = previous.get(entry["id"])
            scheduled = datetime.fromisoformat(entry["scheduled_at"]).astimezone(IST)
            if (entry.get("program") == "video" and not entry.get("held_for_series") and not prior
                    and scheduled.date() == local.date() and scheduled.hour > local.hour and scheduled.hour in VIDEO_HOURS):
                later_today.setdefault(entry["platform"], set()).add(scheduled.hour)
            if (entry.get("program") == "video" and prior and prior[0] in
                    {"published","processing","needs_reconciliation"} and
                    datetime.fromisoformat(prior[1]).astimezone(IST).date() == local.date()):
                sent_today.setdefault(entry["platform"], set()).add(entry["id"])
        predecessors = {}
        series_tail = {}
        for entry in sorted((j for j in jobs if j.get("program") == "video"),
                            key=lambda j: j["episode_number"]):
            stream = (entry["series_key"], entry["platform"])
            predecessors[entry["id"]] = series_tail.get(stream)
            series_tail[stream] = entry["id"]
        # Within a slot, obtain the long episode URL before posting its trailers.
        def delivery_order(job):
            when = (_video_due(job) if job.get("program") == "video"
                    else datetime.fromisoformat(job["scheduled_at"]))
            current_episode = (job.get("program") == "video" and when.astimezone(IST).strftime("%Y-%m-%dT%H") == slot)
            return not current_episode, when, job["platform"] in {"instagram_reel", "facebook_reel", "youtube_short"}

        for job in sorted(jobs, key=delivery_order):
            ordered_video = job.get("program") == "video"
            due = _video_due(job) if ordered_video else datetime.fromisoformat(job["scheduled_at"])
            row = previous.get(job["id"])
            if due > now or job.get("held_for_series"):
                continue
            predecessor = predecessors.get(job["id"])
            if predecessor and previous.get(predecessor, (None,))[0] != "published":
                if not row:
                    detail = {"previous_job": predecessor}
                    db.execute("INSERT INTO jobs VALUES (?,?,?,?)",
                               (job["id"], "waiting_previous_episode", now.isoformat(), json.dumps(detail)))
                    db.commit()
                    results.append({"id": job["id"], "status": "waiting_previous_episode", **detail})
                continue
            if row and row[0] not in {"waiting_previous_episode", "retry_shortened", "finish_pending"}:
                # An image may be prepared again within its own hour only if
                # no request to publish it has been sent.
                if row[0] == "preparation_failed" and now - due >= timedelta(hours=1):
                    continue
                retry_minutes = {"preflight_wait": 15, "processing": 2, "preparation_failed": 15}.get(row[0])
                if retry_minutes is None or now - datetime.fromisoformat(row[1]) < timedelta(minutes=retry_minutes):
                    continue
            if ordered_video and (not row or row[0] != "processing"):
                platform = job["platform"]
                used = sent_today.setdefault(platform, set())
                # Leave room for today's already prepared common releases when filling an old gap.
                reserve = len(later_today.get(platform, ())) if due < local.replace(minute=0,second=0,microsecond=0) else 0
                if (local.hour not in VIDEO_HOURS or taken.get(platform, job["id"]) != job["id"]
                        or (len(used) + reserve >= len(VIDEO_HOURS) and job["id"] not in used)):
                    continue
                db.execute("INSERT OR IGNORE INTO video_slots VALUES (?,?,?)", (slot,platform,job["id"]))
                db.commit()
                taken[platform] = job["id"]
            try:
                status, detail = _deliver(outdir, job)
            except VideoPreparationError as exc:
                status, detail = "preflight_wait", {"error_type": type(exc).__name__, "message": str(exc)}
            except (PermissionError, ValueError, FileNotFoundError) as exc:
                message = str(exc)
                status = "preflight_wait" if ("CT_V14_" in message or "environment variables" in message
                                              or "DRY_RUN" in message) else "blocked"
                detail = {"error_type": type(exc).__name__, "message": message}
            except Exception as exc:
                status, detail = "needs_reconciliation", {"error_type": type(exc).__name__}
            db.execute("INSERT OR REPLACE INTO jobs VALUES (?,?,?,?)",
                       (job["id"], status, now.isoformat(), json.dumps(detail, ensure_ascii=False)))
            db.commit()
            previous[job["id"]] = (status, now.isoformat())
            results.append({"id": job["id"], "platform": job["platform"], "status": status,
                            "detail": detail})
    return results


def _verify_meta_receipts(outdir, schedule, state, db, now):
    if not os.getenv("META_PAGE_ACCESS_TOKEN") or not db.execute(
            "SELECT 1 FROM jobs WHERE status='needs_reconciliation' LIMIT 1").fetchone():
        return {}
    since = (now-timedelta(minutes=15)).isoformat()
    with db:
        reserved = db.execute(
            "INSERT INTO preparation(slot,attempted_at) VALUES ('meta_receipts',?) "
            "ON CONFLICT(slot) DO UPDATE SET attempted_at=excluded.attempted_at "
            "WHERE preparation.attempted_at<=?", (now.isoformat(),since))
    if not reserved.rowcount:
        return {}
    from ct_v14_meta_reconcile import reconcile
    return reconcile(outdir, schedule, state)


def process_due(outdir: str, schedule_path: Path = SCHEDULE, state_path: Path = STATE,
                *, now=None) -> dict:
    clock = (lambda: now) if now is not None else lambda: datetime.now(timezone.utc)
    with closing(init_state(state_path)) as db:
        results = _deliver_due(outdir, schedule_path, db, clock())
        report = {"checked_at": clock().isoformat(), "results": results}
        if os.getenv("CT_V14_AUTO_SCHEDULE_QUEUE", "").lower() == "true":
            for kind in ("feed", "video"):
                report[kind] = _plan(kind, outdir, schedule_path, db, clock())
                if report[kind]["status"] == "scheduled":
                    results.extend(_deliver_due(outdir, schedule_path, db, clock()))
        else:
            report["auto_schedule"] = {"enabled": False}
        try:
            from ct_v14_operations import refresh_intelligence
            with _lock(schedule_path, "intelligence") as acquired:
                if acquired:
                    report["intelligence"] = refresh_intelligence()
        except Exception as exc:
            report["intelligence"] = {"status": "refresh_failed", "error_type": type(exc).__name__}
        from ct_v14_news_publish import deliver_news, enabled as news_enabled
        if news_enabled():
            try:
                with _lock(schedule_path, "news") as acquired:
                    if acquired:
                        report["news_deliveries"] = deliver_news(clock())
            except Exception as exc:
                report["news_deliveries"] = {"status": "worker_error", "error_type": type(exc).__name__}
        try:
            receipt_changes = _verify_meta_receipts(outdir, schedule_path, state_path, db, clock())
            if receipt_changes:
                report["account_verification"] = receipt_changes
        except (OSError, ValueError, sqlite3.Error) as exc:
            report["account_verification"] = {"error_type": type(exc).__name__}
        if os.getenv("CT_V15_VERIFIED_CLEANUP", "").lower() == "true":
            try:
                from ct_v15_maintenance import verified_cleanup_due
                report["verified_cleanup"] = verified_cleanup_due(schedule_path, state_path, outdir)
            except Exception as exc:
                report["verified_cleanup"] = {"status":"held","error_type":type(exc).__name__}
        return report


def show_status(schedule_path, state_path):
    now = datetime.now(IST)
    result = {"oracle_time_ist": now.isoformat(), "hostname": socket.gethostname(), "scheduled_jobs": len(_jobs(schedule_path)),
              "now_ist_hour": now.strftime("%H:00"), "daily_video_slots_ist": [f"{h:02}:00" for h in VIDEO_HOURS]}
    hour = now.replace(minute=0, second=0, microsecond=0)
    result["next_hourly_feed_ist"] = (hour + timedelta(hours=1)).isoformat()
    result["next_video_slot_ist"] = next(t for t in _video_times(now) if t > now).isoformat()
    if state_path.is_file():
        with closing(sqlite3.connect(state_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            result["recorded"] = dict(db.execute("SELECT status,count(*) FROM jobs GROUP BY status"))
            timed = db.execute("SELECT job_id,status,updated_at,detail FROM jobs ORDER BY updated_at DESC,job_id LIMIT 6")
            result["latest"] = [dict(id=i, status=s, updated_at=t, detail=d) for i,s,t,d in timed]
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='preparation'").fetchone():
                result["preparation"] = list(db.execute(
                    "SELECT slot,attempted_at,message FROM preparation ORDER BY attempted_at DESC LIMIT 4"))
    return result


def delivery_receipts(schedule, state, outdir="output/v14/image_posts"):
    """Read real delivery outcomes with dates and credential-free diagnostics."""
    from social.meta_common import provider_diagnostic

    now = datetime.now(IST)
    today = now.date()
    since = today - timedelta(days=1)
    by_id = {j["id"]: j for j in _jobs(schedule) if j.get("program")}
    rows, counts, issues, facebook_backlog = {}, {}, {}, {}
    video_deliveries = []
    preparation = []
    slots = {f"{hour:02}:00": [] for hour in VIDEO_HOURS}
    if state.is_file():
        with closing(sqlite3.connect(state.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='preparation'").fetchone():
                for slot, stamp, message in db.execute(
                        "SELECT slot,attempted_at,message FROM preparation WHERE slot LIKE 'batches/video/%' "
                        "ORDER BY attempted_at DESC LIMIT 3"):
                    known = ("No ongoing series", "No space left", "not enough free disk", "No episode artwork",
                             "audio", "narration", "FFmpeg", "timed out", "Missing unique verified asset")
                    cause = next((term for term in known if term.lower() in str(message or "").lower()), None)
                    preparation.append({"slot": slot, "at": stamp, "error": cause or ("other" if message else None)})
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='video_slots'").fetchone():
                for slot, platform, key in db.execute(
                        "SELECT slot,platform,job_id FROM video_slots WHERE slot LIKE ? ORDER BY slot,platform",
                        (today.isoformat()+"T%",)):
                    hour = slot[-2:]+":00"
                    if hour in slots:
                        state_row = db.execute("SELECT status FROM jobs WHERE job_id=?", (key,)).fetchone()
                        slots[hour].append({"platform": platform, "status": state_row[0] if state_row else "reserved"})
            for job_id, status, stamp, raw in db.execute(
                    "SELECT job_id,status,updated_at,detail FROM jobs ORDER BY updated_at"):
                job = by_id.get(job_id)
                day = datetime.fromisoformat(stamp).astimezone(IST).date()
                if (job and job["platform"] == "facebook_reel" and status in
                        {"retry_shortened", "finish_pending", "waiting_previous_episode", "needs_reconciliation", "blocked"}):
                    pending = facebook_backlog.setdefault(status, [])
                    record = {"episode": job.get("episode_number"), "series": job.get("series_title")}
                    if status == "retry_shortened":
                        folder = (Path(outdir)/job["bundle"]/"corrected_facebook"/job["video_sha256"]).resolve()
                        if folder.is_relative_to(Path(outdir,"batches").resolve()) and (folder/"reel.mp4").is_file():
                            from ct_v14_video_publish import _duration
                            record["corrected_seconds"] = round(_duration(folder/"reel.mp4"),2)
                    pending.append(record)
                if job is None or day < since:
                    continue
                date = day.isoformat()
                platform = job["platform"]
                platform_counts = counts.setdefault(date, {}).setdefault(platform, {})
                platform_counts[status] = platform_counts.get(status, 0) + 1
                detail = json.loads(raw)
                receipt = (detail.get("results") or [detail])[0]
                if status in {"needs_reconciliation", "blocked", "preflight_wait", "processing", "preparation_failed"}:
                    issues[platform] = {
                        "at": stamp, "status": status,
                        "error_type": receipt.get("error_type"),
                        "diagnostic": receipt.get("diagnostic") or provider_diagnostic(
                            receipt.get("error") or receipt.get("message") or "")}
                if day == today and job["program"] == "video" and status == "published" and receipt.get("remote_id"):
                    video_deliveries.append({"confirmed_ist": datetime.fromisoformat(stamp).astimezone(IST).isoformat(),
                                             "platform": platform, "series": job.get("series_title"),
                                             "episode": job.get("episode_number"), "remote_id": receipt["remote_id"]})
                if day == today:
                    rows[platform] = {"status": status, "remote_id": receipt.get("remote_id"),
                                      "at": stamp, "episode": job.get("episode_number")}
    upcoming = next(when for when in _video_times(now) if when > now)
    future = sorted((j for j in by_id.values() if j["program"] == "video" and not j.get("held_for_series")
                     and datetime.fromisoformat(j["scheduled_at"]) > now),
                    key=lambda j: _video_due(j))
    prepared = None
    if future:
        when = _video_due(future[0])
        first_slot = [j for j in future if _video_due(j) == when]
        first = first_slot[0]
        prepared = {"scheduled_at": when.isoformat(), "series": first.get("series_title"),
                    "episode": first.get("episode_number"), "platforms": sorted(j["platform"] for j in first_slot)}
        short = next((j for j in first_slot if j["platform"] == "youtube_short"),None)
        if short:
            from ct_v14_episode_cards import REEL_OUTRO
            from ct_v14_video_publish import _duration, _load_video, _require_audio
            try:
                root = Path(outdir).resolve()
                folder = (root/short["bundle"]).resolve()
                if not folder.is_relative_to(root/"batches"):
                    raise ValueError("Invalid batch path")
                item = _load_video(folder, short["platform"], short["story_url"])
                if item["video_sha256"] != short["video_sha256"]:
                    raise ValueError("Draft digest differs")
                path = Path(item["video_file"])
                _require_audio(path)
                transcript = path.with_name("subtitles.srt").read_text(encoding="utf-8")
                prepared.update(seconds=round(_duration(path),2), audio="AAC",
                                both_destinations_in_outro=transcript.rstrip().endswith(REEL_OUTRO))
            except (OSError, ValueError, PermissionError) as exc:
                prepared["asset_check_error"] = type(exc).__name__
    return {"date_ist": today.isoformat(), "daily_video_slots_ist": [f"{h:02}:00" for h in VIDEO_HOURS],
            "next_video_slot_ist": upcoming.isoformat(), "prepared_episode": prepared, "latest_by_platform": rows,
            "daily_counts": counts, "recent_issues": issues, "facebook_reel_backlog": facebook_backlog,
            "video_preparation": preparation, "today_video_slots_ist": slots, "today_confirmed_videos": video_deliveries}


def main() -> int:
    parser = argparse.ArgumentParser(description="Process automatically scheduled V14 social image and video jobs")
    parser.add_argument("--outdir", default="output/v14/image_posts")
    parser.add_argument("--schedule", type=Path, default=SCHEDULE)
    parser.add_argument("--state", type=Path, default=STATE)
    parser.add_argument("--poll-seconds", type=int, default=60,
                        help="Use 0 for a single check; otherwise keep polling")
    parser.add_argument("--status", action="store_true", help="Read recent results without sending posts")
    parser.add_argument("--receipts", action="store_true", help="Print today's latest per-platform receipt")
    args = parser.parse_args()
    if args.receipts:
        from ct_v14_operations import channel_report
        result = delivery_receipts(args.schedule, args.state, args.outdir)
        result["channels"] = channel_report()
        print(json.dumps(result))
        return 0
    if args.status:
        print(json.dumps(show_status(args.schedule, args.state), ensure_ascii=False, indent=2))
        return 0
    if args.poll_seconds < 0:
        parser.error("--poll-seconds must be >= 0")
    while True:
        result = process_due(args.outdir, args.schedule, args.state)
        print(json.dumps(result, ensure_ascii=False), flush=True)
        if args.poll_seconds == 0:
            return 0
        time.sleep(args.poll_seconds)


if __name__ == "__main__":
    raise SystemExit(main())
