"""Match uncertain V14 deliveries against published media on the configured Meta accounts."""
import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3

from ct_v14_scheduler import SCHEDULE, STATE, _jobs, _lock
import ct_v14_social_publish as image
import ct_v14_video_publish as video
from social.meta_common import graph_get, provider_diagnostic


def _published_media(platform, since):
    if platform == "instagram":
        edge = os.environ["INSTAGRAM_USER_ID"] + "/media"
        fields = "id,caption,timestamp,media_type"
    else:
        edge = os.environ["META_PAGE_ID"] + "/video_reels"
        fields = "id,description,created_time"
    params = {"fields": fields, "since": int(since.timestamp()), "limit": 100}
    rows = {}
    for _ in range(10):
        page = graph_get(edge, os.environ["META_PAGE_ACCESS_TOKEN"], params)
        for entry in page["data"]:
            if platform == "instagram" and entry.get("media_type") != "IMAGE":
                continue
            if platform == "facebook_reel" and not str(entry.get("id", "")).isdigit():
                raise ValueError("Incomplete Facebook Reel identity")
            if str(entry.get("id", "")).isdigit():
                rows[str(entry["id"])] = entry
        paging = page.get("paging") or {}
        after = (paging.get("cursors") or {}).get("after")
        if not paging.get("next"):
            return rows
        if not after or after == params.get("after"):
            break
        params["after"] = after
    raise RuntimeError("Incomplete Meta media listing")


def _matches(media, captions, when):
    ids = []
    for media_id, row in media.items():
        if (row.get("caption") or row.get("description")) not in captions:
            continue
        stamp = row.get("timestamp") or row.get("created_time")
        if not stamp:
            continue
        stamp = datetime.fromisoformat(stamp)
        if when - timedelta(minutes=2) <= stamp <= when + timedelta(hours=2):
            ids.append(media_id)
    return ids


def _facebook_attempt_report(row):
    """Inspect the existing upload without creating a container or submitting a Reel."""
    error = (row['error'] if 'error' in row.keys() else '') or ''
    remote_id = str(row['remote_id'] or '')
    if not remote_id.isdigit():
        stage = 'binary_upload' if 'Facebook Reel video upload failed' in error else 'no_saved_video_id'
        return {'stage': stage, **provider_diagnostic(error)}
    report = {'stage': 'video_id_saved_before_finish', **provider_diagnostic(error)}
    try:
        data = graph_get(remote_id, os.environ['META_PAGE_ACCESS_TOKEN'], {'fields': 'status'})
    except Exception as exc:
        report['status_lookup_error'] = provider_diagnostic(exc)
        return report
    state = data.get('status') or {}
    known = {'complete', 'completed', 'ready', 'published', 'error', 'failed', 'pending',
             'not_started', 'in_progress', 'processing', 'started', 'uploading', 'expired'}
    for key in ('uploading_phase', 'processing_phase', 'publishing_phase'):
        phase = state.get(key) or {}
        if phase.get('status') in known:
            report[key] = phase['status']
        if phase.get('publish_status') in known:
            report['publish_status'] = phase['publish_status']
        if phase.get('errors'):
            report[key + '_errors'] = provider_diagnostic(phase['errors'])
    if state.get('video_status') in known:
        report['video_status'] = state['video_status']
    return report


def _verified_delivery(job, root):
    folder = (root / job["bundle"]).resolve()
    if not folder.is_relative_to((root / "batches").resolve()):
        raise ValueError("Invalid media batch")
    platform, story = job["platform"], job["story_url"]
    if platform == "facebook_reel":
        item = video._load_video(folder, platform, story)
        if item["video_sha256"] != job["video_sha256"]:
            raise ValueError("Scheduled Reel changed")
        from ct_v14_episode_cards import REEL_DESCRIPTION
        captions = {item["caption"], item["caption"]+"\n\n"+REEL_DESCRIPTION}
        with closing(sqlite3.connect(video.JOURNAL.resolve().as_uri()+"?mode=ro", uri=True)) as journal:
            captions |= {video._episode_caption(dict(item, caption=text), journal) for text in captions}
            captions.add(video.facebook_resume_caption(item, journal))
        return item, captions, video.JOURNAL
    item, = image.load_drafts(folder, platform, story)
    if item["id"] != job["source_draft_id"]:
        raise ValueError("Scheduled photo changed")
    image._apply_cycle(item, int(job.get("repost_round", 0)))
    # Before the five-tag change, every image received the same extra brand tags.
    old = dict(item, platform="facebook")
    image._automated_content_check(old)
    image._automated_content_check(item)
    return item, {item["caption"], old["caption"]}, image.JOURNAL


