"""V15 opt-in artwork-first editorial graphics. Requires Pillow RAQM + fontconfig.
Rejects missing glyphs instead of publishing tofu boxes. No upload side effects.
"""
from functools import lru_cache
import hashlib
from pathlib import Path
import re
import subprocess
import unicodedata

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageOps
from poster_generator import find_font, latin_font, font_at, require_tamil_shaping
from ct_v15_editorial import clean

THEMES = {
    "action": ("#130e18", "#ffb45e", True),
    "romance": ("#25152c", "#ffc9dd", True),
    "fantasy": ("#11192a", "#e5c47c", True),
    "horror": ("#170f19", "#f58d8d", True),
    "comedy": ("#102c3a", "#ffe47b", False),
    "science": ("#091d31", "#83e6ff", False),
    "news": ("#101e2b", "#9be6df", False),
}
def theme_for(text, hint=""):
    value = (hint + " " + text).casefold()
    for key, pattern in (
        ("romance", r"romance|love|காதல்|காதலும்|இதய"),
        ("horror", r"horror|ghost|பேய்|திகில்"),
        ("comedy", r"comedy|funny|நகைச்சுவை"),
        ("science", r"virtual|cyber|science fiction|sci.fi|விர்ச்சுவல்"),
        ("action", r"action|battle|warrior|சண்டை|போர்|வீர"),
        ("fantasy", r"fantasy|magic|dragon|மந்திர|மாய"),
    ):
        if re.search(pattern, value):
            return key
    return "news" if hint == "news" else "fantasy"

@lru_cache(maxsize=64)
def charset(path):
    result = subprocess.run(["fc-query", "-i", "0", "--format=%{charset}", path],
                            capture_output=True, text=True, check=True, timeout=8)
    spans = []
    for piece in result.stdout.split():
        start, _, end = piece.partition("-")
        spans.append((int(start,16), int(end or start,16)))
    if not spans:
        raise ValueError("Unable to verify font glyph coverage")
    return spans

def covers(path, char):
    if char.isspace() or char in "\u200c\u200d":
        return True
    return any(lo <= ord(char) <= hi for lo, hi in charset(path))

def faces(serif):
    tamil = Path(find_font())
    latin = Path(latin_font())
    candidates = []
    if serif:
        candidates += ["/usr/share/fonts/truetype/noto/NotoSerifTamil-Bold.ttf",
                       "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf"]
    candidates += [str(tamil.with_name("NotoSansTamil-Bold.ttf")),
                   str(latin.with_name("DejaVuSans-Bold.ttf")),
                   str(tamil), str(latin),
                   "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Bold.ttf",
                   "/usr/share/fonts/truetype/noto/NotoSansBengali-Bold.ttf",
                   "/usr/share/fonts/truetype/noto/NotoSansBengali-Regular.ttf",
                   "/usr/share/fonts/truetype/noto/NotoSansTelugu-Regular.ttf",
                   "/usr/share/fonts/truetype/noto/NotoSansKannada-Regular.ttf",
                   "/usr/share/fonts/truetype/noto/NotoSansMalayalam-Regular.ttf",
                   "/usr/share/fonts/truetype/noto/NotoSansGujarati-Regular.ttf",
                   "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
                   "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
                   "/usr/share/fonts/truetype/noto/NotoSansSymbols2-Regular.ttf"]
    return list(dict.fromkeys(p for p in candidates if Path(p).is_file()))

def display(value):
    # Remove invisible layout controls via clean; use plain ASCII separators.
    return clean(value).replace("·", " / ").replace("•", " / ").replace("→", " - ")

@lru_cache(maxsize=128)
def cached_font(path, pts):
    return font_at(path, pts)

@lru_cache(maxsize=256)
def fallback_face(char):
    result=subprocess.run(["fc-match","-f","%{file}\\n",":charset=%x"%ord(char)],
                          capture_output=True,text=True,check=True,timeout=8)
    path=result.stdout.strip().splitlines()[0] if result.stdout.strip() else ""
    if path and Path(path).is_file() and covers(path,char):
        return path
    return None

