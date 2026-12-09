"""Local four-slide animated news editor. No paid API or invented news photos.
Real news requires official same-series visuals; no AI-generated fallback.
"""
import hashlib
import json
import os
from pathlib import Path
import subprocess
from datetime import datetime
from zoneinfo import ZoneInfo
from urllib.parse import urlsplit
from PIL import Image, ImageDraw, ImageOps, ImageEnhance, ImageFilter
from ct_v15_visual import block,faces
from ct_v15_editorial import fit
from ct_v15_auto_scenes import disk_guard
from ct_v15_creative_review import visual_signature,probe

SIZE=(1080,1920)
PALETTES=(("#101e35","#63e6d8"),("#28172f","#ffc27d"),("#182335","#b9caff"),("#162a24","#f9db85"))

from ct_v22_official_visuals import permitted_photos, official_plan, synthetic_item, POSTER

def layout(item,index,photo,credit,work):
    w,h=SIZE
    seed=int(hashlib.sha256(item["source_link"].encode()).hexdigest()[:8],16)
    bg,accent=PALETTES[(seed+index)%len(PALETTES)]
    background=Image.new("RGB",SIZE,bg)
    draw=ImageDraw.Draw(background)
    # Vary editorial composition; preserve actual source image boundaries.
    if photo is not None:
        hero=(w,1080 if index%2==0 else 1020)
        soft=ImageOps.fit(photo,hero).filter(ImageFilter.GaussianBlur(30))
        background.paste(ImageEnhance.Brightness(soft).enhance(.52),(0,0))
        art=ImageOps.contain(photo,hero,Image.Resampling.LANCZOS)
        background.paste(art,((w-art.width)//2,80+(hero[1]-art.height)//2))
    else:
        if not synthetic_item(item):
            from ct_v14_news_photos import SourcePhotoUnavailable
            raise SourcePhotoUnavailable("Official visual required")
        # Synthetic test only.
        for k in range(8):
            x=(seed//(k+1)+k*137+index*173)%w
            y=210+k*94
            draw.line((x,y,x+380,y+330),fill=accent,width=3+k%3)
        draw.rounded_rectangle((85,240,865,820),radius=45,outline=accent,width=5)
        draw.ellipse((360+index*50,360,700+index*50,700),outline=accent,width=7)
    draw.rectangle((0,1130,w,h),fill=bg)
    draw.rectangle((80,1130,300,1138),fill=accent)
    # Mixed-script text is shaped once by RAQM; the entire layer moves, not individual glyphs.
    layer=Image.new("RGBA",SIZE)
    def add(text,x,y,width,height,size,lines,color,serif=False):
        img,_,_=block(text,faces(serif),width,height,size,lines,color=color,min_pts=24)
        layer.alpha_composite(img,(x,y))
        return y+img.height
    label,category=item["motion_label"],item["motion_beat"]
    stamp=datetime.fromisoformat(item["published_at"]).astimezone(ZoneInfo("Asia/Kolkata"))
    title=fit(item["headline"],110)
    if not title:raise ValueError("Missing news headline")
    add("CARTOON TAMILAN",80,270,790,70,36,1,accent)
    add(f"{index+1:02d} / 04",80,1020,760,100,42,1,accent)
    # Only facts supplied by this exact official item, no guessed release dates or plot.
    sections=[
        (category+" செய்தி / "+label,title),
        ("அதிகாரப்பூர்வ அறிவிப்பு",str(item["source"])),
        ("செய்தி வெளியான நேரம்",stamp.strftime("%d %b %Y  %H:%M IST")),
        ("மேலும் தகவல்களுக்கு","CartoonTamilan.in"),
    ]
    if item.get("tamil_script"):
        script = item["tamil_script"]
        sections = [(category+" செய்தி",script["heading"]),
                    ("முக்கிய தகவல்",script["facts"][0]),
                    ("கூடுதல் தகவல்",script["facts"][1]),
                    ("அதிகாரப்பூர்வ மூலம்",script["source"]+" / CartoonTamilan.in")]
    heading,value=sections[index]
    if index and item.get("tamil_script"):
        heading=fit(item["tamil_script"]["title"],65)+" / "+heading
    y=add(heading,80,1150,780,145,36,3,accent)+16
    y=add(value,80,y,780,330,74 if index!=0 else 60,4,"#ffffff",index==0)+22
    footer=credit if photo is not None else "EDITORIAL GRAPHIC"
    if y>1590:raise ValueError("News text exceeds safe area")
    add(fit(footer,68) or "CartoonTamilan.in",80,1600,780,105,32,2,accent)
    back=work/f"back-{index}.jpg"; foreground=work/f"text-{index}.png"
    background.save(back,quality=91)
    layer.save(foreground)
    cover=Image.alpha_composite(background.convert("RGBA"),layer).convert("RGB")
    return back,foreground,cover

def motion_bulletin(item,photos,work,seconds,*,narration_boundaries=None):
    work=Path(work)
    disk_guard(work)
    frames=max(4,round(seconds*24))
    if narration_boundaries is not None:
        if len(narration_boundaries)!=5 or narration_boundaries[0]!=0 or any(b<=a for a,b in zip(narration_boundaries,narration_boundaries[1:])):
            raise ValueError("Invalid narration timeline")
        frames=narration_boundaries[-1]
    clips=[]; provenance=[]
    plan=official_plan(photos) if not synthetic_item(item) or photos else [(None,{})]*4
    for i in range(4):
        disk_guard(work)
        photo,meta=plan[i]
        credit=str(meta.get("credit") or item["source"])
        reference=photo is not None and meta.get("role") not in POSTER
        display_credit=("தொடரின் குறிப்புப் படம் / "+credit) if reference else credit
        back,front,cover=layout(item,i,photo,display_credit,work)
        if i==0:cover.save(work/"cover.jpg",quality=94)
        provenance.append({"kind":"licensed_source_photo" if photo is not None else "synthetic_test_graphic",
            "credit":credit if photo is not None else "",
            "url":urlsplit(meta.get("url",""))._replace(query="",fragment="").geturl(),
            "permission":meta.get("permission",""),"approved_url":meta.get("url",""),
            "role":meta.get("role"),"series_id":meta.get("series_id"),"source_reference":meta.get("source_reference"),
            "editorial_visual_label":"series_reference" if reference else "poster"})
        n=(narration_boundaries[i+1]-narration_boundaries[i] if narration_boundaries is not None else frames*(i+1)//4-frames*i//4)
        clip=work/f"slide-{i}.mp4"
        # gentle camera push + left/right text entrance; always settles inside safe margins.
        x="if(lt(t,0.45),-40*(1-t/0.45),0)" if i%2==0 else "if(lt(t,0.45),40*(1-t/0.45),0)"
        vf=("[0:v]zoompan=z='1+0.06*on/"+str(n)+"':x='iw/2-iw/zoom/2':"
            "y='ih/2-ih/zoom/2':d="+str(n)+":s=1080x1920:fps=24,setsar=1[bg];"
            "[bg][1:v]overlay=x='"+x+"':y=0:eof_action=repeat:format=auto,format=yuv420p[v]")
        subprocess.run(["ffmpeg","-nostdin","-v","error","-y","-i",str(back),"-i",str(front),
            "-filter_complex_threads","1","-filter_complex",vf,"-map","[v]","-frames:v",str(n),
            "-an","-c:v","libx264","-preset","veryfast","-crf","21","-threads","2",str(clip)],
            check=True,timeout=180,capture_output=True)
        clips.append("file '"+clip.name+"'")
    listing=work/"slides.txt";listing.write_text("\n".join(clips)+"\n")
    target=work/"bulletin.mp4"
    mux=["ffmpeg","-nostdin","-v","error","-y","-f","concat","-safe","1","-i",str(listing)]
    if narration_boundaries is not None:
        mux += ["-i",str(work/"narration.wav"),"-stream_loop","-1","-i",str(work/"instrumental.wav"),
                "-filter_complex_threads","1","-filter_complex",
                "[1:a]aresample=48000,aformat=channel_layouts=stereo,highpass=f=75,acompressor=threshold=0.1:ratio=2:attack=12:release=180[voice];[voice]asplit=2[sc][mix];[2:a]aresample=48000,aformat=channel_layouts=stereo,volume=0.15[bed];[bed][sc]sidechaincompress=threshold=0.035:ratio=4:attack=25:release=350[duck];[mix][duck]amix=inputs=2:duration=first:normalize=0,loudnorm=I=-16:TP=-2:LRA=8[a]",
                "-map","0:v:0","-map","[a]"]
    else:
        mux += ["-i",str(work/"instrumental.wav"),"-map","0:v:0","-map","1:a:0","-af","loudnorm=I=-16:TP=-2:LRA=8"]
    mux += ["-c:v","copy","-c:a","aac","-ar","48000","-ac","2","-b:a","128k",
            "-t",str(frames/24),"-movflags","+faststart",str(target)]
    subprocess.run(mux,check=True,timeout=180,capture_output=True)
    info=probe(target)
    video=next(s for s in info["streams"] if s["codec_type"]=="video")
    audio=next(s for s in info["streams"] if s["codec_type"]=="audio")
    if (video["width"],video["height"])!=SIZE or video["codec_name"]!="h264" or audio["codec_name"]!="aac" or abs(float(info["format"]["duration"])-frames/24)>.3:
        raise ValueError("News render failed output validation")
    return provenance