def _record(state, job, item, ledger, remote_id):
    # One local transaction repairs both journals, without opening another send.
    state.execute("ATTACH DATABASE ? AS ledger", (str(ledger),))
    try:
        with state:
            state.execute("BEGIN IMMEDIATE")
            job_id, platform = job["id"], job["platform"]
            prior = state.execute("SELECT status FROM jobs WHERE job_id=?", (job_id,)).fetchone()
            if prior != ("needs_reconciliation",):
                return False
            row = state.execute(
                "UPDATE ledger.deliveries SET status='published', remote_id=? "
                "WHERE platform=? AND draft_id=? AND story_url=? AND status IN ('uncertain','inflight','published') "
                "AND (remote_id IS NULL OR remote_id=?) AND NOT EXISTS "
                "(SELECT 1 FROM ledger.deliveries WHERE platform=? AND remote_id=? AND draft_id<>?)",
                (remote_id, platform, item["id"], job["story_url"], remote_id, platform, remote_id, item["id"]))
            if row.rowcount != 1:
                return False
            detail = {"platform": platform, "status": "published", "published": True,
                      "remote_id": remote_id, "confirmed_by": "account_media"}
            state.execute("UPDATE jobs SET status='published', detail=? WHERE job_id=?",
                          (json.dumps(detail), job_id))
            return True
    finally:
        state.execute("DETACH DATABASE ledger")


def _duration_retry(db, job, item, ledger, media, since):
    """Release only one corrected cut after a confirmed rejection and a complete Page lookup."""
    from ct_episode_discovery import canonical_story
    from ct_v14_episode_cards import readable

    with closing(video._connect(ledger)):
        pass  # Apply journal migrations before attaching it for the shared transaction.
    db.execute("ATTACH DATABASE ? AS ledger", (str(ledger),))
    try:
        with db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute("SELECT status FROM jobs WHERE job_id=?", (job["id"],)).fetchone()
            if prior != ("needs_reconciliation",):
                return False
            attempts = [r for r in db.execute(
                "SELECT draft_id,status,remote_id,attempted_at,error,duration_retry,story_url "
                "FROM ledger.deliveries WHERE platform='facebook_reel'")
                if canonical_story(r[6]) == canonical_story(job["story_url"])]
            if len(attempts) != 1:
                return False
            draft_id, status, remote_id, timestamp, error, retried, _ = attempts[0]
            when = datetime.fromisoformat(timestamp)
            code = provider_diagnostic(error)
            if (draft_id != item["id"] or status != "uncertain" or remote_id or retried
                    or (code.get("http"),code.get("code"),code.get("subcode")) != (400,100,1363143)
                    or not since <= when <= datetime.now(timezone.utc)-timedelta(minutes=15)
                    or not 90 < video._duration(item["video_file"]) <= 181):
                return False
            title = readable(item["story_title"]).casefold()
            if not title:
                return False
            from urllib.parse import unquote
            story = unquote(job["story_url"]).rstrip("/").casefold()
            for row in media.values():
                stamp = datetime.fromisoformat(row["created_time"])
                description = unquote(row.get("description") or "").casefold()
                if (title in description or story in description or
                        (not description and when-timedelta(minutes=2) <= stamp <= when+timedelta(hours=2))):
                    return False
            db.execute("UPDATE ledger.deliveries SET status='retry_shortened', duration_retry=1 "
                       "WHERE platform='facebook_reel' AND draft_id=?", (draft_id,))
            detail = {"status": "retry_shortened", "published": False,
                      "reason": "Facebook rejected the original cut; verified no published Page Reel"}
            db.execute("UPDATE jobs SET status='retry_shortened', detail=? WHERE job_id=?",
                       (json.dumps(detail),job["id"]))
            return True
    finally:
        db.execute("DETACH DATABASE ledger")


def _queue_saved_finish(db, job, item, ledger, row, media, phases):
    """Reopen only the finish step of this Page's already uploaded, unpublished Reel."""
    rid = str(row["remote_id"] or "")
    if (not rid.isdigit() or rid in media or row["status"] != "uncertain"
            or (phases.get("http"), phases.get("code"), phases.get("subcode")) != (400, 100, 1363143)
            or phases.get("uploading_phase") not in {"complete", "completed"}
            or phases.get("processing_phase") != "not_started" or phases.get("publishing_phase") != "not_started"):
        return False
    with closing(video._connect(ledger)):
        pass
    db.execute("ATTACH DATABASE ? AS ledger", (str(ledger),))
    try:
        with db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT status FROM jobs WHERE job_id=?", (job["id"],)).fetchone() != ("needs_reconciliation",):
                return False
            updated = db.execute(
                "UPDATE ledger.deliveries SET status='finish_pending' WHERE platform='facebook_reel' "
                "AND draft_id=? AND story_url=? AND remote_id=? AND status='uncertain' AND finish_retried=0",
                (item["id"], job["story_url"], rid))
            if not updated.rowcount:
                return False
            db.execute("UPDATE jobs SET status='finish_pending',detail=? WHERE job_id=?",
                       (json.dumps({"remote_id": rid, "published": False}), job["id"]))
            return True
    finally:
        db.execute("DETACH DATABASE ledger")


