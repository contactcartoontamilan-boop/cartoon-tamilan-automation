#!/usr/bin/env python3
"""V15 read-only operations and growth planner. No network, uploads or deletion."""
import argparse
import json
import platform
import shutil
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone, timedelta
from pathlib import Path

TARGET_DAILY_PAGEVIEWS = 10000

TOOLS = [
    ("marketing playbooks", "https://github.com/coreyhaines31/marketingskills", "MIT", "evaluate and adapt playbooks"),
    ("video render", "https://github.com/FFmpeg/FFmpeg", "LGPL/GPL build dependent", "reuse existing CLI"),
    ("Python video editing", "https://github.com/Zulko/moviepy", "MIT", "optional; benchmark before adding"),
    ("subtitle and voice QA", "https://github.com/ggml-org/whisper.cpp", "MIT code", "ARM64 CPU benchmark; verify model terms"),
    ("local writing model", "https://github.com/ggml-org/llama.cpp", "MIT code", "optional quantized model; verify weights"),
    ("Tamil voice candidate", "https://github.com/AI4Bharat/Indic-TTS", "MIT code", "verify Tamil female checkpoint and ARM64 speed"),
    ("image and animation", "https://github.com/Comfy-Org/ComfyUI", "GPL-3.0", "separate optional GPU worker; verify model terms"),
    ("social publishing", "https://github.com/gitroomhq/postiz-app", "AGPL-3.0", "reference or optional service; avoid duplicate scheduler"),
    ("email marketing", "https://github.com/mautic/mautic", "verify release license", "optional separate service; opt-in contacts only"),
    ("YouTube trend signals", "https://developers.google.com/youtube/data/reference/rest/v3/videos/list", "API terms", "quota-limited metadata, not downloading videos"),
    ("Google trend signals", "https://developers.google.com/search/apis/trends", "API terms", "alpha access not assumed"),
]


def now():
    return datetime.now(timezone.utc)


def counts(path, query):
    if not path.is_file():
        return {"available": False, "rows": []}
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
            return {"available": True, "rows": [list(r) for r in db.execute(query)]}
    except sqlite3.Error as exc:
        return {"available": False, "error": type(exc).__name__, "rows": []}


def read_json(path, max_bytes=16 * 1024 * 1024):
    try:
        if path.stat().st_size > max_bytes:
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def disk_state(percent):
    if percent >= 90:
        return "critical"
    if percent >= 80:
        return "pause_new_media"
    if percent >= 70:
        return "warning"
    return "normal"


def rank_news(entries, clock):
    """Prioritize recent official-source candidates; not a popularity measurement."""
    ranked, seen = [], set()
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("news_autopublish") is not True:
            continue
        link, title = entry.get("source_link"), entry.get("headline")
        if not isinstance(link, str) or not link.startswith("https://") or not isinstance(title, str) or not title.strip() or link in seen:
            continue
        try:
            stamp = datetime.fromisoformat(entry["published_at"])
            if stamp.tzinfo is None:
                continue
            age = (clock - stamp).total_seconds() / 3600
        except (KeyError, TypeError, ValueError):
            continue
        if not 0 <= age <= 72:
            continue
        seen.add(link)
        # Freshness only; deliberately do not invent search volume or social trends.
        ranked.append({"headline": title[:220], "source": str(entry.get("source", ""))[:120],
                       "source_link": link, "age_hours": round(age, 1),
                       "freshness_score": round(100 * (1 - age / 72), 2),
                       "status": "research_candidate",
                       "rights_and_fact_check_required": True})
    return sorted(ranked, key=lambda item: (-item["freshness_score"], item["source_link"]))[:20]


def report(root):
    clock = now()
    usage = shutil.disk_usage(root)
    pct = 100 * usage.used / usage.total
    story = counts(root / "data/v14_scheduler.sqlite3",
                   "SELECT status,count(*) FROM jobs GROUP BY status ORDER BY status")
    news = counts(root / "data/v14_news.sqlite3",
                  "SELECT platform,status,count(*) FROM jobs GROUP BY platform,status ORDER BY platform,status")
    evidence = counts(root / "data/v14_cleanup_verification.sqlite3",
                      "SELECT platform,count(*) FROM verified GROUP BY platform ORDER BY platform")
    metrics = read_json(root / "output/growth_report.json")
    observed = metrics.get("latest_pageviews") if metrics.get("status") == "observed_data" else None
    if not isinstance(observed, int) or isinstance(observed, bool) or observed < 0:
        observed = None
    actions = []
    if pct >= 70:
        actions.append("Check verified cleanup and available space; never delete unresolved media.")
    if pct >= 80:
        actions.append("Pause new rendering while preserving pending uploads; resume below 70% after health check.")
    if any(s == "needs_reconciliation" and n for s, n in story["rows"]) or any(s == "needs_reconciliation" and n for _, s, n in news["rows"]):
        actions.append("Reconcile unresolved receipts with official accounts; no blind retries.")
    if observed is None:
        actions.append("Connect or export genuine website analytics; do not estimate actual traffic.")
    if not evidence["available"]:
        actions.append("Install and validate verified cleanup in preview mode before enabling deletion.")
    if not actions:
        actions.append("Review content performance and run the next controlled content experiment.")
    cooldown = root / "data/youtube_upload_cooldown.txt"
    remaining = None
    try:
        remaining = round(max(0, float(cooldown.read_text().strip()) - clock.timestamp()) / 3600, 2)
    except (OSError, ValueError, OverflowError):
        pass
    queue = read_json(root / "output/v12/news_review_queue.json")
    entries = queue.get("entries", [])
    result = {
        "mode": "read_only_advisory",
        "checked_at": clock.isoformat(),
        "server_arch": platform.machine(),
        "tools_present": {name: bool(shutil.which(name)) for name in ("ffmpeg", "ffprobe", "ollama", "whisper-cli")},
        "storage": {"used_percent": round(pct, 2), "free_GiB": round(usage.free / 1024**3, 2),
                    "state": disk_state(pct), "suggested_resume_below_percent": 70},
        "story_queue": story, "news_queue": news, "verification_receipts": evidence,
        "youtube_cooldown_remaining_hours": remaining,
        "traffic": {"target_daily_pageviews": TARGET_DAILY_PAGEVIEWS,
                    "last_observed_pageviews": observed,
                    "observed_date": metrics.get("latest_date") if observed is not None else None,
                    "remaining_to_target": max(0, TARGET_DAILY_PAGEVIEWS - observed) if observed is not None else None},
        "news_research_candidates": rank_news(entries if isinstance(entries, list) else [], clock),
        "actions": actions,
        "note": "Advisory only; no commands executed, no provider permissions checked and no files deleted.",
    }
    from ct_v20_youtube_recovery import summary
    result["youtube_news_recovery"] = summary(root)
    from ct_v20_intelligence import build
    result["intelligence"] = build(root, result, now=clock)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--tools", action="store_true", help="Show candidate tools; nothing is installed")
    args = parser.parse_args()
    data = ([dict(zip(("purpose", "source", "license_note", "integration"), row)) for row in TOOLS]
            if args.tools else report(args.root.resolve()))
    print(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
