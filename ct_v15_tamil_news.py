"""Conservative offline Tamil news scripting for supported source headlines.
Not a general machine translator: unsupported or ambiguous stories are held.
Never infer release year, regional streaming availability, or dubbing language.
"""
import re
from datetime import date
from ct_v15_editorial import clean

MONTHS = dict(zip(("January","February","March","April","May","June","July","August","September","October","November","December"),
                  ("ஜனவரி","பிப்ரவரி","மார்ச்","ஏப்ரல்","மே","ஜூன்","ஜூலை","ஆகஸ்ட்","செப்டம்பர்","அக்டோபர்","நவம்பர்","டிசம்பர்")))
MONTH = "|".join(MONTHS)
LANGUAGES = {"tamil":"தமிழ்","hindi":"இந்தி","english":"ஆங்கிலம்","telugu":"தெலுங்கு",
             "malayalam":"மலையாளம்","kannada":"கன்னடம்","french":"பிரெஞ்சு","japanese":"ஜப்பானியம்"}

class UnsupportedHeadline(ValueError):
    """Editorial hold, not a transient renderer failure."""

# Explicit headline-only translations; these are not independent fact verification.
# Do not infer missing dates, regions, cast names, or music rights.
REVIEWED_HEADLINES = [
    ["Are You a Landmine, Chihara-san? Anime Reveals New Trailer, Cast, Theme Song Info","Are You a Landmine, Chihara-san?","புதிய டிரெய்லர்","புதிய டிரெய்லர், நடிகர்கள் மற்றும் தீம் பாடல் குறித்த தகவல்கள் வெளியாகியுள்ளதாகத் தலைப்பு தெரிவிக்கிறது."],
    ["Fairy Tail - Episode 085 (S13E13) [English Dub]","Fairy Tail","ஆங்கில டப்பிங்","எபிசோடு 85 (சீசன் 13, எபிசோடு 13) ஆங்கில டப்பிங் எனத் தலைப்பில் குறிப்பிடப்பட்டுள்ளது."],
    ["Ghost of Tsushima Legends Anime First Look Trailer Revealed","Ghost of Tsushima Legends","முதல் பார்வை டிரெய்லர்","அனிமே தொடரின் முதல் பார்வை டிரெய்லர் வெளியாகியுள்ளதாகத் தலைப்பு தெரிவிக்கிறது."],
    ["Godzilla x Kong: Supernova Film Reveals Teaser Trailer, Poster","Godzilla x Kong: Supernova","டீசர் மற்றும் போஸ்டர்","திரைப்படத்தின் டீசர் டிரெய்லர் மற்றும் போஸ்டர் வெளியாகியுள்ளதாகத் தலைப்பு தெரிவிக்கிறது."],
    ["Golden Kamuy Anime Runaway Train Arc Confirms Theatrical Run, TV Special","Golden Kamuy","Runaway Train Arc","திரையரங்க வெளியீடு மற்றும் தொலைக்காட்சி சிறப்பு நிகழ்ச்சி உறுதி செய்யப்பட்டுள்ளதாகத் தலைப்பு தெரிவிக்கிறது."],
    ["MARRIAGETOXIN Season 2 Anime Teases Gero Family Arc in New Mission Trailer, Visual","MARRIAGETOXIN","சீசன் 2","ஜெரோ குடும்பக் கதைப்பகுதி குறித்த புதிய மிஷன் டிரெய்லர் மற்றும் விஷுவல் வெளியாகியுள்ளதாகத் தலைப்பு தெரிவிக்கிறது."],
    ["Magic Knight Rayearth Anime Reveals Cour 2 Premiere Date, Visual","Magic Knight Rayearth","இரண்டாம் பகுதி","இரண்டாம் ஒளிபரப்புப் பகுதியின் தொடக்க தேதி மற்றும் விஷுவல் குறித்த அறிவிப்பு வந்துள்ளதாகத் தலைப்பு தெரிவிக்கிறது."],
    ["SSS-Class Revival Hunter Unveils Opening Theme Song, Premiere Date in New Trailer","SSS-Class Revival Hunter","புதிய டிரெய்லர்","புதிய டிரெய்லரில் தொடக்கப் பாடல் மற்றும் வெளியீட்டுத் தேதி பற்றிய தகவல் இருப்பதாகத் தலைப்பு தெரிவிக்கிறது."],
    ["Sonic the Hedgehog 4 Travels Through Time in 1st Trailer","Sonic the Hedgehog 4","முதல் டிரெய்லர்","முதல் டிரெய்லரில் காலப் பயணம் இடம்பெறுவதாகத் தலைப்பு தெரிவிக்கிறது."],
    ["The Apothecary Diaries: The Late Lady’s Treasure Anime Movie Worldwide Release Dates Announced","The Apothecary Diaries: The Late Lady’s Treasure","உலகளாவிய வெளியீடு","அனிமே திரைப்படத்தின் உலகளாவிய வெளியீட்டுத் தேதிகள் அறிவிக்கப்பட்டுள்ளதாகத் தலைப்பு தெரிவிக்கிறது."],
    ["The Fable Season 2 Anime Trailer Previews Opening Theme Song by Reol","The Fable","சீசன் 2","சீசன் 2 டிரெய்லரில் Reol கலைஞரின் தொடக்கப் பாடல் முன்னோட்டம் இடம்பெற்றுள்ளதாகத் தலைப்பு தெரிவிக்கிறது."],
    ["《The Detective Is Already Dead Season 2》 - Preview of Episode 10","The Detective Is Already Dead","சீசன் 2 — எபிசோடு 10","இரண்டாவது சீசனின் எபிசோடு 10 முன்னோட்டம் எனத் தலைப்பில் குறிப்பிடப்பட்டுள்ளது."],
]

