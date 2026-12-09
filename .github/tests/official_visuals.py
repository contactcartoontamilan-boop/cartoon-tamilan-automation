"""Strict V22 policy tests without network requests or proprietary artwork."""
import json,os,sys,tempfile,types
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
class SourcePhotoUnavailable(ValueError):pass
fake=types.ModuleType("ct_v14_news_photos")
fake.SourcePhotoUnavailable=SourcePhotoUnavailable
fake._web=lambda u:isinstance(u,str) and u.startswith("https://")
fake._first_usable=lambda rows,tried:(rows[0]["url"],rows[0])
sys.modules[fake.__name__]=fake
sig=types.ModuleType("ct_v15_creative_review")
sig.visual_signature=lambda photo:0 if "poster" in photo else (1<<32)-1
sys.modules[sig.__name__]=sig
from ct_v22_official_visuals import official_records,official_plan,permitted_photos,cached_official
item={"source_link":"https://official.example/update"}
def row(role,series="series-a"):
    return {"url":"https://official.example/"+role+".jpg","source_reference":item["source_link"],
            "role":role,"series_id":series,"official_source":True,"commercial_social_use":True,
            "platforms":["instagram","facebook","youtube"],"permission_reference":"synthetic test only","credit":"test"}
with tempfile.TemporaryDirectory() as d:
    os.environ["DRY_RUN"]="false"
    p=Path(d)/"rights.json"
    os.environ["CT_V15_NEWS_PHOTO_RIGHTS"]=str(p)
    p.write_text("{}")
    try:permitted_photos(item,[])
    except SourcePhotoUnavailable:pass
    else:raise AssertionError("Missing official visuals were allowed")
    p.write_text(json.dumps({item["source_link"]:{"series_id":"series-a","assets":[row("official_still"),row("poster"),row("character_art","unrelated")]}}))
    approved=official_records(item)
    assert [r["role"] for r in approved]==["poster","official_still"]
    photos=permitted_photos(item,[])
    slides=official_plan(photos)
    assert len(slides)==4 and slides[0][1]["role"]=="poster"
    manifest={"slides":[dict(meta,kind="licensed_source_photo",approved_url=meta["url"]) for _,meta in slides]}
    assert cached_official(item,manifest)
    manifest["slides"][1]["kind"]="original_ai_illustration"
    assert not cached_official(item,manifest)
    manifest["slides"][1]["kind"]="licensed_source_photo"
    p.write_text("{}")
    assert not cached_official(item,manifest)
print("OFFICIAL_POSTER_FIRST_AND_NO_AI_FALLBACK_PASS")
