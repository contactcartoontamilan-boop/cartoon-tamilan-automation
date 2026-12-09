"""Compose a short instrumental bed for an animation news headline, locally."""
import hashlib
import math
import re
import wave

import numpy as np


def music_mood(headline):
    title = headline.casefold()
    for mood, words in (
        ("reflective", r"\b(tribute|memorial|death|dies|died|obituary)\b|passes away|追悼|逝世"),
        ("warm", r"romance|marriage|bride|gentle|slice.of.life|blush|love|fairy homes|恋愛|戀愛|恋爱"),
        ("playful", r"comedy|chopper|comedic|sneak peek|chhota bheem|お笑い|喜剧"),
        ("adventure", r"battle|sword|galaxy|space|touken|knight|warrior|spy|vanguard|龙|龍|対戦|战斗"),
    ):
        if re.search(words, title):
            return mood
    return "cinematic"


def make_music(item, path):
    mood = music_mood(item["headline"])
    from ct_v15_music_library import family
    style = family(item["headline"]+" "+item.get("source",""))
    bpm, tonic, minor = {"reflective": (68, 55, True), "warm": (82, 55, False),
                         "playful": (108, 60, False), "adventure": (106, 53, True),
                         "cinematic": (94, 55, False)}[mood]
    seed = hashlib.sha256(item["source_link"].encode()).digest()
    tonic += seed[0] % 4
    beat = 60 / bpm
    seconds_to_read = min(27, max(13, 6 + len(item["headline"]) / 9))
    bars = math.ceil(seconds_to_read / (beat*4))
    duration, rate = bars*4*beat + 0.8, 24000
    mix = np.zeros((round(duration*rate), 2), dtype=np.float32)

    def note(pitch, start, length, gain, pan, sustained=False):
        pos = round(start*rate)
        count = min(round(length*rate), len(mix) - pos)
        t = np.arange(count) / rate
        phase = 2*np.pi * (440 * 2**((pitch-69)/12)) * t
        attack = 0.18 if sustained else 0.011
        env = np.minimum(1, t/attack) * np.minimum(1, (count/rate-t)/min(length/2, 0.28))
        tone = np.sin(phase) + 0.23*np.sin(2*phase) + 0.075*np.sin(3*phase)
        if not sustained:
            env *= np.exp(-2.7*t/length)
        sound = gain * env * tone
        mix[pos:pos+count, 0] += sound*math.sqrt(1-pan)
        mix[pos:pos+count, 1] += sound*math.sqrt(pan)

    chords = ([(0,3,7), (-4,0,3), (3,7,10), (-2,2,5)] if minor else
              [(0,4,7), (-3,0,4), (-5,0,4), (-7,-3,0)])
    pattern = (0, 2, 1, 2) if seed[1] % 2 else (0, 1, 2, 1)
    for bar in range(bars):
        chord = chords[bar % len(chords)]
        start = bar*4*beat
        for i, step in enumerate(chord):
            note(tonic+step, start, 3.95*beat, 0.095, (0.27,0.5,0.73)[i], True)
        for i in range(4 if mood != "reflective" else 2):
            when = start + i*beat*(2 if mood == "reflective" else 1)
            note(tonic+12+chord[pattern[(i+bar)%4]], when, beat*1.4, 0.13, 0.58)
            if mood in ("playful", "adventure") and i%2:
                note(tonic+12+chord[1], when+beat/2, beat*0.58, 0.065, 0.32)
        note(tonic+chord[0]-12, start, beat*2.8, 0.19, 0.5)
        if mood != "reflective" and style in ("tamil","indian","hollywood"):
            # Original percussion accents; no samples or existing melodies.
            offsets=(0,1.5,2,3.5) if style in ("tamil","indian") else (0,2.5)
            for j,offset in enumerate(offsets):
                pos=round((start+offset*beat)*rate)
                count=min(round(rate*.18),len(mix)-pos)
                if count<=0:continue
                tt=np.arange(count)/rate
                f=95 if j%2 else 58
                hit=.075*np.sin(2*np.pi*f*tt+1.1*np.sin(2*np.pi*43*tt))*np.exp(-24*tt)
                hit*=np.minimum(1,tt/.008)
                mix[pos:pos+count]+=hit[:,None]
    t = np.arange(len(mix))/rate
    mix *= (np.minimum(1,t/0.45)*np.minimum(1,(duration-t)/1.15))[:,None]
    mix *= 0.61 / max(0.01,float(np.abs(mix).max()))
    with wave.open(str(path), "wb") as wav:
        wav.setparams((2,2,rate,0,"NONE","not compressed"))
        wav.writeframes((mix * 32767).astype("<i2").tobytes())
    return mood, duration
