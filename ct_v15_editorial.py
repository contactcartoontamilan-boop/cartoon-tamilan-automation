"""V15 editorial copy: source-grounded titles, descriptions, and search tags.
No network, model, publishing, or filesystem side effects.
"""
import re
import unicodedata
from html import unescape

EP = re.compile(r"(?:எபிசோடு|episode|பகுதி|part|ep\.?)\s*[-:._ ]*\d+\s*[:—–|.-]*\s*", re.I)

def clean(value):
    s = unicodedata.normalize("NFC", unescape(str(value or "")))
    s = re.sub(r"[\u0000-\u001f\u007f\u202a-\u202e\u2066-\u2069]", " ", s)
    return " ".join(s.split()).strip()

def fit(value, limit):
    value = clean(value)
    if len(value) <= limit:
        return value
    words = value.split()
    result = ""
    for word in words:
        candidate = (result + " " + word).strip()
        if len(candidate) > limit - 1:
            break
        result = candidate
    if not result:
        return ""
    return result + "…"

def identity(series, title, number):
    series, title = clean(series), clean(title)
    n = str(number or "").strip()
    if not re.fullmatch(r"[1-9]\d{0,5}", n):
        n = ""
    chapter = title
    if series and chapter.casefold().startswith(series.casefold()):
        chapter = chapter[len(series):].strip(" :—–|.-")
    chapter = EP.sub("", chapter, count=1) if EP.match(chapter) else chapter
    if chapter.casefold() == series.casefold():
        chapter = ""
    return series or title or "CartoonTamilan", chapter, n

def video_title(series, title, number, short=False):
    series, chapter, n = identity(series, title, number)
    ep = " | EP " + n if n else ""
    tail = " #Shorts" if short else " | Tamil Story"
    # Reserve the episode marker, then fit words, never blindly slice Tamil.
    base = fit(series, 100-len(ep)-len(tail)) or "CartoonTamilan"
    remaining = 100-len(base)-len(ep)-len(tail)-3
    extra = fit(chapter, remaining) if remaining > 10 else ""
    return base + ep + (" | " + extra if extra else "") + tail

def unique(values):
    out, seen = [], set()
    for value in values:
        value = clean(value)
        if value and value.casefold() not in seen:
            out.append(value)
            seen.add(value.casefold())
    return out

def tags(series, title, number, short=False):
    series, chapter, n = identity(series, title, number)
    values = unique([series, chapter, (series + " episode " + n) if n else "",
                     "Tamil audio story", "தமிழ் கதைகள்", "Tamil anime story",
                     "Tamil story narration", "CartoonTamilan",
                     "Tamil Shorts" if short else "Full Tamil episode"])
    # Conservative budget including separators and quotes around spaced tags.
    out, cost = [], 0
    for value in values:
        value = fit(value.replace("<", "").replace(">", ""), 85)
        extra = len(value) + 3
        if value and cost + extra <= 440:
            out.append(value)
            cost += extra
    return out

def excerpt(chapter):
    text = clean(chapter)
    # Only use a short, intact source sentence; do not invent a plot summary.
    for sentence in re.split(r"(?<=[.!?…])\s+", text[:1200]):
        if 25 <= len(sentence) <= 180 and sentence[-1:] in ".!?…":
            return sentence
    return ""

def story_caption(series, title, number, url, *, chapter="", platform="youtube_full_episode"):
    series, subtitle, n = identity(series, title, number)
    heading = series + (" | எபிசோடு " + n if n else "")
    if subtitle:
        heading += "\n" + subtitle
    full = platform == "youtube_full_episode"
    hook = excerpt(chapter)
    body = ("முழு அத்தியாயத்தின் தமிழ் கதை வாசிப்பு." if full else
            "இந்த அத்தியாயத்தை முழுமையாக இணையதளத்தில் படிக்கலாம்." if platform in {"instagram","facebook","x","linkedin","pinterest","youtube"} else
            "இந்த அத்தியாயத்தின் ஒரு சிறிய முன்னோட்டம்.")
    if platform.startswith("instagram"):
        cta = "முழுக் கதையைப் படிக்க: Bio-வில் உள்ள CartoonTamilan.in இணைப்பைப் பயன்படுத்துங்கள்."
    elif platform == "youtube_short":
        cta = "முழுக் கதைக்கு CartoonTamilan.in அல்லது சேனலின் முழு எபிசோடுகளைப் பாருங்கள்."
    else:
        cta = "முழுக் கதையைப் படிக்க:"
    series_tag = "".join(c for c in series if c.isalnum() or unicodedata.category(c).startswith("M"))
    hashtags = unique(["#CartoonTamilan", "#TamilStories", "#TamilAudioStory",
                       "#" + series_tag if 2 <= len(series_tag) <= 45 else "",
                       "#TamilAnime" if full else "#TamilReels" if platform.startswith("instagram") else "#Shorts" if platform == "youtube_short" else "#TamilStory"])
    return "\n\n".join(x for x in (heading, ("கதையிலிருந்து: " + hook) if hook else "", body,
                                 cta + "\n" + str(url), "YouTube: Cartoon Tamilan Official", " ".join(hashtags)) if x)

if __name__ == "__main__":
    s = "டிஜிட்டல் இதயங்கள்: விர்ச்சுவல் காதலும் விளையாட்டும்"
    t = s + " — எபிசோடு 5: மறைந்துபோகும் நினைவுக் குறியீடு"
    title = video_title(s, t, 5)
    assert title.count(s) == 1 and "EP 5" in title and len(title) <= 100
    assert "EP 5" in video_title(s, t, 5, True)
    assert len(video_title("தமிழ் " * 100, t, 150)) <= 100
    cap = story_caption(s, t, 5, "https://cartoontamilan.in/", chapter="இது ஒரு சோதனை வாக்கியம் மட்டுமே. அடுத்த வாக்கியம்.")
    assert "https://cartoontamilan.in/" in cap and "#TamilStories" in cap
    print(title)
    print(cap)
    print(tags(s, t, 5))
    print("EDITORIAL SELF TEST PASSED")