def reviewed_key(text):
    return clean(text).casefold().replace("’", "'").replace("‘", "'").replace("–", "-").replace("—", "-")

def reviewed_headline(headline):
    for original,title,label,fact in REVIEWED_HEADLINES:
        if reviewed_key(original)==reviewed_key(headline):
            return title,f"{title} — {label}",fact,"கூடுதல் விவரங்களை மூல அறிவிப்பில் பார்க்கலாம்.",None
    return None

def international_headline(headline):
    # Preserve the official English title when supplied by the Chinese studio.
    match=re.fullmatch(r"EP([1-9]\d{0,3})\s+Preview\s+预告\s*\|\s*(?:MULTI SUB\s+)?《[^》]+》\s*([A-Za-z0-9][^|]{1,160}?)\s*\|\s*腾讯视频\s*[-–]\s*动漫(?:\s*\|\s*MULTI SUB)?",headline,re.I)
    if match:
        number,title=match.groups()
        title=clean(title)
        return title,f"{title} — எபிசோடு {number} முன்னோட்டம்",f"எபிசோடு {number} முன்னோட்டம் வெளியாகியுள்ளது.","முழு எபிசோடின் வெளியீட்டுத் தேதி மற்றும் தமிழ் டப்பிங் பற்றி இந்த அறிவிப்பில் தகவல் இல்லை.",None
    # Explicitly reviewed title alias; do not assume other Japanese titles.
    match=re.fullmatch(r"『#?薬屋のひとりごと』\s*第([1-9]\d?)期好評放送＆配信中[✨！!。 ]*",headline)
    if match:
        number=match.group(1)
        title="The Apothecary Diaries"
        return title,f"{title} — சீசன் {number}",f"சீசன் {number} ஒளிபரப்பிலும் இணைய ஒளிபரப்பிலும் இருப்பதாக அந்த அறிவிப்பு தெரிவிக்கிறது.","இந்தியாவில் கிடைக்கும் தளம் மற்றும் தமிழ் டப்பிங் விவரங்கள் குறிப்பிடப்படவில்லை.",None
    # DLC is a video-game add-on, never an anime season or full game release.
    match=re.fullmatch(rf"(.+?) Expansion Pass Wave ([1-9]\d?) DLC Launches ({MONTH}) (\d{{1,2}})(?:,? (\d{{4}}))?[.!]?",headline,re.I)
    if match:
        title,wave,month,day,year=match.groups()
        month=month.title()
        date(int(year) if year else 2000,list(MONTHS).index(month)+1,int(day))
        release=f"{int(day)} {MONTHS[month]}"+(f" {year}" if year else "")
        detail="இது வீடியோ கேமின் கூடுதல் உள்ளடக்கம்; அனிமே சீசன் அறிவிப்பு அல்ல."
        if not year:detail+=" வெளியீட்டு ஆண்டு குறிப்பிடப்படவில்லை."
        return title,f"{title} — கேம் DLC {wave}",f"Expansion Pass தொகுப்பின் {wave} ஆம் கட்ட கூடுதல் உள்ளடக்கத்தின் அறிவிக்கப்பட்ட வெளியீட்டுத் தேதி {release}.",detail,release
    return None

