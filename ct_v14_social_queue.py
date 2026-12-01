#!/usr/bin/env python3
"""V14 multi-platform image inventory + review-only posting queue.

A planned time is NOT publication authorization. The prepare command is local-only;
create-and-prepare may generate remote media only behind explicit environment gates.
This module never publishes or uploads content.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from PIL import Image

from ctos.creative import SIZES
from ctos.platforms import PLATFORM_IMAGE
from v12_story_reader import owned_story_url

IMAGE_POST_PLATFORMS = ("instagram", "facebook", "pinterest", "threads", "x",
                        "linkedin", "telegram")
VIDEO_PLATFORMS = (
    ("instagram_reels", "instagram_story", "video_file", "reel_caption"),
    ("instagram_stories", "instagram_story", "video_file", "reel_caption"),
    ("facebook_reels", "instagram_story", "video_file", "reel_caption"),
    ("youtube_shorts", "youtube_short", "video_file", "reel_caption"),
    ("youtube_full_episode", "youtube_full_episode", "youtube_full_episode_file",
     "youtube_full_episode_caption"),
)
EXISTING_REVIEW_GATED_ADAPTERS = ("instagram", "facebook", "telegram")


def _read_json(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object: " + str(path))
    return data


def _safe_file(root: Path, relative: str) -> Path:
    if not isinstance(relative, str) or not relative:
        raise ValueError("Missing relative media path")
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError("Unsafe file path outside preview folder")
    if not path.is_file():
        raise FileNotFoundError(str(path))
    return path


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _verify_image(root: Path, relative: str, variant: str, expected_hash=None) -> dict:
    if variant not in SIZES:
        raise ValueError("Unsupported image variant: " + variant)
    file = _safe_file(root, relative)
    with Image.open(file) as opened:
        if opened.format != "JPEG" or opened.size != SIZES[variant]:
            raise ValueError("Wrong image format/dimensions: " + relative)
        opened.verify()
    digest = _sha256(file)
    if expected_hash is not None and expected_hash != digest:
        raise ValueError("Image changed since preview was created: " + relative)
    return {"file": relative, "variant": variant,
            "dimensions": list(SIZES[variant]), "sha256": digest}


def _planned_time(start_at: str | None) -> datetime | None:
    if not start_at:
        return None
    try:
        when = datetime.fromisoformat(start_at)
    except ValueError as exc:
        raise ValueError("Use an ISO timestamp such as 2026-11-15T09:00:00+05:30") from exc
    if when.tzinfo is None or when.utcoffset() is None:
        raise ValueError("Planned time must include a timezone offset")
    return when


def prepare_social_queue(outdir: str | Path = "output/v14/image_posts",
                         *, start_at: str | None = None,
                         interval_minutes: int = 30,
                         repost_round: int = 0) -> dict:
    """Check all image formats and save an idempotent, review-only post queue."""
    if not 1 <= interval_minutes <= 1440:
        raise ValueError("Interval must be 1 to 1440 minutes")
    root = Path(outdir).resolve()
    source = _read_json(root / "image_post_preview.json")
    if source.get("published") is not False or source.get("live_publishing") is not False:
        raise PermissionError("Only unpublished V14 preview indexes are accepted")
    if source.get("requires_human_review") is not True:
        raise PermissionError("Source preview must require human review")
    start = _planned_time(start_at)

    images = []
    inventory = {}
    for relative_manifest in source.get("story_manifests", []):
        manifest = _safe_file(root, relative_manifest)
        record = _read_json(manifest)
        story = record.get("story", {})
        url = story.get("link", "")
        if not owned_story_url(url) or record.get("published") is not False:
            raise PermissionError("Invalid/unreviewed owned-story preview manifest")
        by_variant = {}
        for variant, rel in record.get("assets", {}).items():
            file = (manifest.parent / rel).resolve()
            if not file.is_relative_to(root):
                raise ValueError("Unsafe manifest image path")
            item = _verify_image(root, str(file.relative_to(root)), variant)
            images.append({"story_url": url, **item})
            by_variant[variant] = item
        inventory[url] = by_variant

    queue = []
    exports = []
    seen_platform_stories = {}
    for post in source.get("posts", []):
        platform = post.get("platform")
        if platform not in PLATFORM_IMAGE:
            raise ValueError("Unknown platform: " + str(platform))
        url = post.get("story_url", "")
        if not owned_story_url(url) or url not in inventory:
            raise ValueError("Post has no verified owned story manifest")
        variant = PLATFORM_IMAGE[platform]
        verified = _verify_image(root, post.get("image_file", ""), variant,
                                 expected_hash=post.get("image_sha256"))
        if verified["sha256"] != inventory[url][variant]["sha256"]:
            raise ValueError("Post image and story manifest differ")
        caption = post.get("caption")
        if not isinstance(caption, str) or not caption.strip():
            raise ValueError("Missing platform caption")
        if post.get("published") is not False or post.get("status") != "draft_review_required":
            raise PermissionError("Cannot queue a non-draft or published post")
        identity = hashlib.sha256(
            (platform + "\n" + url + "\n" + verified["sha256"] +
             "\n" + caption).encode("utf-8")).hexdigest()[:24]
        key = (platform, url)
        if key in seen_platform_stories:
            if seen_platform_stories[key] != identity:
                raise ValueError("Conflicting drafts for the same story and platform")
            continue  # Idempotent duplicate discovery must not enqueue twice.
        seen_platform_stories[key] = identity
        item = {
            "id": identity,
            "platform": platform,
            "story_url": url,
            "story_title": post.get("story_title", ""),
            "image_file": verified["file"],
            "image_sha256": verified["sha256"],
            "caption": caption,
            "status": "pending_human_review",
            "requires_account_authorization": True,
            "published": False,
            "publisher": ("v14_opt_in_review_gated_adapter" if platform == "x" else
                          "existing_review_gated_adapter" if platform in
                          EXISTING_REVIEW_GATED_ADAPTERS else
                          "not_integrated_export_only"),
            "planned_time_for_review": None,
        }
        if platform == "youtube":
            item["status"] = "thumbnail_only_video_upload_required"
            exports.append(item)
        elif platform in IMAGE_POST_PLATFORMS:
            queue.append(item)
        else:
            raise ValueError("Unexpected platform mapping")

    # Never treat a planned time as a real scheduled publication.
    for number, item in enumerate(queue):
        if start is not None:
            item["planned_time_for_review"] = (
                start + timedelta(minutes=interval_minutes * number)).isoformat()

    videos = []
    generated_by_story = {
        item.get("story_url"): item for item in source.get("generated_media", [])
        if isinstance(item, dict) and item.get("story_url")
    }
    for url, variants in inventory.items():
        media = generated_by_story.get(url, {})
        for platform, cover_variant, file_key, caption_key in VIDEO_PLATFORMS:
            cover = variants.get(cover_variant)
            video_file = media.get(file_key)
            digest_key = ("youtube_full_episode_sha256" if file_key ==
                          "youtube_full_episode_file" else
                          "video_with_voice_sha256" if media.get("video_with_voice_file")
                          else "video_sha256")
            video_status = "mp4_video_required"
            video_validation_error = None
            if video_file:
                try:
                    candidate = _safe_file(root, video_file)
                    if candidate.suffix.lower() != ".mp4" or candidate.stat().st_size < 1024:
                        raise ValueError("Video is not a non-empty MP4")
                    with candidate.open("rb") as stream:
                        header = stream.read(12)
                    if len(header) < 12 or header[4:8] != b"ftyp":
                        raise ValueError("Invalid MP4 container header")
                    expected_hash = media.get(digest_key)
                    if expected_hash and _sha256(candidate) != expected_hash:
                        raise ValueError("Video hash changed after media generation")
                    video_status = "draft_video_ready_review"
                except (OSError, ValueError) as exc:
                    video_validation_error = str(exc)[:240]
            videos.append({
                "platform": platform, "story_url": url,
                "story_title": media.get("story_title") or variants.get("title") or "",
                "series_title": media.get("series_title") or media.get("story_title") or "",
                "episode_number": media.get("episode_number"),
                "youtube_title": (
                    f"{media.get('series_title') or media.get('story_title') or 'CartoonTamilan'}"
                    + (f" Episode {media.get('episode_number')}" if media.get("episode_number") else "")
                    + (": " + str(media.get("story_title")) if media.get("story_title") else "")
                    + (" | Full Tamil Episode" if platform == "youtube_full_episode" else " #Shorts")
                )[:100],
                "cover_image_file": cover["file"] if cover else None,
                "video_file": video_file,
                "voice_file": (media.get("youtube_full_episode_voice_file")
                               if file_key == "youtube_full_episode_file"
                               else media.get("voice_file")),
                "caption": media.get(caption_key),
                "video_sha256": media.get(digest_key),
                "status": video_status,
                "video_validation_error": video_validation_error,
                "published": False,
                "requires_human_review": True,
            })

    result = {
        "version": 14,
        "repost_round": int(repost_round),
        "workflow": "review_only_multi_platform_image_queue",
        "art_mode": source.get("art_mode", "cover"),
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "generated_image_formats": len(images),
        "image_post_queue_count": len(queue),
        "thumbnail_only_count": len(exports),
        "video_workflows_waiting_for_mp4": sum(item["status"] == "mp4_video_required" for item in videos),
        "image_inventory": images,
        "image_post_queue": queue,
        "thumbnail_exports": exports,
        "reel_short_requirements": videos,
        "generated_media": source.get("generated_media", []),
        "multimedia_generation": source.get("multimedia_generation",
                                            {"status": "not_requested", "generated": []}),
        "published": False,
        "live_publishing": False,
        "background_scheduler_running": False,
        "requires_human_review": True,
        "notes": [
            ("Generated with configured ComfyUI; inspect and review the artwork."
             if source.get("art_mode") == "comfyui" else
             "Generated with an opted-in AI image provider; inspect and review the artwork."
             if source.get("art_mode") == "ai_provider" else
             "Using existing website-cover designs as fallback artwork."),
            "planned_time_for_review is only a suggested review slot, not an auto-post.",
            "Reels and Shorts require an MP4; a JPEG cover is not a publishable video.",
            "YouTube thumbnails require a real video upload, account authorization and review.",
            "Official API credentials, permissions, rate limits and rights approval are required before live posting.",
        ],
    }
    destination = root / "social_queue.json"
    temp = root / ".social_queue.json.tmp"
    temp.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
    temp.replace(destination)
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Prepare 7-platform image queue, YouTube thumbnail and Reel/Short cover inventory")
    parser.add_argument("command", choices=("prepare", "create-and-prepare", "status"))
    parser.add_argument("--limit", type=int, default=3,
                        help="Used only by create-and-prepare")
    parser.add_argument("--outdir", default="output/v14/image_posts")
    parser.add_argument("--exclude-scheduled-from", default="data/v14_scheduled_posts.json",
                        help="Schedule file whose story URLs must not be prepared again")
    parser.add_argument("--start-at", default=None,
                        help="Optional timezone-aware review plan; NOT live scheduling")
    parser.add_argument("--interval-minutes", type=int, default=30)
    parser.add_argument("--recycle-scheduled", action="store_true",
                        help="After all discovered stories were scheduled, rotate old stories as a new campaign cycle")
    args = parser.parse_args(argv)
    repost_round = 0
    if args.command == "create-and-prepare":
        from ct_v14_image_post import prepare_image_posts
        schedule_file = Path(args.exclude_scheduled_from)
        excluded_urls = set()
        if schedule_file.is_file():
            schedule_data = _read_json(schedule_file)
            scheduled_jobs = schedule_data.get("jobs")
            if (schedule_data.get("published") is not False
                    or not isinstance(scheduled_jobs, list)):
                raise ValueError("Existing schedule is invalid; refusing to repeat old posts")
            repost_round = max(
                (int(job.get("repost_round", 0)) for job in scheduled_jobs
                 if isinstance(job, dict)), default=0)
            excluded_urls = {
                str(job["story_url"]).rstrip("/")
                for job in scheduled_jobs
                if isinstance(job, dict) and isinstance(job.get("story_url"), str)
            }
        first = prepare_image_posts(args.limit, args.outdir,
                                    exclude_story_urls=excluded_urls,
                                    repost_round=repost_round)
        if not first["posts"]:
            if first.get("status") == "no_unposted_stories" and args.recycle_scheduled:
                repost_round += 1
                first = prepare_image_posts(args.limit, args.outdir,
                                            exclude_story_urls=set(),
                                            repost_round=repost_round)
            if not first["posts"] and first.get("status") == "no_unposted_stories":
                print(json.dumps({
                    "status": "no_unposted_stories",
                    "skipped_already_scheduled": first.get("skipped_already_scheduled", 0),
                    "repost_round": repost_round,
                    "generated_image_formats": 0,
                    "image_post_queue_count": 0,
                    "published": False,
                }))
                return 0
            if not first["posts"]:
                print(json.dumps({
                    "status": "no_images_created",
                    "failures": first.get("failures", []),
                    "preview_file": str(Path(args.outdir) / "image_post_preview.json"),
                    "published": False,
                }, ensure_ascii=False))
                return 1
        if os.getenv("CT_V14_HOURLY_MEDIA_ENABLED", "").lower() == "true":
            from ct_v14_hourly_media import prepare_hourly_media
            prepare_hourly_media(args.outdir)
    if args.command == "status":
        path = Path(args.outdir) / "social_queue.json"
        if not path.is_file():
            print(json.dumps({"status": "not_prepared", "published": False}))
            return 1
        result = _read_json(path)
    else:
        result = prepare_social_queue(args.outdir, start_at=args.start_at,
                                      interval_minutes=args.interval_minutes,
                                      repost_round=repost_round)
    print(json.dumps({
        "generated_image_formats": result["generated_image_formats"],
        "image_post_queue_count": result["image_post_queue_count"],
        "repost_round": result.get("repost_round", 0),
        "thumbnail_only_count": result["thumbnail_only_count"],
        "video_workflows_waiting_for_mp4": result["video_workflows_waiting_for_mp4"],
        "multimedia_generation": result.get("multimedia_generation"),
        "generated_media_count": len(result.get("generated_media", [])),
        "queue_file": str(Path(args.outdir) / "social_queue.json"),
        "published": False, "background_scheduler_running": False,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
