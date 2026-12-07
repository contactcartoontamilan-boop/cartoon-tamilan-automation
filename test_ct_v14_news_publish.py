from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch
from PIL import Image
import numpy as np

import ct_v14_news_publish as news
import ct_v14_video_publish as video
from ct_v14_news_media import bulletin_text, render_bulletin
from ct_v14_news_music import music_mood
from ct_v14_news_photos import SourcePhotoUnavailable, _article_photos, _studio_photos, source_photo
from ct_v14_youtube_reconnect import KEYS, replace_credentials
from ct_v14_oracle_setup import MARKER, configure_flags
from v12_news import discover_news


class OfficialNewsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = self.root / "news.sqlite3"
        self.now = datetime(2026, 12, 7, 9, tzinfo=timezone.utc)
        self.source = dict(name="Animation Studio", url="https://studio.example/rss", official_source_confirmed=True,
                           category="animation", auto_publish=True)
        self.item = dict(source_link="https://studio.example/trailer", source=self.source["name"],
                         headline="Winter trailer arrives", source_feed=self.source["url"], studio_video=False,
                         published_at=self.now.isoformat(), category="animation", news_autopublish=True)
        self.gates = {"CT_V14_NEWS_AUTOPUBLISH": "true", "CT_V14_LIVE_PUBLISH": "YES_I_APPROVE_V14",
                      "DRY_RUN": "false", **{video.ENABLE_FLAGS[p]: "true" for p in news.PLATFORMS}}

    def discover(self, source, xml):
        session = Mock()
        session.get.return_value = Mock(status_code=200, content=xml.encode())
        return discover_news([source], session)

    def test_trust_timestamp_and_canonical_dedup(self):
        feed = ('<rss version="2.0"><channel><item><title>Studio announces trailer</title>'
                '<link>https://studio.example/trailer?utm_source=fan&amp;lang=en#latest</link>'
                '<pubDate>Mon, 07 Dec 2026 08:00:00 GMT</pubDate></item>'
                '<item><title>Rumour</title><link>https://studio.example/rumour</link>'
                '<pubDate>Mon, 07 Dec 2026 08:00:00 GMT</pubDate></item>'
                '<item><title>Undated</title><link>https://studio.example/archive</link></item>'
                '<item><title>Unrelated host</title><link>https://other.example/news</link></item>'
                '</channel></rss>')
        rows = self.discover(self.source, feed)
        self.assertEqual([row["news_autopublish"] for row in rows], [True, False, False])
        self.assertEqual(rows[0]["source_link"], "https://studio.example/trailer?lang=en")
        self.assertEqual(news.admit(self.source, rows, self.now, self.db), 1)
        self.assertEqual(news.admit(self.source, rows, self.now, self.db), 0)
        self.assertFalse(self.discover(dict(self.source, auto_publish=False), feed)[0]["news_autopublish"])
        self.assertTrue(all(c == {"pending": 1} for c in news.delivery_report(self.db)["counts"].values()))
        self.assertEqual(set(news.delivery_report(self.db)["counts"]), set(news.PLATFORMS))

    def test_official_channel_identity_and_entry_link(self):
        channel = "UC" + "q"*22
        source = dict(self.source, youtube_channel_id=channel,
                      url="https://www.youtube.com/feeds/videos.xml?channel_id=" + channel)
        feed = (f'<feed xmlns="http://www.w3.org/2005/Atom" xmlns:yt="http://www.youtube.com/xml/schemas/2015">'
                f'<yt:channelId>{channel}</yt:channelId><entry><yt:channelId>{channel}</yt:channelId>'
                '<yt:videoId>Abc123Def45</yt:videoId><link href="https://www.youtube.com/shorts/Abc123Def45"/>'
                '<published>2026-12-07T08:00:00Z</published><title>Animation teaser</title></entry></feed>')
        valid = self.discover(source, feed)
        self.assertTrue(valid[0]["news_autopublish"])
        self.assertEqual(valid[0]["source_link"], "https://www.youtube.com/watch?v=Abc123Def45")
        # YouTube also uses the raw 22-character resource ID at the Atom feed root.
        raw_id_feed = feed.replace(f"<yt:channelId>{channel}</yt:channelId>",
                                   f"<id>yt:channel:{channel[2:]}</id><yt:channelId>{channel[2:]}</yt:channelId>", 1)
        self.assertTrue(self.discover(source, raw_id_feed)[0]["news_autopublish"])
        self.assertTrue(self.discover(source, feed.replace("<yt:channelId>"+channel+"</yt:channelId>",
                            "<author><uri>https://www.youtube.com/channel/"+channel+"</uri></author>"))[0]["news_autopublish"])
        self.assertEqual(self.discover(source, feed.replace("/shorts/Abc", "/shorts/Xbc")), [])
        with self.assertRaises(ValueError):
            self.discover(source, feed.replace(channel, "UC" + "j"*22, 1))

    def test_initial_freshness_and_recovery_after_source_outage(self):
        old = dict(self.item, published_at=(self.now-timedelta(days=2)).isoformat())
        future = dict(self.item, published_at=(self.now+timedelta(hours=1)).isoformat())
        self.assertEqual(news.admit(self.source, [old, future], self.now, self.db), 0)
        self.assertEqual(news.admit(self.source, [future], self.now+timedelta(days=3), self.db), 1)

    def test_donghua_news_matches_studio_announcement_in_chinese(self):
        source = dict(self.source, category="donghua", announcements_only=True)
        feed = ('<rss version="2.0"><channel><item><title>新片定档！正式预告</title>'
                '<link>https://studio.example/film</link><pubDate>Mon, 07 Dec 2026 08:00:00 GMT</pubDate>'
                '</item></channel></rss>')
        row, = self.discover(source, feed)
        self.assertTrue(row["news_autopublish"])
        beat, label, caption = bulletin_text(row)
        self.assertEqual((beat, label), ("டோங்ஹுவா", "டிரெய்லர்"))
        self.assertIn("#DonghuaNews", caption)

    def test_channel_failure_and_processing_restart_do_not_duplicate_publications(self):
        news.admit(self.source, [self.item], self.now, self.db)
        def send(row, media, journal):
            if row["platform"] == "youtube_short":
                return {"status":"preflight_wait", "error":video.YOUTUBE_INVALID_GRANT}
            if row["platform"] == "facebook_reel":
                return {"status":"processing", "remote_id":"43"}
            return {"published":True,"remote_id":"42"}
        with patch.dict(os.environ, self.gates), patch.object(news, "_publish_one", side_effect=send) as publish:
            result = news.deliver_news(self.now, database=self.db)
            self.assertEqual(result, {"instagram_reel":"published","facebook_reel":"processing","youtube_short":"preflight_wait"})
            self.assertEqual(news.deliver_news(self.now+timedelta(minutes=1), database=self.db), {})
            publish.side_effect = lambda row, *args: {"published": True, "remote_id": "43"}
            self.assertEqual(news.deliver_news(self.now+timedelta(minutes=2), database=self.db), {"facebook_reel":"published"})
            self.assertEqual(news.deliver_news(self.now+timedelta(minutes=15), database=self.db), {"youtube_short":"published"})
        self.assertEqual(len(news.delivery_report(self.db)["latest_published"]), 3)
        self.assertEqual(publish.call_count, 5)

    def test_only_proven_pre_upload_failure_is_retried(self):
        item = {"platform":"youtube_short","story_url":self.item["source_link"],"id":"bulletin","caption":"Test"}
        path = self.root/"delivery.sqlite3"
        args = dict(confirm=video.CONFIRMATION,journal=path)
        sender = Mock(side_effect=[video.YouTubeGrantError(video.YOUTUBE_INVALID_GRANT), {"id":"Abc123Def45"}])
        with patch.object(video, "_require_live"):
            missing = video.publish_verified_video(item, sender=sender, expected_remote_id="previouslyAccepted", **args)
            self.assertEqual(missing["status"], "needs_reconciliation")
            sender.assert_not_called()
            self.assertEqual(video.publish_verified_video(item, sender=sender, **args)["status"], "preflight_wait")
            self.assertTrue(video.publish_verified_video(item, sender=sender, **args)["published"])
            self.assertTrue(video.publish_verified_video(item, sender=sender, **args)["published"])
            self.assertEqual(sender.call_count, 2)
            unknown = Mock(side_effect=RuntimeError("Upload acknowledgement missing"))
            other = dict(item, id="unknown")
            self.assertEqual(video.publish_verified_video(other, sender=unknown, **args)["status"], "needs_reconciliation")
            self.assertEqual(video.publish_verified_video(other, sender=unknown, **args)["status"], "already_attempted")
            unknown.assert_called_once()

    def test_facebook_polls_same_id_while_new_items_are_waiting(self):
        news.admit(self.source, [self.item], self.now, self.db)
        gates = dict(self.gates, CT_V14_ENABLE_INSTAGRAM_REELS="false", CT_V14_ENABLE_YOUTUBE_SHORTS="false")
        outcome = [{"status":"processing","remote_id":"41"}, {"published":True,"remote_id":"41"},
                   {"status":"processing","remote_id":"42"}]
        with patch.dict(os.environ,gates), patch.object(news,"_publish_one", side_effect=outcome) as calls:
            news.deliver_news(self.now, database=self.db)
            news.admit(self.source, [dict(self.item,source_link="https://studio.example/second")], self.now, self.db)
            news.deliver_news(self.now+timedelta(minutes=2),database=self.db)
        self.assertEqual(calls.call_args_list[1].args[0]["remote_id"], "41")
        self.assertEqual(calls.call_args_list[2].args[0]["source_link"], "https://studio.example/second")
        self.assertEqual(news.delivery_report(self.db)["counts"]["facebook_reel"], {"processing":1,"published":1})

    def test_refresh_scope_and_secret_file_update(self):
        old = self.root/".env"
        old.write_text("KEEP=yes\nYOUTUBE_CLIENT_ID=stale\nexport YOUTUBE_CLIENT_ID=stale\n")
        values = dict.fromkeys(KEYS, "fixture")
        with patch("ct_v14_youtube_reconnect.refresh_youtube_credentials", return_value={"scope":"openid"}):
            with self.assertRaises(ValueError):
                replace_credentials(old, values)
        self.assertIn("stale", old.read_text())
        with patch("ct_v14_youtube_reconnect.refresh_youtube_credentials",
                   return_value={"scope":"https://www.googleapis.com/auth/youtube.upload"}):
            replace_credentials(old, values)
        self.assertEqual(old.stat().st_mode & 0o777, 0o600)
        self.assertEqual(old.read_text().count("YOUTUBE_CLIENT_ID="), 1)
        self.assertIn("KEEP=yes", old.read_text())
        self.assertNotIn("stale", old.read_text())

    def test_enable_existing_deployment_preserving_operator_switches(self):
        path = self.root/".env"
        path.write_text(MARKER + "\nDRY_RUN=true\n")
        configure_flags(path)
        self.assertEqual(path.read_text(), MARKER + "\nDRY_RUN=true\nCT_V14_NEWS_AUTOPUBLISH=true\n")
        disabled = path.read_text().replace("AUTOPUBLISH=true","AUTOPUBLISH=false")
        path.write_text(disabled)
        configure_flags(path)
        self.assertEqual(path.read_text(), disabled)

    def test_feed_and_same_article_preserve_update_photo_and_credit(self):
        url = "https://cdn.example/winter.jpg"
        feed = ('<rss version="2.0"><channel><item><title>Winter trailer</title>'
                '<link>https://studio.example/trailer</link><pubDate>Mon, 07 Dec 2026 08:00:00 GMT</pubDate>'
                f'<enclosure type="image/jpeg" url="{url}"/></item></channel></rss>')
        row, = self.discover(self.source, feed)
        self.assertEqual(row["photo_candidates"][0]["url"], url)
        self.assertEqual(news.admit(self.source, [dict(row, photo_candidates=[])], self.now, self.db), 1)
        self.assertEqual(news.admit(self.source, [row], self.now, self.db), 0)
        with sqlite3.connect(self.db) as db:
            self.assertEqual(json.loads(db.execute("SELECT candidates FROM item_photos").fetchone()[0])[0]["url"], url)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 3)
        html = (f'<meta property="og:image" content="{url}"><article><figure><img src="{url}">'
                '<figcaption>© Winter Studio</figcaption></figure></article>'
                '<aside><img src="/unrelated.jpg"></aside>')
        self.assertEqual(_article_photos(html, row["source_link"]), [
            {"url": url, "origin": "article_photo", "credit": "© Winter Studio"}])
        self.assertEqual(_article_photos('<link rel="canonical" href="/different">'+html, row["source_link"]), [])
        stream = BytesIO()
        Image.new("RGB", (640, 360), "orange").save(stream, "JPEG")
        with patch("ct_v14_news_photos._read", side_effect=[(html.encode(), row["source_link"]),
                                                            (stream.getvalue(),url)]) as read:
            image, source = source_photo(row, [])
            self.assertEqual(image.size, (640,360))
            self.assertEqual(source["url"], url)
            self.assertEqual(read.call_count, 2)
        studio = _studio_photos("https://www.youtube.com/watch?v=Abc123Def45", [
            {"url":"https://i.ytimg.com/vi/OtherVid123/0.jpg"}, {"url":"https://fan.example/pic.jpg"}])
        self.assertTrue(all("i.ytimg.com/vi/Abc123Def45/" in s["url"] for s in studio))

    def test_missing_photo_waits_without_upload_then_recovers(self):
        news.admit(self.source, [self.item], self.now, self.db)
        with patch.dict(os.environ, self.gates), patch.object(news, "render_bulletin", side_effect=SourcePhotoUnavailable), \
                patch.object(news, "publish_verified_video") as sender:
            self.assertEqual(set(news.deliver_news(self.now, database=self.db).values()), {"waiting_source_photo"})
            self.assertEqual(news.deliver_news(self.now+timedelta(minutes=29), database=self.db), {})
            sender.assert_not_called()
        with patch.dict(os.environ, self.gates), patch.object(news, "_publish_one", return_value={
                "published": True, "remote_id": "123", "news_media": {
                    "format": news.FORMAT, "photo_origin": "article_photo", "photo_host": "studio.example",
                    "music_mood": "warm"}}):
            news.deliver_news(self.now+timedelta(minutes=30), database=self.db)
        report = news.delivery_report(self.db)
        self.assertEqual(report["source_photo_music"]["instagram_reel"]["music_mood"], "warm")

    def test_upload_marks_only_newly_submitted_file_and_instagram_cover(self):
        item = {"platform":"instagram_reel","story_url":self.item["source_link"],"id":"cover",
                "caption":"news","video_sha256":"a"*64}
        with patch.object(video, "_require_live"):
            args = dict(sender=lambda payload: {"id": "123"}, confirm=video.CONFIRMATION, journal=self.root/"journal")
            self.assertEqual(video.publish_verified_video(item, **args)["submitted_sha256"], "a"*64)
            self.assertNotIn("submitted_sha256", video.publish_verified_video(item, **args))
        from social import instagram
        with patch.object(instagram,"_instagram_id_and_token",return_value=("ig","token")), \
                patch.object(instagram,"graph_post") as post:
            instagram.create_reel_container("https://media.example/x.mp4","news",thumb_offset=0)
            self.assertEqual(post.call_args.args[2]["thumb_offset"], 0)
            instagram.create_reel_container("https://media.example/y.mp4","episode")
            self.assertNotIn("thumb_offset", post.call_args.args[2])
        self.assertEqual([music_mood(s) for s in ("Space battle", "Marriage", "Tribute", "Comedy", "Premiere")],
                         ["adventure", "warm", "reflective", "playful", "cinematic"])

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "Requires Oracle media tools")
    def test_bulletin_opening_frame_shows_source_art_and_music_is_audible(self):
        picture = Image.new("RGB", (640,360), (210,36,45))
        picture.paste((25,42,200), (320,0,640,360))
        (self.root/"bulletin.mp4").write_bytes(b"legacy text-only file")
        with patch("ct_v14_news_media.source_photo", return_value=(picture,{
                "url":"https://art.example/winter.jpg", "origin":"feed_photo", "credit":"Winter Studio"})):
            movie = render_bulletin(self.item, self.root)
        self.assertNotEqual(movie, self.root/"bulletin.mp4")
        streams = json.loads(subprocess.check_output(["ffprobe","-v","error","-show_streams",
                                                       "-of","json",str(movie)]))["streams"]
        self.assertEqual((streams[0]["codec_name"], streams[0]["width"], streams[0]["height"]), ("h264",720,1280))
        self.assertEqual([(s["codec_type"], s["codec_name"]) for s in streams], [("video","h264"),("audio","aac")])
        self.assertEqual(streams[1]["channels"], 2)
        self.assertGreater(float(streams[1]["duration"]), 5)
        frame = subprocess.check_output(["ffmpeg","-v","error","-i",str(movie),"-frames:v","1",
                                         "-f","image2pipe","-c:v","png","-threads","1","pipe:1"])
        with Image.open(BytesIO(frame)) as image:
            np.testing.assert_allclose(image.getpixel((180,430)), (210,36,45), atol=10)
            np.testing.assert_allclose(image.getpixel((540,430)), (25,42,200), atol=10)
        raw = subprocess.check_output(["ffmpeg","-v","error","-ss","2","-i",str(movie),"-t","2",
                                       "-map","0:a:0","-f","f32le","pipe:1"])
        samples = np.frombuffer(raw, dtype="<f4")
        self.assertTrue(0.035 < float(np.sqrt(np.mean(samples*samples))) < 0.60)
        record = json.loads(movie.with_name("media.json").read_text())
        self.assertEqual((record["photo_credit"],record["audio"]), ("Winter Studio","instrumental_only"))
        self.assertEqual(render_bulletin(self.item, self.root), movie)
