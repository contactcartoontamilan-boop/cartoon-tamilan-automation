"""Regressions for the Oracle hourly feed and ordered daily episode program."""
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import ct_episode_discovery as discovery
import ct_v14_scheduler as scheduler
import ct_v14_video_publish as video
from ct_v14_oracle_setup import FLAGS, configure_flags


def episode(series, n):
    return {"parent_url": f"https://cartoontamilan.in/novel/{series}/", "parent_title": series,
            "link": f"https://cartoontamilan.in/chapter/{series}-episode-{n}/",
            "title": f"{series} Episode {n}", "episode_number": n}


class HourlyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.schedule, self.state = self.root / "schedule.json", self.root / "state.sqlite"
        self.start = datetime(2026, 12, 1, tzinfo=scheduler.IST)
        self.sends = []
        self.sources = []
        self.feed = 0
        self.patches = [
            patch.dict(os.environ, FLAGS, clear=True),
            patch.object(scheduler, "_feed_story", side_effect=self.feed_story),
            patch.object(scheduler, "next_ongoing_episode", side_effect=self.choose),
            patch.object(scheduler, "_prepare_bundle", side_effect=self.prepare),
            patch.object(scheduler, "run", side_effect=self.image_upload),
            patch.object(scheduler, "run_video", side_effect=self.video_upload),
            patch("ct_v14_operations.refresh_intelligence", return_value={}),
        ]
        for mocker in self.patches:
            mocker.start()
            self.addCleanup(mocker.stop)

    def feed_story(self, jobs, reserved):
        self.feed += 1
        return episode("feed-series", self.feed), 0

    def choose(self, history, *, deferred_series=()):
        series = [k for k in ("a", "b", "c") if episode(k, 1)["parent_url"] not in deferred_series]
        s = min(series, key=lambda k: len(history.get(episode(k, 1)["parent_url"], set())))
        return episode(s, len(history.get(episode(s, 1)["parent_url"], set())) + 1)

    def prepare(self, folder, story, kind, platforms, cycle):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "chapter").write_text(story["link"])
        self.sources.append((kind, story["parent_title"], story["episode_number"]))
        return {p: ({"source_draft_id": "draft"} if kind == "feed" else {"video_sha256": "digest"})
                for p in platforms}

    def record(self, folder, args):
        self.assertEqual((folder / "chapter").read_text(), args["story_url"])
        self.sends.append((str(folder), args["platform"], args["story_url"]))

    def image_upload(self, folder, **args):
        self.record(folder, args)
        self.assertEqual(args["expected_draft_id"], "draft")
        return {"status": "completed", "results": [{"status": "published", "remote_id": "123"}]}

    def video_upload(self, folder, **args):
        self.record(folder, args)
        self.assertEqual(args["expected_digest"], "digest")
        if args["platform"] == "facebook_reel" and "/a-" in args["story_url"]:
            return {"status": "needs_reconciliation", "published": False}
        return {"status": "completed", "published": True, "remote_id": "456"}

    def tick(self, delta):
        return scheduler.process_due(self.root, self.schedule, self.state, now=self.start + delta)

    def test_two_days_slots_restart_channel_isolation_and_no_replays(self):
        for hours in range(48):
            self.tick(timedelta(hours=hours))
            self.assertFalse(self.tick(timedelta(hours=hours, minutes=1))["results"])
        jobs = scheduler.read_jobs(self.schedule)
        self.assertEqual(len(jobs), 48 * 2 + 7 * 4)  # Includes tomorrow morning's prepared bundle.
        self.assertEqual(len(self.sends), len(set(self.sends)))
        self.assertEqual(len(self.sends), 48 * 2 + 6 * 4)
        self.assertEqual([x[1:] for x in self.sources if x[0] == "video"],
                         [("a",1), ("b",1), ("c",1), ("b",2), ("c",2), ("b",3), ("c",3)])
        statuses = scheduler.show_status(self.schedule, self.state)["recorded"]
        self.assertEqual(statuses["needs_reconciliation"], 1)
        self.assertEqual(statuses.get("waiting_previous_episode", 0), 0)

    def test_prepare_ahead_and_publish_only_in_three_ist_hours(self):
        before = self.tick(timedelta(hours=8, minutes=59))
        self.assertEqual(before["video"]["jobs"], 4)
        self.assertFalse([s for s in self.sends if s[1] == "youtube_short"])
        for hour in (9, 12, 18):
            self.tick(timedelta(hours=hour))
            self.tick(timedelta(hours=hour, minutes=1))
        self.assertEqual(len([s for s in self.sends if s[1] == "youtube_short"]), 3)
        self.tick(timedelta(hours=23))
        self.assertEqual(len([s for s in self.sends if s[1] == "youtube_short"]), 3)

    def test_legacy_evening_batch_covers_new_slot_without_creating_a_fourth_episode(self):
        j = {"id":"legacy16","program":"video","platform":"youtube_short","bundle":"batches/video/old",
             "published":False,"scheduled_at":(self.start+timedelta(hours=16)).isoformat(),
             "story_url":episode("a",1)["link"],"series_key":"a","episode_number":1}
        self.assertEqual(scheduler._video_due(j).hour, 18)
        with scheduler.init_state(self.state) as db:
            scheduler._append(self.schedule,[j])
            result = scheduler._plan("video",self.root,self.schedule,db,self.start+timedelta(hours=18))
        self.assertEqual(result["slot"], "batches/video/2026-12-02/09")

    def test_long_render_lock_leaves_hourly_feeds_running(self):
        with scheduler._lock(self.schedule, "video"):
            result = self.tick(timedelta(hours=9))
        self.assertEqual(result["video"]["status"], "preparing")
        self.assertEqual([j["platform"] for j in result["results"]], ["instagram", "facebook"])
        result = self.tick(timedelta(hours=9, minutes=1))
        self.assertEqual(result["video"]["jobs"], 4)
        self.assertEqual(len([s for s in self.sources if s[0] == "feed"]), 1)

    def test_undelivered_batch_moves_together_when_a_series_is_behind(self):
        platforms = ("facebook_reel", "instagram_reel", "youtube_short", "youtube_full_episode")
        def batch(number, at):
            story = episode("a",number)
            return [dict(id=f"a-{number}-{p}", platform=p, program="video", bundle=f"batches/video/a{number}",
                         story_url=story["link"], series_key=story["parent_url"], series_title="a",
                         episode_number=number, video_sha256="digest", published=False,
                         scheduled_at=at.isoformat(),repost_round=0) for p in platforms]
        first = batch(1,self.start-timedelta(days=1))
        second = batch(2,self.start+timedelta(hours=9))
        scheduler._append(self.schedule,first+second)
        with scheduler.init_state(self.state) as db:
            for j in first:
                status = "retry_shortened" if j["platform"] == "facebook_reel" else "published"
                db.execute("INSERT INTO jobs VALUES (?,?,?,'{}')",(j["id"],status,self.start.isoformat()))
            db.commit()
            change = scheduler._plan("video",self.root,self.schedule,db,self.start+timedelta(hours=8))
            self.assertEqual(change["series"], "b")
            planned = scheduler.read_jobs(self.schedule)
            self.assertEqual({j["id"] for j in planned if j.get("held_for_series")},{j["id"] for j in second})
            alternatives = [j for j in planned if j.get("series_title")=="b"]
            self.assertEqual({j["platform"] for j in alternatives},set(platforms))
            db.execute("UPDATE jobs SET status='published' WHERE job_id=?",(first[0]["id"],))
            db.commit()
            resumed = scheduler._plan("video",self.root,self.schedule,db,self.start+timedelta(hours=9))
            self.assertEqual(resumed["reused_bundle"],second[0]["bundle"])
            active = [j for j in scheduler.read_jobs(self.schedule) if j["id"] in {x["id"] for x in second}]
            self.assertTrue(all(not j["held_for_series"] and j["video_sha256"]=="digest"
                                and j["scheduled_at"]==(self.start+timedelta(hours=12)).isoformat() for j in active))

    def test_older_facebook_gap_leaves_capacity_for_current_evening_release(self):
        s = episode("a",1)
        def job(key, when, series):
            return dict(id=key,platform="facebook_reel",program="video",bundle="batches/video/"+key,
                        scheduled_at=when.isoformat(),published=False,story_url=s["link"],
                        series_key=series,episode_number=1,video_sha256="digest")
        older = job("old", self.start-timedelta(days=1),"old")
        already = [job("sent"+str(h), self.start+timedelta(hours=h),"sent"+str(h)) for h in (0,8)]
        evening = job("evening",self.start+timedelta(hours=18),"evening")
        scheduler._append(self.schedule,[older,*already,evening])
        with scheduler.init_state(self.state) as db, patch.object(scheduler,"_deliver",return_value=("published",{})) as send:
            for j in already:
                db.execute("INSERT INTO jobs VALUES (?,'published',?,'{}')",(j["id"],j["scheduled_at"]))
            db.commit()
            scheduler._deliver_due(self.root,self.schedule,db,self.start+timedelta(hours=12))
            send.assert_not_called()
            scheduler._deliver_due(self.root,self.schedule,db,self.start+timedelta(hours=18))
            self.assertEqual([call.args[1]["id"] for call in send.call_args_list],["evening"])

    def test_queue_checkpoint_survives_schedule_write_failure(self):
        with patch.object(scheduler, "_append", side_effect=OSError("schedule busy")):
            self.assertEqual(self.tick(timedelta())["video"]["status"], "preparation_failed")
        self.tick(timedelta(minutes=6))
        self.assertEqual(self.feed, 1)
        self.assertEqual(scheduler.next_ongoing_episode.call_count, 1)
        self.assertEqual(len(scheduler.read_jobs(self.schedule)), 6)

    def test_one_series_with_stuck_facebook_still_sends_youtube_and_instagram_in_order(self):
        platforms = ("facebook_reel", "instagram_reel", "youtube_short", "youtube_full_episode")
        story = episode("a", 1)
        earlier = [dict(id="first-"+p, platform=p, program="video", bundle="batches/video/first",
                        scheduled_at=(self.start-timedelta(days=1)).isoformat(), published=False,
                        series_key=story["parent_url"], series_title="a", episode_number=1,
                        story_url=story["link"], video_sha256="digest") for p in platforms]
        scheduler._append(self.schedule, earlier)
        def only_series(history, *, deferred_series):
            if story["parent_url"] in deferred_series:
                raise discovery.NoReadyEpisode("all available series deferred")
            return episode("a", max(history[story["parent_url"]]) + 1)
        scheduler.next_ongoing_episode.side_effect = only_series
        with scheduler.init_state(self.state) as db:
            for j in earlier:
                old = "needs_reconciliation" if j["platform"] == "facebook_reel" else "published"
                db.execute("INSERT INTO jobs VALUES (?,?,?,'{}')", (j["id"], old, j["scheduled_at"]))
            db.commit()
            self.assertEqual(scheduler._plan("video", self.root, self.schedule, db,
                                             self.start+timedelta(hours=8))["episode"], 2)
            results = scheduler._deliver_due(self.root, self.schedule, db, self.start+timedelta(hours=9))
        new_jobs = {j["id"]:j["platform"] for j in scheduler.read_jobs(self.schedule)}
        by_platform = {new_jobs[r["id"]]: r["status"] for r in results}
        self.assertEqual(by_platform.pop("facebook_reel"), "waiting_previous_episode")
        self.assertEqual(by_platform, dict.fromkeys(platforms[1:], "published"))

    def test_verified_old_receipt_counts_as_published_and_root_stays_compatible(self):
        s = episode("old", 1)
        job = dict(id="legacy", platform="facebook", scheduled_at=self.start.isoformat(),
                   story_url=s["link"], published=False)
        scheduler._append(self.schedule, [job])
        prior = {"status":"already_attempted","previous_status":"published","remote_id":"123"}
        with patch.object(scheduler, "run", return_value={"results":[prior]}) as publish, patch.dict(
                os.environ, {"CT_V14_AUTO_SCHEDULE_QUEUE": "false"}):
            self.assertEqual(self.tick(timedelta())["results"][0]["status"], "published")
            self.assertEqual(publish.call_args.args[0], self.root)
            self.assertFalse(self.tick(timedelta(minutes=2))["results"])