def script(item, today=None):
    headline=clean(item["headline"])
    source=clean(item["source"])
    if not headline or not source or not item.get("source_link"):
        raise ValueError("Missing source identity")
    today=today or date.today()
    # Match the entire supported statement, not a substring of speculation.
    premiere=re.fullmatch(
        rf"(.+?) (?:Anime )?(?:Premieres|Will Premiere|Debuts) on ({MONTH}) (\d{{1,2}})(?:,? (\d{{4}}))?(?:, Will Stream on ([A-Za-z0-9 +.-]+))?[.!]?",
        headline, re.I)
    dub=re.fullmatch(
        r"(.+?) (?:Anime )?(?:Gets|Announces|Reveals) (?:an? )?(Tamil|Hindi|English|Telugu|Malayalam|Kannada|French|Japanese) Dub[.!]?",
        headline,re.I)
    adapt=re.fullmatch(r"(.+?) (?:Anime Adaptation Announced|Gets (?:an? )?Anime Adaptation)[.!]?",headline,re.I)
    cast=re.fullmatch(r"(.+?) (?:Anime )?Announces (\d{1,2}) (?:Main )?Cast Members[.!]?",headline,re.I)
    trailer=re.fullmatch(r"(.+?) (?:Anime )?(?:Releases|Reveals|Unveils) (?:a |an )?(?:New )?(Trailer|Teaser)[.!]?",headline,re.I)
    season=re.fullmatch(r"(.+?) Season ([1-9]\d?) (?:Announced|Confirmed)[.!]?",headline,re.I)
    season_date=re.fullmatch(
        rf"(.+?) Season ([1-9]\d?) (?:Premieres|Will Premiere|Debuts) on ({MONTH}) (\d{{1,2}})(?:,? (\d{{4}}))?[.!]?",headline,re.I)
    release=None
    international=reviewed_headline(headline) or international_headline(headline)
    if international:
        title,heading,fact,detail,release=international
    elif season_date:
        title,number,month,day,year=season_date.groups()
        month=month.title()
        date(int(year) if year else 2000,list(MONTHS).index(month)+1,int(day))
        release=f"{int(day)} {MONTHS[month]}"+(f" {year}" if year else "")
        heading=f"{title} — சீசன் {number}"
        fact=f"சீசன் {number} வெளியீட்டுத் தேதி: {release}."
        detail="இந்திய வெளியீடு மற்றும் டப்பிங் விவரங்கள் இந்தத் தலைப்பில் குறிப்பிடப்படவில்லை."
        if not year:detail="வெளியீட்டு ஆண்டு குறிப்பிடப்படவில்லை. "+detail
    elif season:
        title,number=season.groups()
        heading=f"{title} — சீசன் {number}"
        fact=f"சீசன் {number} குறித்த அறிவிப்பு வெளியாகியுள்ளது."
        detail="வெளியீட்டுத் தேதி மற்றும் டப்பிங் விவரங்கள் இந்தத் தலைப்பில் இல்லை."
    elif premiere:
        title,month,day,year,provider=premiere.groups()
        month=month.title()
        # Validate month/day; February 29 without a year remains possible.
        d=date(int(year) if year else 2000,list(MONTHS).index(month)+1,int(day))
        release=f"{int(day)} {MONTHS[month]}"+(f" {year}" if year else "")
        verb="வெளியீட்டுத் தேதி"  # do not assume availability based on passage of time
        heading=f"{title} — {verb}"
        fact=f"அறிவிக்கப்பட்ட வெளியீட்டுத் தேதி {release}."
        detail=(f"{provider} தளத்தில் ஒளிபரப்பப்படும் என்று செய்தி தெரிவிக்கிறது. இந்தியாவில் கிடைக்கும் தேதி தனியாக உறுதிப்படுத்தப்படவில்லை."
                if provider else "ஒளிபரப்புத் தளம் மற்றும் இந்திய வெளியீடு குறித்து இந்தத் தலைப்பில் தகவல் இல்லை.")
        if not year:detail="வெளியீட்டு ஆண்டு இந்தத் தலைப்பில் குறிப்பிடப்படவில்லை. "+detail
    elif dub:
        title,language=dub.groups()
        language=LANGUAGES[language.lower()]
        heading=f"{title} — {language} டப்பிங்"
        fact=f"{language} மொழி டப்பிங் குறித்து புதிய அறிவிப்பு வெளியாகியுள்ளது."
        detail="வெளியீட்டுத் தேதி அல்லது எந்த நாட்டில் கிடைக்கும் என்பது இந்தத் தலைப்பில் குறிப்பிடப்படவில்லை."
    elif adapt:
        title=adapt.group(1);heading=f"{title} — அனிமே அறிவிப்பு"
        fact="இந்தப் படைப்பு அனிமே தொடராக உருவாக்கப்படுவதற்கான அறிவிப்பு வெளியாகியுள்ளது."
        detail="வெளியீட்டுத் தேதி இந்தத் தலைப்பில் குறிப்பிடப்படவில்லை."
    elif cast:
        title,count=cast.groups();heading=f"{title} — குரல் கலைஞர்கள்"
        fact=f"{int(count)} நடிகர்கள் குறித்த புதிய அறிவிப்பு வெளியாகியுள்ளது."
        detail="அவர்களின் பெயர்கள் இந்தத் தலைப்பில் இல்லை."
    elif trailer:
        title,kind=trailer.groups()
        kind="டிரெய்லர்" if kind.lower()=="trailer" else "டீசர்"
        heading=f"{title} — புதிய {kind}"
        fact=f"புதிய {kind} வெளியாகியுள்ளது."
        detail="முழு வெளியீட்டுத் தேதி இந்தத் தலைப்பில் குறிப்பிடப்படவில்லை."
    else:
        raise UnsupportedHeadline("Tamil translation or article fact extraction not supported for this headline")
    if not clean(title) or re.search(r"\b(rumou?r|leak|might|could|reportedly|speculation|unconfirmed)\b",headline,re.I):
        raise UnsupportedHeadline("Unconfirmed source headline")
    cues=[heading+".",fact,detail,"மேலும் தகவல்களுக்கு கார்ட்டூன் தமிழன் இணையதளத்தைப் பாருங்கள்."]
    return {"heading":heading,"title":title,"facts":[fact,detail],"release_date":release,
            "source":source,"source_link":item["source_link"],"cues":cues,
            "scope":"source_headline_only","language":"ta"}

