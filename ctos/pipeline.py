"""CartoonTamilan Marketing OS V13: preview-first unified campaign bundles.

Actual source artwork is always a raw cover or genuinely generated AI output.
Does not retype on an existing poster. Facebook/Instagram/other publishing
is isolated in ctos.platforms and never invoked by this pipeline.
"""
from __future__ import annotations

import hashlib
import json
import shutil
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from auto_story_cover import auto_cover
from auto_story_marketing import discover, poster_headline
from campaign_v9 import load_approvals, select_stories, write_json, read_json
from ctos.artwork import get_art
from ctos.content import make_captions
from ctos.creative import render_pack
from ctos.emailer import build_email, save_draft
from ctos.platforms import export_platform_drafts
from ctos.qa import validate_assets
from ctos.video import create_short
from v12_strategy import save_calendar
from v12_insights import write_report
from v12_seo import related_link_suggestions, audit_pages
from v12_story_reader import collect_chapters, save_chapters
from story_bible_v10 import BIBLES


def _key(url):
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]


def _draft(story, folder):
    file = folder / "source_story.json"
    write_json(file, {"item": story, "status": "source_story"})
    return file


def _relative(path, folder):
    return str(Path(path).resolve().relative_to(folder.resolve()))


def build_one(story, base, approval=None, art_mode="cover", art_style="anime",
              make_video=False, voice=False, seconds=12,
              art_fetcher=None, renderer=None, video_builder=None):
    folder = Path(base) / _key(story["link"])
    folder.mkdir(parents=True, exist_ok=True)
    draft = _draft(story, folder)
    if art_mode == "cover":
        raw = (art_fetcher or auto_cover)(draft, folder / "original_cover")
        art = get_art(story["link"], raw_cover=raw, backend="cover",
                      style=art_style)
    else:
        art = get_art(story["link"], backend=art_mode, style=art_style,
                      output=folder / "ai_original_art.png")
    title = poster_headline(story["title"], limit=85)
    import os
    if renderer is None and os.getenv("CT_STORY_DESIGN_STUDIO") == "true":
        from ct_v15_visual import render_story_pack
        assets = render_story_pack(art["path"], story, folder / "media")
    else:
        assets = (renderer or render_pack)(
            art["path"], title, folder / "media", story_url=story["link"])
    relative = {kind: _relative(row["file"], folder)
                for kind, row in assets["assets"].items()}
    audit = validate_assets(folder, relative)
    if not audit["passed"]:
        raise RuntimeError("Image dimensions/format QA failed; no bundle approved")
    copy = make_captions(story, approval=approval)
    email = build_email(
        story, intro_ta=str((approval or {}).get("intro_ta", "")),
        intro_en=str((approval or {}).get("intro_en", "")))
    save_draft(email, folder / "email")
    media = {"video": None, "voiceover": None, "subtitles": None}
    errors = []
    if voice and not make_video:
        errors.append("Voice needs --video to form a complete Reel package")
    if make_video:
        script = (str((approval or {}).get("intro_ta", "")).strip()
                  if (approval or {}).get("copy_reviewed") is True
                  else "புதிய தமிழ் அசல் கதை. கார்ட்டூன் தமிழனில் படியுங்கள்.")
        try:
            media = (video_builder or create_short)(
                folder / relative["instagram_story"], folder / "video",
                script=script, language="ta", seconds=seconds,
                voice_rights=True, use_tts=voice)
        except (OSError, RuntimeError, ValueError) as error:
            # Don't misrepresent a failed optional video as successful.
            errors.append("Video/voice unavailable: " + type(error).__name__ + ": " + str(error)[:120])
    record = {
        "version": 13, "created_utc": datetime.now(timezone.utc).isoformat(),
        "story": story, "title": title,
        "source_artwork": _relative(art["path"], folder),
        "art_provenance": {k: v for k, v in art.items() if k not in ("path", "prompt")},
        "art_prompt": art.get("prompt", ""),
        "assets": relative, "creative_qa": audit,
        "copy": copy, "email_draft": "email/newsletter.html",
        "media": {k: (_relative(v, folder) if v else None)
                  for k, v in media.items() if k in ("video", "voiceover", "subtitles")},
        "rights_confirmed_in_old_approvals": bool((approval or {}).get("rights_confirmed")),
        "visual_reviewed": False,
        "status": "draft_review_required",
        "published": False, "issues": errors,
    }
    manifest = folder / "manifest.json"
    write_json(manifest, record)
    exports = export_platform_drafts(manifest)
    return {
        "story_title": title, "story_url": story["link"],
        "manifest": str(manifest), "art_source": str(art["path"]),
        "platform_count": len(exports), "images": len(relative),
        "video_generated": bool(media.get("video")),
        "voice_generated": bool(media.get("voiceover")),
        "review_required": True, "issues": errors,
    }


