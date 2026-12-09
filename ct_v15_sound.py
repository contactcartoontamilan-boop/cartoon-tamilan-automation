"""Original, offline mood music and bounded-memory sound effects for V15.
No recordings, third-party songs, network or paid inference.
"""
import math
from pathlib import Path
import random
import struct
import subprocess
import wave

PROFILES = {
    "action": (104, (45, 41, 43, 40), (0,3,7), .8),
    "fantasy": (76, (45, 48, 41, 43), (0,3,7), .35),
    "romance": (68, (48, 43, 45, 41), (0,4,7), .12),
    "horror": (54, (45, 42, 40, 43), (0,3,6), .3),
    "science": (92, (45, 48, 43, 40), (0,3,7), .45),
    "comedy": (112, (48, 53, 55, 48), (0,4,7), .25),
    "news": (96, (48, 45, 41, 43), (0,4,7), .3),
}
def hz(note):
    return 440 * 2 ** ((note-69)/12)

def pcm(path, rate):
    w = wave.open(str(path),"wb")
    w.setparams((1,2,rate,0,"NONE","not compressed"))
    return w

def original_bed(music_path, effects_path, boundaries, cues, mood, rate=24000, *, style="tamil", seed=""):
    frames = round(boundaries[-1]*rate/24)
    if not 0 < frames <= rate*7200 or len(boundaries)!=len(cues)+1:
        raise ValueError("Invalid or oversized sound timeline")
    # Select a new musical texture from actual cue wording, not an invented plot.
    def cue_mood(cue):
        text=cue.casefold()
        for name,words in (
            ("horror",("பேய்","திகில்","பயங்கர","horror","terrified")),
            ("romance",("காதல்","இதயம்","love","romance")),
            ("action",("போர்","சண்டை","வாள்","தாக்கு","fight","battle","attack")),
            ("science",("விண்கலம்","ரோபோ","robot","cyber")),
            ("comedy",("சிரித்த","நகைச்சுவை","laughed","comedy")),
            ("fantasy",("மந்திர","மாய","magic","dragon")),
        ):
            if any(word in text for word in words):return name
        return mood
    mood_sequence=[cue_mood(cue) for cue in cues]
    # Avoid jarring one-line music changes. Require a sustained mood or keep the
    # preceding track, except the first cue's known series mood.
    for i in range(1,len(mood_sequence)):
        if i+1<len(mood_sequence) and mood_sequence[i]!=mood_sequence[i-1] and mood_sequence[i]!=mood_sequence[i+1]:
            mood_sequence[i]=mood_sequence[i-1]
    def build_loop(mood):
        bpm, roots, intervals, percussion = PROFILES.get(mood,PROFILES["fantasy"])
        beat=60/bpm
        loop_frames=round(rate*beat*16)
        loop=Path(music_path).with_name("original-loop-"+mood+".wav")
        frequencies=[([hz(n+k) for k in intervals],hz(n-12)) for n in roots]
        with pcm(loop,rate) as w:
            data=bytearray()
            for i in range(loop_frames):
                t=i/rate
                pos=t/beat
                root=min(3,int(pos//4))
                chord,bass=frequencies[root]
                note=chord[int(pos*2)%3]*2
                p=pos%1
                envelope=min(1,p/.07)*math.exp(-4*p)
                chord_edge=min(1,(pos%4)/.15,(4-pos%4)/.15)
                pad=sum(math.sin(2*math.pi*f*t)+.13*math.sin(4*math.pi*f*t) for f in chord)/3
                lead=math.sin(2*math.pi*note*t)*envelope
                low=math.sin(2*math.pi*bass*t)*envelope
                drum=math.sin(2*math.pi*58*t)*math.exp(-15*p)
                fade=min(1,i/(rate*.12),(loop_frames-1-i)/(rate*.12))
                # Original rhythmic textures, not borrowed film melodies.
                if style in ("tamil","indian"):
                    sub=(pos*2)%1
                    accent=(1.0 if int(pos*2)%8 in (0,3,4,7) else .35)
                    pluck=math.sin(2*math.pi*note*t)+.22*math.sin(6*math.pi*note*t)
                    hand=math.sin(2*math.pi*105*t+1.6*math.sin(2*math.pi*62*t))
                    v=fade*(.038*pad*chord_edge+.014*pluck*envelope+.028*low+
                        .018*percussion*accent*hand*math.exp(-13*sub)+.016*percussion*drum)
                elif style=="hollywood":
                    swell=(.5+.5*math.sin(math.pi*(pos%4)/4))
                    v=fade*(.052*pad*chord_edge*swell+.015*lead+.036*low+.035*percussion*drum)
                else:
                    v=fade*(.045*pad*chord_edge+.022*lead+.027*low+.025*percussion*drum)
                data.extend(struct.pack("<h",int(max(-.9,min(.9,v))*32767)))
                if len(data)>=65536:
                    w.writeframesraw(data);data.clear()
            if data:w.writeframesraw(data)

        return loop
    loops={name:build_loop(name) for name in sorted(set(mood_sequence))}
    # Mix the original loops at cue-aligned boundaries with smooth crossfades.
    # Bounded chunks and looping PCM avoid full-episode memory allocation.
    from array import array
    samples={}
    for name,path in loops.items():
        with wave.open(str(path),"rb") as src:
            data=array("h");data.frombytes(src.readframes(src.getnframes()))
            samples[name]=data
    def blend(a,b,weight):return int(a*(1-weight)+b*weight)
    cursor=0
    transition=max(1,round(rate*.5))
    with pcm(music_path,rate) as out:
        for i,name in enumerate(mood_sequence):
            end=round(boundaries[i+1]*rate/24)
            previous=mood_sequence[max(0,i-1)]
            current=samples[name];old=samples[previous]
            offset=cursor
            while cursor<end:
                n=min(4096,end-cursor);chunk=array("h")
                for j in range(n):
                    t=cursor+j
                    value=current[t%len(current)]
                    if name!=previous and t-offset<transition:
                        value=blend(old[t%len(old)],value,(t-offset)/transition)
                    fade=min(1,t/max(1,rate//4),(frames-t)/max(1,rate//2))
                    chunk.append(int(value*fade))
                out.writeframesraw(chunk.tobytes());cursor+=n
    for path in loops.values():path.unlink()
    rng=random.Random(7821)
    def silence(w,n):
        while n>0:
            count=min(n,rate)
            w.writeframesraw(bytes(count*2));n-=count
    with pcm(effects_path,rate) as w:
        cursor=0
        for i,b in enumerate(boundaries[1:-1],1):
            start=round(b*rate/24)
            if start<cursor or start>=frames:continue
            silence(w,start-cursor)
            cue=cues[i].lower()
            action=any(x in cue for x in ("போர்","சண்டை","வாள்","attack","fight"))
            magic=any(x in cue for x in ("மாய","சக்தி","magic","power"))
            count=min(round(rate*.35),frames-start)
            effect=bytearray()
            for j in range(count):
                phase=j/max(1,count)
                env=math.sin(math.pi*phase)**2
                t=j/rate
                f=75 if action else 540 if magic else 160
                v=env*(.06*math.sin(2*math.pi*f*t)+.018*rng.uniform(-1,1))
                effect.extend(struct.pack("<h",int(v*32767)))
            w.writeframesraw(effect);cursor=start+count
        silence(w,frames-cursor)
    from ct_v15_music_library import select_track
    import json
    # Use a separate candidate, so a failed library decode never corrupts the original.
    candidate=Path(music_path).with_name("licensed-candidate.wav")
    proof=select_track(mood,style,frames/rate,candidate,seed) if len(set(mood_sequence))==1 else None
    if proof:
        candidate.replace(music_path)
    else:
        candidate.unlink(missing_ok=True)
    Path(music_path).with_name("music-provenance.json").write_text(json.dumps(proof or {"kind":"original_synthesis","mood":mood,"style":style,"cue_moods":mood_sequence,"music_changes":sum(a!=b for a,b in zip(mood_sequence,mood_sequence[1:]))},ensure_ascii=False))
    return mood