class ChapterAndReceiptTests(unittest.TestCase):
    def test_remote_match_must_have_identical_caption_and_attempt_time(self):
        from ct_v14_meta_reconcile import _matches
        stamp = datetime.now(scheduler.IST)
        rows = {"1": {"caption": "story", "timestamp": stamp.isoformat()},
                "2": {"caption": "different", "timestamp": stamp.isoformat()},
                "3": {"caption": "story", "timestamp": (stamp-timedelta(days=1)).isoformat()}}
        self.assertEqual(_matches(rows, {"story"}, stamp), ["1"])

    def test_reconciliation_updates_both_receipts_and_cannot_reuse_remote_id(self):
        from ct_v14_meta_reconcile import _record
        from ct_v14_social_publish import _connect_journal
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            ledger = path / "ledger.sqlite"
            db = scheduler.init_state(path / "state.sqlite")
            self.addCleanup(db.close)
            journal = _connect_journal(ledger)
            self.addCleanup(journal.close)
            for key in ("a", "b"):
                journal.execute("INSERT INTO deliveries VALUES ('instagram',?,?,'uncertain',NULL,'now')", (key,key))
                db.execute("INSERT INTO jobs VALUES (?,'needs_reconciliation','now','{}')",(key,))
            journal.commit()
            db.commit()
            def record(key):
                return _record(db, {"id":key,"platform":"instagram","story_url":key}, {"id":key}, ledger, "123")
            self.assertTrue(record("a"))
            self.assertFalse(record("b"))
            self.assertEqual(db.execute("SELECT status FROM jobs WHERE job_id='a'").fetchone()[0],"published")
            self.assertEqual(journal.execute("SELECT status FROM deliveries WHERE draft_id='b'").fetchone()[0],"uncertain")

    def test_facebook_completion_accepts_documented_status_and_excludes_drafts(self):
        with patch.dict(os.environ, {"META_PAGE_ACCESS_TOKEN": "test"}), patch.object(
                video.requests, "get"), patch.object(video, "_meta_response", side_effect=[
                    {"status": {"publishing_phase": {"status": "completed", "publish_status": "published"}}},
                    {"status": {"publishing_phase": {"status": "completed", "publish_status": "draft"}}}]):
            self.assertEqual(video._facebook_reel_status("123"), "published")
            self.assertEqual(video._facebook_reel_status("123"), "processing")

    def test_only_ongoing_and_consecutive_real_chapter(self):
        novels = [dict(link=f"https://cartoontamilan.in/novel/{k}/", title=k, series_status=status)
                  for k,status in (("a","ongoing"), ("b","ongoing"), ("c","completed"))]

        def html(url, session):
            if "/novel/" in url:
                slug = url.split("/")[-2]
                n = 2 if slug == "a" else 1
                return (f'<div class="chapter-box"><a href="/chapter/{slug}-episode-{n}/">'
                        f'Episode {n}</a></div><aside><a href="/chapter/other-episode-1/">Episode 1</a></aside>')
            return '<h1>Episode 1</h1><div class="chapter-content">' + "கதையின் தொடக்கம். " * 30 + '</div>'

        with patch.object(discovery, "discover", return_value=novels), patch.object(discovery, "_get_html", side_effect=html):
            chosen = discovery.next_ongoing_episode({})
            self.assertEqual(chosen["parent_title"], "b")
            with self.assertRaisesRegex(ValueError, "next episode"):
                discovery.next_ongoing_episode({novels[1]["link"]: {1}})
        self.assertEqual(discovery._episode_number("https://cartoontamilan.in/chapter/%E0%AE%85/"), 0)

    def test_facebook_processing_uses_saved_video_id_through_restart(self):
        s = episode("a", 1)
        with tempfile.TemporaryDirectory() as tmp:
            journal = Path(tmp) / "videos.sqlite"
            item = dict(id="one", story_url=s["link"], video_sha256="digest", platform="facebook_reel")
            args = dict(platform="facebook_reel", story_url=s["link"], live=True,
                        journal=journal, episode_once=True)
            sender = unittest.mock.Mock(return_value={"id":"789", "processing":True})
            with patch.object(video, "_load_video", return_value=item), patch.object(video, "_require_live"), patch.object(
                    video, "_facebook_reel_status", side_effect=["processing", "published"]) as lookup:
                self.assertEqual(video.run(sender=sender, **args)["status"], "processing")
                item["id"] = "rerendered"
                self.assertFalse(video.run(sender=sender, **args)["published"])
                self.assertTrue(video.run(sender=sender, **args)["published"])
                self.assertEqual(video.run(sender=sender, **args)["remote_id"], "789")
                self.assertEqual(lookup.call_count, 2)
            sender.assert_called_once()

    def test_only_the_same_chapters_published_reading_is_linked(self):
        from contextlib import closing
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        item = dict(platform="instagram_reel", caption="தமிழ்", story_url=episode("a", 1)["link"])
        with closing(video._connect(root/"video.sqlite")) as db:
            insert = "INSERT INTO deliveries(platform,draft_id,story_url,status,remote_id,attempted_at) VALUES (?,?,?,?,?,?)"
            db.execute(insert, ("youtube_full_episode","other",episode("a",2)["link"],"published","Abc123Def45","now"))
            db.execute(insert, ("youtube_full_episode","same",item["story_url"],"processing","Zyx987Qrs65","now"))
            self.assertEqual(video._episode_caption(item, db), "தமிழ்")
            db.execute("UPDATE deliveries SET status='published' WHERE draft_id='same'")
            caption = video._episode_caption(item, db)
            self.assertTrue(caption.endswith("https://www.youtube.com/watch?v=Zyx987Qrs65"))
            self.assertEqual(video._episode_caption(dict(item, caption=caption), db), caption)

    def test_tamil_series_name_and_both_outro_destinations(self):
        from urllib.parse import quote
        from ct_v14_episode_cards import episode_labels, readable, REEL_OUTRO, REEL_DESCRIPTION, sentence_end
        name = "நிழல் விளையாட்டு"
        encoded = quote(quote(name))
        story = {"title": "எபிசோடு 1", "parent_title": name, "slug": encoded, "episode_number": 1}
        self.assertEqual(episode_labels(story), (name, "எபிசோடு 1"))
        self.assertEqual(readable(encoded), name)
        self.assertEqual(readable("%FF"), "")
        for term in ("டாட் இன்", "வீடியோவாக", "ஆடியோ", "யூடியூபில்", "ஆஃபிஷியல்"):
            self.assertIn(term, REEL_OUTRO)
        for destination in ("CartoonTamilan.in", "Cartoon Tamilan Official"):
            self.assertIn(destination, REEL_DESCRIPTION)
        self.assertTrue(sentence_end("கதவு திறந்தது!”"))
        self.assertFalse(sentence_end("அவனது"))

    def test_live_video_requires_verified_audio_before_claim(self):
        with patch.object(video.subprocess, "check_output", return_value=""):
            with self.assertRaisesRegex(ValueError, "audio track"):
                video._require_audio("silent.mp4")

    def test_page_rejection_releases_one_corrected_attempt(self):
        from contextlib import closing
        from datetime import timezone
        from ct_v14_meta_reconcile import _duration_retry
        story = episode("a", 1)
        job = {"id": "scheduled", "platform": "facebook_reel", "story_url": story["link"]}
        item = {"id": "draft", "story_url": story["link"], "video_sha256": "digest",
                "platform": "facebook_reel", "story_title": "எழில்", "video_file": "old.mp4"}
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        journal = root / "videos.sqlite"
        when = datetime.now(timezone.utc)-timedelta(hours=2)
        msg = "HTTP 400 code=100 error_subcode=1363143"
        with closing(video._connect(journal)) as led, closing(scheduler.init_state(root/"state.sqlite")) as db:
            led.execute("INSERT INTO deliveries(platform,draft_id,story_url,status,attempted_at,error) "
                        "VALUES ('facebook_reel','draft',?,'uncertain',?,?)", (story["link"],when.isoformat(),msg))
            led.commit()
            db.execute("INSERT INTO jobs VALUES ('scheduled','needs_reconciliation',?,'{}')",(when.isoformat(),))
            db.commit()
            since = when-timedelta(hours=1)
            duplicate = {"123": {"created_time": when.isoformat(), "description": story["link"]}}
            with patch.object(video,"_duration",return_value=94):
                self.assertFalse(_duration_retry(db,job,item,journal,duplicate,since))
                self.assertTrue(_duration_retry(db,job,item,journal,{},since))
                self.assertFalse(_duration_retry(db,job,item,journal,{},since))
        sender = unittest.mock.Mock(return_value={"id":"1234"})
        args = dict(platform="facebook_reel",story_url=story["link"],live=True,journal=journal,
                    expected_digest="digest",episode_once=True,sender=sender)
        with patch.object(video,"_load_video",return_value=item), patch.object(video,"_require_live"):
            self.assertTrue(video.run(**args)["published"])
            self.assertTrue(video.run(**args)["published"])
            sender.assert_called_once()
    def test_meta_diagnostics_only_disclose_codes_and_categories(self):
        from social.meta_common import provider_diagnostic
        diagnostic = provider_diagnostic(
            "HTTP 400; code=100; error_subcode=2207001; message=Invalid parameter "
            "with access token EXAMPLE-VALUE; fbtrace_id=EXAMPLE-TRACE")
        self.assertEqual(diagnostic["http"], 400)
        self.assertEqual(diagnostic["code"], 100)
        self.assertEqual(diagnostic["subcode"], 2207001)
        self.assertIn("invalid parameter", diagnostic["categories"])
        self.assertNotIn("EXAMPLE", str(diagnostic))

    def test_configuration_preserves_unrelated_values_and_operator_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text("EXISTING=value\nDRY_RUN=true\nDRY_RUN=true\n")
            configure_flags(path)
            self.assertIn("EXISTING=value\n",path.read_text())
            self.assertEqual(path.read_text().count("DRY_RUN="),1)
            self.assertEqual(path.stat().st_mode & 0o777,0o600)
            new = path.read_text().replace("DRY_RUN=false","DRY_RUN=true")
            path.write_text(new)
            configure_flags(path)
            self.assertEqual(path.read_text(),new)

    def test_youtube_waits_for_public_processed_video_without_uploading_again(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        rid = "Abc123Def45"
        item = {"id": "draft", "platform": "youtube_full_episode", "story_url": episode("a", 1)["link"],
                "caption": "Episode 1", "video_sha256": "digest"}
        args = dict(journal=root/"deliveries.sqlite", outdir=root, platform=item["platform"],
                    story_url=item["story_url"], live=True)
        sender = unittest.mock.Mock(return_value={"id": rid, "processing": True})
        def check(privacy, upload):
            return video._youtube_resource({"status": {"privacyStatus": privacy, "uploadStatus": upload}})
        with patch.object(video, "_load_video", return_value=item), patch.object(video, "_require_live"), \
             patch.object(video, "youtube_visibility", side_effect=[{rid: check("private","processed")},
                                                                   {rid: check("public","processed")}]):
            self.assertEqual(check("public", "uploaded")["state"], "processing")
            self.assertFalse(video.run(**args, sender=sender)["published"])
            self.assertFalse(video.run(**args, sender=sender)["published"])
            self.assertTrue(video.run(**args, sender=sender)["published"])
        sender.assert_called_once()

    def test_news_preserves_other_sources_if_one_feed_fails(self):
        from ct_v14_operations import _refresh_news_sources
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        queue = Path(tmp.name)/"queue.json"
        a, b = {"name":"A","url":"https://a.example/rss"}, {"name":"B","url":"https://b.example/rss"}
        old = {"source_feed":b["url"], "source_link":"https://b.example/old"}
        new = {"source_feed":a["url"], "source_link":"https://a.example/new"}
        queue.write_text(json.dumps({"entries":[old]}))
        with patch("v12_news.discover_news", side_effect=[[new], ValueError("unavailable")]):
            result = _refresh_news_sources([a,b], queue)
        self.assertEqual(result["status"], "partial_refresh")
        self.assertEqual(json.loads(queue.read_text())["entries"], [new,old])

    def test_public_channel_feed_confirms_ids_but_unlisted_link_does_not(self):
        channel = "UC" + "Z"*22
        first, last = "Abc123Def45", "Zyx987Qrs65"
        public = unittest.mock.Mock(ok=True)
        public.json.return_value = {"type":"video", "author_name":"Cartoon Tamilan",
                                    "author_url":"https://www.youtube.com/channel/" + channel}
        feed = unittest.mock.Mock()
        feed.content = (f'<feed xmlns="http://www.w3.org/2005/Atom" xmlns:yt="http://www.youtube.com/xml/schemas/2015">'
                        f'<entry><yt:videoId>{last}</yt:videoId><yt:channelId>{channel}</yt:channelId></entry></feed>').encode()
        with patch.object(video.requests, "get", side_effect=[public, feed]):
            result = video._public_youtube_status([first, last], "insufficientPermissions")
        self.assertEqual(result[first]["state"], "link_accessible")
        self.assertEqual(result[last]["state"], "published")

    def test_facebook_resumes_one_saved_upload_without_sending_video_bytes_again(self):
        from contextlib import closing
        from ct_v14_meta_reconcile import _queue_saved_finish
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        ledger, state = root/"video.sqlite", root/"schedule.sqlite"
        rid, url = "123456789", episode("a", 1)["link"]
        job = {"id":"job-a1", "platform":"facebook_reel", "story_url":url}
        item = dict(id="draft", platform="facebook_reel", story_title="தொடர்", story_url=url,
                    video_sha256="digest", caption="caption")
        with closing(video._connect(ledger)) as journal:
            journal.execute("INSERT INTO deliveries(platform,draft_id,story_url,status,remote_id,attempted_at) "
                            "VALUES (?,?,?,'uncertain',?,'now')", ("facebook_reel", item["id"], url, rid))
            journal.commit()
        row = {"remote_id":rid,"status":"uncertain"}
        phases = {"http":400,"code":100,"subcode":1363143,
                  "uploading_phase":"complete","processing_phase":"not_started","publishing_phase":"not_started"}
        with closing(scheduler.init_state(state)) as db:
            db.execute("INSERT INTO jobs VALUES (?,'needs_reconciliation','now','{}')", (job["id"],))
            db.commit()
            self.assertFalse(_queue_saved_finish(db, job, item, ledger, row, {rid:{}}, phases))
            self.assertTrue(_queue_saved_finish(db, job, item, ledger, row, {}, phases))
            self.assertFalse(_queue_saved_finish(db, job, item, ledger, row, {}, phases))
        provider = {key: {"status": phases[key]} for key in ("uploading_phase","processing_phase","publishing_phase")}
        args = dict(outdir=root, platform="facebook_reel", story_url=url, live=True, journal=ledger,
                    expected_digest="digest",episode_once=True)
        with patch.object(video,"_load_video",return_value=item), patch.object(video,"_require_live"), \
             patch.object(video,"_facebook_upload_phases",return_value=provider), \
             patch.object(video,"_finish_facebook_reel",return_value={"id":rid,"processing":True}) as finish, \
             patch.object(video,"_publish_facebook_reel") as upload, patch.object(video,"_facebook_reel_status",return_value="published"):
            self.assertFalse(video.run(**args)["published"])
            self.assertTrue(video.run(**args)["published"])
            self.assertTrue(video.run(**args)["published"])
            self.assertEqual(finish.call_args.args[0],rid)
            finish.assert_called_once()
            upload.assert_not_called()