if __name__=="__main__":
    base={"source":"Test source","source_link":"https://example.invalid/news"}
    row=script(dict(base,headline="Example Anime Premieres on December 27, Will Stream on Crunchyroll"))
    assert row["release_date"]=="27 டிசம்பர்" and "ஆண்டு" in row["facts"][1]
    row=script(dict(base,headline="Example Gets Tamil Dub"))
    assert "தமிழ் டப்பிங்" in row["heading"] and row["release_date"] is None
    row=script(dict(base,headline="Example Season 2 Premieres on February 1, 2027"))
    assert row["release_date"]=="1 பிப்ரவரி 2027" and "சீசன் 2" in row["heading"]
    try:script(dict(base,headline="Example Season 2 Premieres on February 30, 2027"))
    except ValueError:pass
    else:raise AssertionError("Invalid date allowed")
    try:script(dict(base,headline="Example might premiere next year"))
    except ValueError:pass
    else:raise AssertionError("Unverified claim allowed")
    rows=[
        ("EP10 Preview 预告 | 《混在末日，独自成仙》 A New Way for Sanctification | 腾讯视频 - 动漫 | MULTI SUB","எபிசோடு 10",None),
        ("EP46 Preview 预告 | MULTI SUB 《顾长歌：我！天命大反派》 The Heavenly Fate Villain | 腾讯视频 - 动漫","எபிசோடு 46",None),
        ("『#薬屋のひとりごと』第3期好評放送＆配信中✨","சீசன் 3",None),
        ("Fire Emblem: Fortune’s Weave Expansion Pass Wave 2 DLC Launches December 16","கேம் DLC 2","16 டிசம்பர்"),
    ]
    for headline,expected,release in rows:
        q=script(dict(base,headline=headline))
        assert expected in q["heading"] and q["release_date"]==release
    for original,title,label,fact in REVIEWED_HEADLINES:
        q=script(dict(base,headline=original))
        assert q["title"]==title and q["facts"][0]==fact
        assert q["release_date"] is None
    try:script(dict(base,headline="Unrelated random clip"))
    except UnsupportedHeadline:pass
    else:raise AssertionError("Unsupported headline accepted")
    print("TAMIL_NEWS_RULE_TEST_PASS")
