"""Refresh official anime and animation feeds, delivery receipts, and analytics exports."""
from __future__ import annotations

import json
import os
import sqlite3
import requests
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
SOURCES = Path("data/anime_news_sources.json")
DEFAULT_SOURCES = Path("config/anime_news_feeds.json")
MARKER = Path("data/v14_intelligence_refresh.json")


def channel_report(journal=None):
    """Read deployed switches, news refresh results and actual YouTube visibility."""
    from ct_v14_video_publish import ENABLE_FLAGS, JOURNAL, youtube_visibility
    from ct_v14_open_generative_ai import studio_status
    from ct_v14_news_publish import delivery_report, enabled

    flags = {"facebook": "CT_V14_ENABLE_FACEBOOK", "instagram": "CT_V14_ENABLE_INSTAGRAM",
             "x": "CT_V14_ENABLE_X", **ENABLE_FLAGS}
    report = {"enabled": {platform: os.getenv(flag, "").strip().lower() == "true"
                          for platform, flag in flags.items()},
              "x_credentials_present": all(os.getenv(k, "").strip() for k in
                  ("X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_TOKEN_SECRET")),
              "news": {"status": "no_refresh_record"},
              "open_generative_ai": studio_status()}
    if MARKER.is_file():
        try:
            marker = json.loads(MARKER.read_text(encoding="utf-8"))
            report["news"] = dict(marker.get("news") or {}, checked_at=marker.get("refreshed_at"))
        except (OSError, ValueError, TypeError, AttributeError):
            report["news"] = {"status": "unreadable_refresh_record"}
    config = SOURCES if SOURCES.is_file() else DEFAULT_SOURCES
    if config.is_file():
        try:
            supplied = json.loads(config.read_text(encoding="utf-8")).get("sources", [])
            report["news"]["configured_count"] = len(supplied)
            report["news"]["configuration"] = "operator" if config == SOURCES else "project"
        except (OSError, ValueError, TypeError, AttributeError):
            report["news"]["configuration"] = "unreadable"
    report["news"]["automatic_enabled"] = enabled()
    report["news"]["delivery"] = delivery_report(provider_links=True)
    path = Path(journal or JOURNAL)
    report["youtube"] = []
    if path.is_file():
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            rows = db.execute(
                "SELECT platform, remote_id, attempted_at, status FROM deliveries "
                "WHERE platform IN ('youtube_short','youtube_full_episode') AND remote_id IS NOT NULL "
                "ORDER BY attempted_at DESC LIMIT 20").fetchall()
        remote = youtube_visibility(row[1] for row in rows)
        report["youtube"] = [{"platform": p, "video_id": v, "attempted_at": stamp,
                              "journal": state, **remote.get(v, {"state": "invalid_video_id"})}
                             for p,v,stamp,state in rows]
    return report


def _refresh_news_sources(sources, queue_path=Path("output/v12/news_review_queue.json"), *, now=None):
    from v12_news import discover_news, save_news
    from ct_v14_news_publish import admit, enabled

    previous = json.loads(queue_path.read_text(encoding="utf-8")).get("entries", []) if queue_path.is_file() else []
    entries, checks = {}, []
    successes = 0
    admissions = 0
    automatic = enabled()
    for source in sources:
        url = source.get("url")
        try:
            drafts = discover_news([source], max_per_source=100 if automatic else 5)
            added = admit(source, drafts, now or datetime.now(timezone.utc)) if automatic else 0
            admissions += added
            checks.append({"source": source.get("name"), "status": "ok", "items": len(drafts), "new": added})
            successes += 1
        except Exception as exc:
            problem = {"source": source.get("name"), "status": "failed", "error": type(exc).__name__}
            if isinstance(exc, ValueError):
                problem["reason"] = str(exc)[:130]
            elif isinstance(exc, requests.HTTPError) and exc.response is not None:
                problem["http_status"] = exc.response.status_code
            checks.append(problem)
            drafts = [row for row in previous if row.get("source_feed") == url]
        for row in drafts:
            entries.setdefault(row["source_link"], row)
    if successes:
        save_news(list(entries.values()), queue_path)
    status = ("review_queue_refreshed" if successes == len(checks) else
              "partial_refresh" if successes else "refresh_failed")
    return {"status": status, "items": len(entries), "sources": checks, "new_bulletins": admissions,
            "publishing": "official_news_autopublish" if automatic else "review_only"}


def refresh_intelligence() -> dict:
    from ct_v14_news_publish import enabled
    now = datetime.now(IST)
    audience = {"status":"not_collected"}
    try:
        from ct_v20_audience_collect import collect
        audience = collect(now=now.astimezone(timezone.utc))
    except Exception as exc:
        audience = {"status":"hold","error_type":type(exc).__name__}
    state = {}
    if MARKER.is_file():
        try:
            state = json.loads(MARKER.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            state = {}
    config = SOURCES if SOURCES.is_file() else DEFAULT_SOURCES
    parser_version = Path(__file__).with_name("v12_news.py").stat().st_mtime_ns
    config_version = [str(config), config.stat().st_mtime_ns, parser_version, enabled()] if config.is_file() else None
    stamp = state.get("refreshed_at")
    if stamp and state.get("news_config") == config_version:
        try:
            interval = timedelta(minutes=10) if enabled() else timedelta(hours=1)
            if now - datetime.fromisoformat(stamp) < interval:
                return {"status": "already_refreshed_this_interval" if enabled() else "already_refreshed_this_hour",
                        "news": state.get("news", {}),
                        "analytics": state.get("analytics", {}), "audience": audience}
        except ValueError:
            pass

    news_result = {"status": "sources_not_configured", "items": 0}
    try:
        if config.is_file():
            payload = json.loads(config.read_text(encoding="utf-8"))
            sources = payload.get("sources") if isinstance(payload, dict) else None
            if not isinstance(sources, list):
                raise ValueError("anime news config must contain a sources list")
            if sources:
                news_result = _refresh_news_sources(sources, now=now)
            else:
                news_result = {"status": "no_sources_configured", "items": 0}
    except Exception as exc:
        news_result = {"status": "refresh_failed", "error_type": type(exc).__name__}

    analytics_result = {"status": "analytics_csv_missing"}
    csv_path = Path("data/analytics_daily.csv")
    if csv_path.is_file():
        try:
            from growth_analytics import summarize_csv
            report = summarize_csv(str(csv_path))
            out = Path("output/growth_report.json")
            out.parent.mkdir(parents=True, exist_ok=True)
            temp = out.with_suffix(out.suffix + ".tmp")
            temp.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                            encoding="utf-8")
            temp.replace(out)
            analytics_result = {"status": report.get("status", "refreshed"),
                                "latest_date": report.get("latest_date"),
                                "latest_pageviews": report.get("latest_pageviews")}
        except Exception as exc:
            analytics_result = {"status": "refresh_failed",
                                "error_type": type(exc).__name__}

    state = {"refreshed_at": now.isoformat(), "news_config": config_version, "news": news_result,
             "analytics": analytics_result, "audience": audience}
    MARKER.parent.mkdir(parents=True, exist_ok=True)
    temp = MARKER.with_suffix(MARKER.suffix + ".tmp")
    temp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
    temp.replace(MARKER)
    return {"status": "refreshed", "news": news_result, "analytics": analytics_result, "audience": audience}
