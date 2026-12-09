"""Deterministic tests of actual soundtrack output; not subjective listening."""
import json,sys,tempfile,wave
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from ct_v15_sound import original_bed
with tempfile.TemporaryDirectory() as d:
    p=Path(d)
    with patch("ct_v15_music_library.select_track",return_value=None):
        original_bed(p/"music.wav",p/"effects.wav",[0,48,96,144,192],
                     ["காதல்","காதல்","போர்","சண்டை"],"fantasy",rate=2400)
    report=json.loads((p/"music-provenance.json").read_text())
    assert report["cue_moods"]==["romance","romance","action","action"]
    assert report["music_changes"]==1
    with wave.open(str(p/"music.wav")) as audio:
        assert audio.getnframes()==19200 and audio.getframerate()==2400
        assert any(audio.readframes(9600))
        assert any(audio.readframes(9600))
    with wave.open(str(p/"effects.wav")) as audio:
        assert audio.getnframes()==19200
print("SCENE_SOUNDTRACK_OUTPUT_PASS")