def reconcile(root, schedule=SCHEDULE, state=STATE, *, probe_image=False):
    now = datetime.now(timezone.utc)
    earliest = {"instagram": now-timedelta(days=2), "facebook_reel": now-timedelta(days=7)}
    jobs = {j["id"]: j for j in _jobs(schedule) if j.get("bundle")
            and j["platform"] in {"instagram", "facebook_reel"}}
    summary, corrections = {}, []
    if not state.is_file():
        return summary
    with _lock(schedule, "delivery", wait=True), closing(sqlite3.connect(state, timeout=30)) as db:
        pending = [jobs[key] for key, stamp in db.execute(
            "SELECT job_id,updated_at FROM jobs WHERE status='needs_reconciliation' ORDER BY updated_at DESC")
            if key in jobs and datetime.fromisoformat(stamp) >= earliest[jobs[key]["platform"]]]
        for platform, since in earliest.items():
            selected = [j for j in pending if j["platform"] == platform]
            if not selected:
                continue
            counts = Counter()
            report = summary[platform] = {"outcomes": counts}
            try:
                media = _published_media(platform, since - timedelta(hours=2))
            except Exception as exc:
                report["account_lookup_error"] = provider_diagnostic(exc)
                continue
            for job in selected:
                try:
                    item, captions, ledger = _verified_delivery(job, Path(root))
                    with closing(sqlite3.connect(ledger.resolve().as_uri() + "?mode=ro", uri=True)) as journal:
                        journal.row_factory = sqlite3.Row
                        row = journal.execute("SELECT * FROM deliveries WHERE platform=? AND draft_id=?",
                                              (platform, item["id"])).fetchone()
                    if not row:
                        counts["journal_entry_missing"] += 1
                        continue
                    attempted = datetime.fromisoformat(row["attempted_at"])
                    matches = _matches(media, captions, attempted)
                    if len(matches) == 1 and _record(db, job, item, ledger, matches[0]):
                        counts["confirmed"] += 1
                    elif matches:
                        counts["ambiguous"] += 1
                    elif platform == "facebook_reel" and _duration_retry(db, job, item, ledger, media, since):
                        counts["corrected_cut_queued"] += 1
                        corrections.append((Path(root) / job["bundle"], item))
                    else:
                        if platform == "facebook_reel":
                            report.setdefault("master_seconds", round(video._duration(item["video_file"]), 2))
                            phases = _facebook_attempt_report(row)
                            report.setdefault("latest_unconfirmed", phases)
                            if _queue_saved_finish(db, job, item, ledger, row, media, phases):
                                counts["saved_finish_queued"] += 1
                                continue
                        counts["no_published_match"] += 1
                        if (platform == "instagram" and probe_image and "container_check" not in report
                                and attempted >= datetime.now(timezone.utc)-timedelta(hours=1)):
                            report["container_check"] = _probe(item)
                except Exception as exc:
                    counts["inspection_error"] += 1
                    report["inspection_error"] = {"type": type(exc).__name__, **provider_diagnostic(exc)}
    for folder, item in corrections:
        try:
            master = video._corrected_facebook_master(folder, item)
            with video._facebook_reel_file(master) as cut:
                summary["facebook_reel"]["corrected_seconds"] = round(video._duration(cut), 2)
        except Exception as exc:
            summary["facebook_reel"]["render_error_type"] = type(exc).__name__
    return summary


def _probe(item):
    """Ask Instagram to fetch one verified photo into an unpublished container."""
    from campaign_v9 import publish_media_url
    from social.instagram import create_image_container, wait_until_container_ready
    stage = "hosting"
    try:
        url = publish_media_url(item["local_image"])
        stage = "create_container"
        container = create_image_container(url, item["caption"])
        stage = "process_container"
        wait_until_container_ready(container["id"], timeout_seconds=60, poll_seconds=5)
        return {"stage": "ready"}
    except Exception as exc:
        return {"stage": stage, "type": type(exc).__name__, **provider_diagnostic(exc)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--probe-image", action="store_true",
                        help="Also check one unpublished Instagram image container")
    parser.add_argument("--outdir", type=Path, default=Path("output/v14/image_posts"))
    args = parser.parse_args()
    print(json.dumps({"account_verification": reconcile(args.outdir, probe_image=args.probe_image)}))