def font_runs(text, paths, pts):
    # Retain adjacent Tamil characters in a single RAQM run to preserve shaping.
    runs = []
    for char in text:
        if char in "\u200c\u200d" and runs:
            path = runs[-1][0]
        else:
            path = next((p for p in paths if covers(p,char)), None) or fallback_face(char)
        if path is None:
            raise ValueError("Missing glyph U+%04X; hold for editorial review" % ord(char))
        if runs and runs[-1][0] == path:
            runs[-1] = (path, runs[-1][1]+char)
        else:
            runs.append((path,char))
    return [(cached_font(path,pts), value) for path,value in runs]

def line_width(text, paths, pts):
    return sum(f.getlength(v) for f,v in font_runs(text,paths,pts))

def block(value, paths, max_width, max_height, start, max_lines, *, color="white", min_pts=22):
    value = display(value)
    if not value:
        raise ValueError("Empty artwork headline")
    # Split CJK tokens at ideographs without splitting Tamil words.
    words = re.findall(r"[\u3000-\u30ff\u3400-\u9fff]|[^\s\u3000-\u30ff\u3400-\u9fff]+|\s+", value)
    for pts in range(start, min_pts-1, -2):
        lines, current = [], ""
        for word in words:
            if current and line_width((current+word).rstrip(), paths,pts)>max_width:
                lines.append(current.rstrip())
                current = word.lstrip()
            else:
                current += word if current else word.lstrip()
        if current.strip():
            lines.append(current.rstrip())
        if not lines or len(lines)>max_lines or any(line_width(s,paths,pts)>max_width for s in lines):
            continue
        runs = [font_runs(s,paths,pts) for s in lines]
        asc = max(f.getmetrics()[0] for row in runs for f,v in row)
        desc = max(f.getmetrics()[1] for row in runs for f,v in row)
        stride = asc+desc+max(3,pts//9)
        if len(lines)*stride>max_height:
            continue
        layer=Image.new("RGBA",(max_width+8,len(lines)*stride+8))
        draw=ImageDraw.Draw(layer)
        for i,row in enumerate(runs):
            x=4
            for font,text in row:
                draw.text((x,4+i*stride+asc),text,font=font,anchor="ls",fill=color,
                          stroke_width=1,stroke_fill="#10131c")
                x+=font.getlength(text)
        bbox=layer.getbbox()
        if bbox and bbox[2] < layer.width and bbox[3] < layer.height:
            return layer.crop(bbox), pts, len(lines)
    raise ValueError("Text cannot fit safe area; use shorter source-grounded headline")

def cover_title_band(art):
    """Conservative detection of an already-lettered, dark lower-third banner.
    This is an image heuristic, not OCR or semantic proof.
    """
    grey=art.convert("L").resize((256,144))
    if art.width/art.height<1.3:return False
    for y in range(78,123,2):
        slab=grey.crop((12,y,244,min(144,y+14)))
        hist=slab.histogram()
        count=slab.width*slab.height
        dark=sum(hist[:74])/count
        bright=sum(hist[190:])/count
        above=grey.crop((12,max(0,y-20),244,y))
        prior=sum(above.histogram()[:74])/(above.width*above.height)
        if dark>.52 and .025<bright<.32 and dark-prior>.16:
            return True
    return False

def display_story_title(art,title):
    # Retain the embedded series title and show just the actual episode label
    # for a strongly detected pre-lettered wide cover.
    m=re.search(r"(?:எபிசோடு|எபிசோட்|அத்தியாயம்|Episode)\s*[:#]?\s*\d+",title,re.I)
    if m and cover_title_band(art):
        return m.group(0),True
    return title,False

def render_artwork(source, title, target, size, *, hint="", label="ORIGINAL TAMIL STORY",
                   footer="CartoonTamilan.in", focus=(.5,.42), seed="", news=False):
    require_tamil_shaping()
    w,h=size
    if w<600 or h<600:
        raise ValueError("Canvas too small")
    if isinstance(source, Image.Image):
        art=source.convert("RGB")
    else:
        with Image.open(source) as opened:
            art=ImageOps.exif_transpose(opened).convert("RGB")
    key=theme_for(title, hint)
    original_title=title
    title,prelettered=display_story_title(art,title) if not news else (title,False)
    ink,accent,serif=THEMES[key]
    paths=faces(serif)
    compact=h<w
    tall=h>w*1.6
    side=round(w*.065)
    right=round(w*(.82 if tall else .935))
    width=right-side
    # Two genuinely distinct composition families: cinematic lower-third,
    # or editorial split with clean asymmetric accent.
    variant="cinematic" if key in {"action","fantasy","horror","romance"} else "editorial"
    hero_h=round(h*(.65 if tall else .70 if not compact else .88))
    base=ImageOps.fit(art,(w,h),centering=focus).filter(ImageFilter.GaussianBlur(max(12,w//30)))
    base=ImageEnhance.Brightness(base).enhance(.37).convert("RGBA")
    if compact:
        hero_h=h
    # Contain foreground: protect existing faces, no blind crop.
    sharp=ImageOps.contain(art,(w,hero_h),Image.Resampling.LANCZOS)
    top=max(0,round((hero_h-sharp.height)*.17))
    base.paste(sharp,((w-sharp.width)//2,top))
    panel_top=round(h*(.56 if prelettered and not compact else .48 if compact else .56 if tall else .59))
    fade=Image.new("RGBA",(w,h))
    d=ImageDraw.Draw(fade)
    rgb=tuple(bytes.fromhex(ink.lstrip("#")))
    for y in range(panel_top,h):
        t=(y-panel_top)/max(1,h-panel_top)
        opacity=round(255*min(1,t*(1.7 if variant=="editorial" else 1.35)))
        d.line((0,y,w,y),fill=(*rgb,opacity))
    base=Image.alpha_composite(base,fade)
    bottom=round(h*(.81 if tall else .92))
    gap=max(8,round(h*.012))
    footer_img,_,_=block(footer,faces(False),width,round(h*.08),max(24,round(min(w,h)*.033)),2,color=accent,min_pts=20)
    headline_img,pts,rows=block(title,paths,width,round(h*(.24 if tall else .23)),
                                max(32,round(min(w,h)*.078)),4,color="white",min_pts=24)
    badge,_,_=block(label,faces(False),width,round(h*.08),max(24,round(min(w,h)*.035)),2,color=accent,min_pts=20)
    total=badge.height+headline_img.height+footer_img.height+gap*3
    y=bottom-total
    if y<round(h*.35):
        raise ValueError("Editorial copy encroaches on artwork")
    # Compact localized shading only under the text, never a fixed empty card.
    shade=Image.new("RGBA",(w,h))
    sd=ImageDraw.Draw(shade)
    sd.rounded_rectangle((side-14,y-12,right+10,bottom+8),radius=16,
                         fill=(*rgb,112 if variant=="cinematic" else 186))
    base=Image.alpha_composite(base,shade)
    draw=ImageDraw.Draw(base)
    if variant=="cinematic":
        draw.rectangle((side,y,side+round(width*.13),y+4),fill=accent)
    else:
        draw.rectangle((side-9,y,side-5,bottom),fill=accent)
    y+=gap
    for image in (badge,headline_img,footer_img):
        base.alpha_composite(image,(side,y))
        y+=image.height+gap
    path=Path(target)
    path.parent.mkdir(parents=True,exist_ok=True)
    base.convert("RGB").save(path,"JPEG",quality=94,subsampling=0)
    return {"file":str(path),"size":[w,h],"title_lines":rows,"title_font_size":pts,
            "prelettered_cover_heuristic":prelettered,"source_title":original_title,
            "style":key,"layout":variant,"art_source":str(source) if not isinstance(source,Image.Image) else "in_memory",
            "glyph_coverage_checked":True,"artwork_contained_without_face_crop":True,
            "source_text_free_not_automatically_verified":True,
            "requires_visual_and_rights_review":True}


# Story-design candidate: use complete source identity, not the 85-char
# legacy headline. Keep the existing renderer for other call sites.
STORY_DESIGNS=("cinema","romance","action","fantasy","mystery","scifi","comic","episode","spotlight","premiere")
def render_story_design(source,story,target,size,kind,design):
    from ct_v14_episode_cards import episode_labels
    from ct_v15_editorial import identity
    require_tamil_shaping()
    w,h=size
    if not 0<=design<10:raise ValueError("Unknown design")
    series,badge=episode_labels(story)
    series,chapter,number=identity(series,story.get("title"),story.get("episode_number"))
    if not number:
        m=re.search(r"\d+",badge)
        number=m.group(0) if m else ""
    short=series.split(":",1)[0].strip() or series
    if short.endswith(("…","...")):raise ValueError("Truncated source series")
    name=STORY_DESIGNS[design]
    ink,accent,_=THEMES[theme_for(series)]
    paths=faces(False)
    with Image.open(source) as raw:art=ImageOps.exif_transpose(raw).convert("RGB")
    if min(art.size)<320:raise ValueError("Low resolution source")
    # Full source image is retained; no blind face cropping or fictitious scenes.
    m=max(24,round(min(w,h)*.045))
    tall=h/w>1.55
    safe_top=round(h*.085) if tall else m
    safe_bottom=round(h*.80) if tall else h-m
    safe_right=round(w*.83) if tall else w-m
    # Ten design geometries with independent hierarchy and framing.
    # On vertical formats avoid narrow side columns with long Tamil titles.
    side=w>=h and design in (1,2,4,5,8,9)
    above=design in (2,3,6,7,9)
    if side:
        split=round(w*(.47 if design in (1,4,8) else .53))
        if design in (1,4,8):
            ar=(0,0,split,h);tr=(split+m,safe_top,safe_right,safe_bottom)
        else:
            ar=(split,0,w,h);tr=(m,safe_top,split-m,safe_bottom)
    else:
        available=safe_bottom-safe_top
        natural=round(w*art.height/art.width)
        ah=max(130,min(natural,round(available*(.46+(.035*(design%4))))))
        # Image meets copy directly; no large blurred gap between them.
        if above:
            ar=(0,safe_bottom-ah,w,safe_bottom)
            tr=(m,safe_top,safe_right,safe_bottom-ah-m)
        else:
            ar=(0,safe_top,w,safe_top+ah)
            tr=(m,safe_top+ah+m,safe_right,safe_bottom)
    ax,ay,bx,by=ar
    hero=ImageOps.contain(art,(bx-ax,by-ay),Image.Resampling.LANCZOS)
    hx=ax+(bx-ax-hero.width)//2;hy=ay+(by-ay-hero.height)//2
    bg=Image.new("RGBA",(w,h),ink)
    # Sharp artwork foreground, with small edge-matched ambient background.
    ambient=ImageOps.fit(art,(bx-ax,by-ay)).filter(ImageFilter.GaussianBlur(max(8,w//45)))
    ambient=ImageEnhance.Brightness(ambient).enhance(.35)
    bg.paste(ambient,(ax,ay));bg.paste(hero,(hx,hy))
    d=ImageDraw.Draw(bg)
    if design in (2,5,6,9):
        d.rectangle((ax,ay,bx-1,by-1),outline=accent,width=max(3,m//10))
    elif design in (1,4,8):
        d.line((ax,by-2,bx-1,by-2),fill=accent,width=max(3,m//7))
    x,y,x2,y2=tr;tw=x2-x;th=y2-y
    if tw<210 or th<130:raise ValueError("Insufficient text area")
    cta="LINK IN BIO" if kind.startswith("instagram") else "CartoonTamilan.in"
    if kind=="youtube_thumbnail":cta="FULL EPISODE"
    small=max(20,round(min(w,h)*.032))
    def layer(s,frac,pts,lines,color,minp=18):
        return block(s,paths,tw,max(24,round(th*frac)),pts,lines,color=color,min_pts=minp)[0]
    brand=layer("CARTOON TAMILAN",.15,small,1,accent)
    ep=layer("EPISODE "+number if number else badge,.19,small+8,1,accent)
    main=layer(short,.42,max(32,round(min(w,h)*.085)),3,"white",24)
    foot=layer(cta,.16,small,2,"white")
    extra=None
    if chapter and chapter!=short and not chapter.endswith(("…","...")):
        try:extra=layer(chapter,.25,small+6,3,"white",22)
        except ValueError:pass
    layers=[brand,ep,main,foot] if design in (0,3,6,9) else [brand,main,ep,foot]
    if extra is not None:layers.insert(-1,extra)
    gap=max(6,m//5)
    def height():return sum(z.height for z in layers)+gap*(len(layers)-1)
    if height()>th and extra is not None:
        layers=[z for z in layers if z is not extra];extra=None
    if height()>th:raise ValueError("Text exceeds safe area")
    # Distinct alignment and hierarchy; no truncation, no overlapping layers.
    boxes=[]
    for z in layers:
        xx=x if design not in (3,6,8) else x+(tw-z.width)//2
        if xx<x or xx+z.width>x2 or y+z.height>y2:raise ValueError("Unsafe typography")
        bg.alpha_composite(z,(xx,y));boxes.append([xx,y,xx+z.width,y+z.height]);y+=z.height+gap
    p=Path(target);p.parent.mkdir(parents=True,exist_ok=True)
    bg.convert("RGB").save(p,"JPEG",quality=94,subsampling=0)
    with Image.open(p) as im:
        if im.size!=(w,h):raise ValueError("Wrong dimensions")
        im.verify()
    return {"file":str(p),"size":[w,h],"design":name,"series":series,"display_series":short,
            "chapter":chapter,"chapter_shown":extra is not None,"episode":number,
            "artwork_bbox":[hx,hy,hx+hero.width,hy+hero.height],"text_boxes":boxes,
            "art_source":str(source),"original_art_reused":True,
            "episode_specific_art_verified":False,"visual_quality_approved":False,"published":False}

def render_story_pack(source,story,outdir,variants=None):
    from ctos.creative import SIZES,clean_source
    import json
    source=clean_source(source);out=Path(outdir);out.mkdir(parents=True,exist_ok=True)
    seed=hashlib.sha256(story["link"].encode()).digest()[0]
    assets={}
    for kind in variants or SIZES:
        design=(seed+list(SIZES).index(kind))%10
        assets[kind]=render_story_design(source,story,out/(kind+".jpg"),SIZES[kind],kind,design)
    result={"assets":assets,"art_source":str(source),"art_provenance_needs_review":True,
            "original_model_generated":False,"genre_hint":"source_title"}
    (out/"render_manifest.json").write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
    return result

if __name__=="__main__":
    import argparse
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--art",required=True)
    p.add_argument("--out",required=True)
    p.add_argument("--title",required=True)
    p.add_argument("--hint",default="fantasy")
    args=p.parse_args()
    out=Path(args.out)
    if out.exists():
        raise SystemExit("Choose a new preview directory")
    out.mkdir(parents=True)
    for name,size in (("feed",(1080,1350)),("reel",(1080,1920)),("thumbnail",(1280,720))):
        print(render_artwork(args.art,args.title,out/(name+".jpg"),size,hint=args.hint))
    print("VISUAL PREVIEW COMPLETE; human review still required")
