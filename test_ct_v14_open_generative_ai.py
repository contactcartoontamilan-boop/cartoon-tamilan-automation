"""Regression checks for episode-specific Studio imports and local generation."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image, UnidentifiedImageError, features

from ct_v14_hourly_media import _episode_reel
from ct_v14_open_generative_ai import (episode_scenes, generate_local_scene,
                                      import_scenes, scene_brief)


class StudioScenesTests(unittest.TestCase):
    url = "https://cartoontamilan.in/chapter/கதை-1/"
    cues = ["அவள் கதவைத் திறந்தாள்.", "ஒரு கடிதம் தரையில் கிடந்தது."]

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.library = self.folder / "library"
        self.image = self.folder / "still.png"
        Image.new("RGB", (512, 512), "darkgreen").save(self.image)
        self.brief = scene_brief(self.url, self.cues)

    def test_import_binds_cues_to_one_chapter_and_preserves_last_good_batch(self):
        import_scenes(self.brief, [self.image], library=self.library)
        before = episode_scenes(self.url, self.cues, library=self.library)
        self.assertTrue(before[1].is_file())
        self.assertEqual(episode_scenes(self.brief["chapter"], self.cues, library=self.library), before)
        self.assertFalse(episode_scenes(self.url.replace("-1/", "-2/"), self.cues, library=self.library))
        self.assertFalse(episode_scenes(self.url, ["edited"], library=self.library))
        bad = self.folder / "bad.png"
        bad.write_bytes(b"invalid image")
        with self.assertRaises(UnidentifiedImageError):
            import_scenes(self.brief, [self.image, bad], library=self.library)
        with self.assertRaisesRegex(ValueError, "repeats"):
            import_scenes(self.brief, [self.image, self.image], library=self.library)
        self.assertEqual(episode_scenes(self.url, self.cues, library=self.library), before)

    def test_local_engine_checks_fresh_output_and_preserves_previous_image_on_failure(self):
        model = self.folder / "model.safetensors"
        model.touch()
        with patch("ct_v14_open_generative_ai._local_engine", return_value=("/local/sd-cli", model)):
            with patch("ct_v14_open_generative_ai.subprocess.run") as run:
                with self.assertRaises(FileNotFoundError):
                    generate_local_scene("source scene", self.image, seed=27)
                args = run.call_args.args[0]
                self.assertEqual(args[args.index("--seed")+1], "27")
                self.assertEqual(args[args.index("-p")+1], "source scene")
            self.assertTrue(self.image.is_file())
            def output(args, **kwargs):
                Image.new("RGB", (512, 896), "steelblue").save(args[args.index("-o")+1])
            with patch("ct_v14_open_generative_ai.subprocess.run", side_effect=output):
                self.assertEqual(generate_local_scene("scene", self.image, seed=1), self.image)
            with Image.open(self.image) as loaded:
                self.assertEqual(loaded.size, (512, 896))

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe") and features.check("raqm"),
                         "Requires FFmpeg, ffprobe and Tamil text shaping")
    def test_real_mp4_keeps_motion_and_uses_only_the_narration_track(self):
        from poster_generator import find_font
        try:
            find_font()
        except RuntimeError:
            self.skipTest("Tamil fonts unavailable")
        clip = self.folder / "motion.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=192x128:r=24",
                        "-f", "lavfi", "-i", "sine=frequency=1500", "-t", "1",
                        "-c:v", "libx264", "-c:a", "aac", str(clip)], check=True)
        import_scenes(self.brief, [clip], library=self.library)
        scenes = episode_scenes(self.url, self.cues, library=self.library)
        story = {"title": "கதை", "parent_title": "கதை", "episode_number": 1}
        for i, spoken in enumerate(["கதை. எபிசோடு 1.", self.cues[0]], 1):
            voice = self.folder / f"voice_{i:02d}.wav"
            voice.with_suffix(".txt").write_text(spoken, encoding="utf-8")
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=330",
                            "-t", "1", "-ar", "22050", str(voice)], check=True)
        with patch.dict(os.environ, CT_V14_LOCAL_VOICE_ENABLED="true", CT_V14_REEL_VOICE="recorded"):
            movie = _episode_reel(story, self.image, self.folder / "rendered", 5, self.folder,
                                  narration_text=self.cues[0], is_full_episode=True,
                                  output_size=(640, 480), studio_scenes=scenes)
        facts = json.loads(subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type:format=duration",
             "-of", "json", str(movie)]))
        self.assertEqual([s["codec_type"] for s in facts["streams"]], ["video", "audio"])
        self.assertAlmostEqual(float(facts["format"]["duration"]), 5, delta=.15)
        def frame_at(when):
            return subprocess.check_output(["ffmpeg", "-v", "error", "-ss", when, "-i", str(movie),
                                           "-frames:v", "1", "-vf", "crop=200:96:0:12",
                                           "-f", "rawvideo", "-pix_fmt", "rgb24", "-"])
        self.assertNotEqual(frame_at("2.6"), frame_at("3.1"))
        from array import array
        samples = array("h", subprocess.check_output(
            ["ffmpeg", "-v", "error", "-ss", "2.65", "-t", "0.4", "-i", str(movie),
             "-map", "0:a:0", "-ar", "8000", "-ac", "1", "-f", "s16le", "-"]))
        ascending = sum(a < 0 <= b for a, b in zip(samples, samples[1:]))
        self.assertAlmostEqual(ascending * 8000 / len(samples), 330, delta=10)
