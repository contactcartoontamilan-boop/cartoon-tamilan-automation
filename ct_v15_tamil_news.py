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
    if season_date:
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
        raise ValueError("Tamil translation or article fact extraction not supported for this headline")
    if not clean(title) or re.search(r"\b(rumou?r|leak|might|could|reportedly|speculation|unconfirmed)\b",headline,re.I):
        raise ValueError("Unconfirmed source headline")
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
    print("TAMIL_NEWS_RULE_TEST_PASS")