def run(limit=1, day=None, outdir="output/v13", art_mode="cover",
        art_style="anime", make_video=False, voice=False, seconds=12,
        discover_func=None, artwork_fetcher=None,
        renderer=None, video_builder=None, audit=False, chapters=False,
        exclude_story_urls=None, repost_round=0):
    if not 1 <= limit <= 6:
        raise ValueError("Use limit between 1 and 6")
    if art_mode not in ("cover", "comfyui"):
        raise ValueError("Supported artwork: own story cover or configured ComfyUI")
    day = day or date.today()
    discovered_source = (discover_func or discover)(limit=30)
    excluded = {str(url).rstrip("/") for url in (exclude_story_urls or set())}
    source = [item for item in discovered_source
              if str(item.get("link", "")).rstrip("/") not in excluded]
    skipped_already_scheduled = len(discovered_source) - len(source)
    if not isinstance(repost_round, int) or repost_round < 0:
        raise ValueError("repost_round must be a non-negative integer")
    selection_day = day + timedelta(days=repost_round)
    if any(item.get("content_type") == "episode" for item in source):
        def episode_order(item):
            try:
                number = int(item.get("episode_number") or 10**9)
            except (TypeError, ValueError):
                number = 0
            return (number, str(item.get("parent_title", "")).casefold(),
                    str(item.get("link", "")))
        selected = sorted(source, key=episode_order)[:limit]
    else:
        selected = select_stories(source, selection_day, limit)
    approvals = load_approvals()
    folder = Path(outdir) / day.isoformat()
    folder.mkdir(parents=True, exist_ok=True)
    report = {
        "date": day.isoformat(), "version": 13,
        "discovered": len(discovered_source),
        "skipped_already_scheduled": skipped_already_scheduled,
        "selected": len(selected),
        "prepared": [], "failed": [], "live_publishing": False,
        "review_required": True,
        "art_mode": art_mode,
        "marketing_calendar": None, "metrics_status": "no_data",
        "story_related_links": None, "seo_report": None,
        "chapter_research": [], "research_warnings": [],
        "important": "No AI artwork is generated in cover mode. All creatives require review."
    }
    for item in selected:
        try:
            result = build_one(
                item, folder, approval=approvals.get(item["link"], {}),
                art_mode=art_mode, art_style=art_style,
                make_video=make_video, voice=voice, seconds=seconds,
                art_fetcher=artwork_fetcher, renderer=renderer,
                video_builder=video_builder)
            report["prepared"].append(result)
        except Exception as error:
            report["failed"].append({
                "story_url": item.get("link", ""),
                "error_type": type(error).__name__,
                "reason": str(error)[:220],
            })
    # These require only verified source data; missing analytics is not a failure.
    try:
        report["marketing_calendar"] = str(save_calendar(
            source, approvals=approvals, bibles=read_json(BIBLES, {}),
            out=folder / "content_calendar.json", days=14, posts_per_day=2))
        metric = write_report("data/campaign_metrics_v12.csv",
                              folder / "performance.json")
        report["metrics_status"] = metric["status"]
        path = folder / "related_story_links.json"
        write_json(path, related_link_suggestions(source))
        report["story_related_links"] = str(path)
    except (OSError, ValueError) as error:
        report["research_warnings"].append("Marketing research: " + type(error).__name__)
    if audit and selected:
        try:
            seo = audit_pages([s["link"] for s in selected],
                              out=folder / "technical_seo.json", limit=limit)
            report["seo_report"] = str(folder / "technical_seo.json")
        except Exception as error:
            report["research_warnings"].append("SEO audit: " + type(error).__name__)
    if chapters and selected:
        for story in selected:
            try:
                research = collect_chapters(story["link"], max_chapters=3)
                research_path = folder / _key(story["link"]) / "chapter_excerpts.json"
                save_chapters(research, research_path)
                report["chapter_research"].append({
                    "story": story["link"], "file": str(research_path),
                    "verified": False,
                })
            except Exception as error:
                report["research_warnings"].append("Chapter extraction: " + type(error).__name__)
    report["status"] = ("draft_ready_review_required" if report["prepared"] and not report["failed"]
                        else "partial" if report["prepared"] else
                        "no_unposted_stories" if discovered_source and not source
                        else "failed")
    write_json(folder / "report.json", report)
    write_json(Path(outdir) / "latest.json",
               {"status": report["status"], "report": str(folder / "report.json"),
                "prepared": len(report["prepared"]),
                "failed": len(report["failed"]),
                "last_run_utc": datetime.now(timezone.utc).isoformat()})
    return report
