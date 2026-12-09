"""Strict V22 policy tests without network requests or proprietary artwork."""
import json,os,sys,tempfile,types
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
class SourcePhotoUnavailable(ValueError):pass
fake=types.ModuleType("ct_v14_news_photos")
fake.SourcePhotoUnavailable=SourcePhotoUnavailable
fake._web=lambda u:isinstance(u,str) and u.startswith("https://")
fake._first_usable=lambda rows,tried:(types.SimpleNamespace(url=rows[0]["url"],size=(1920,1080)),rows[0])
sys.modules[fake.__name__]=fake
sig=types.ModuleType("ct_v15_creative_review")
sig.visual_signature=lambda photo:0 if "poster" in photo.url else (1<<32)-1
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
    library=Path(d)/"series.json"
    os.environ["CT_V22_SERIES_HD_LIBRARY"]=str(library)
    item["tamil_script"]={"title":"Example Anime"}
    library.write_text(json.dumps({"series-a":{"all_series_updates":True,"titles":["Example Anime"],"assets":[row("poster"),row("official_still")]}}))
    assert len(permitted_photos(item,[]))==2
    assert cached_official(item,manifest)
    item["tamil_script"]={"title":"Another Anime"}
    assert not official_records(item)
    assert not cached_official(item,manifest)
    item["tamil_script"]={"title":"Example Anime"}
    related=dict(row("licensed_character_art"),official_source=False,identity_verified=True,editorial_design_allowed=True)
    still=row("official_still")
    library.write_text(json.dumps({"series-a":{"all_series_updates":True,"titles":["Example Anime"],"assets":[related,still]}}))
    sig.visual_signature=lambda photo:0 if "licensed_character_art" in photo.url else (1<<32)-1
    photos=permitted_photos(item,[])
    fallback=official_plan(photos)
    assert len(fallback)==4 and fallback[0][1]["role"]=="licensed_character_art"
    manifest={"slides":[dict(meta,kind="licensed_source_photo",approved_url=meta["url"],editorial_visual_label="series_reference") for _,meta in fallback]}
    assert cached_official(item,manifest)
    manifest["slides"][0]["editorial_visual_label"]="poster"
    assert not cached_official(item,manifest)
    related["editorial_design_allowed"]=False
    library.write_text(json.dumps({"series-a":{"all_series_updates":True,"titles":["Example Anime"],"assets":[related,still]}}))
    assert len(official_records(item))==1
    assert len(permitted_photos(item,[],poster_only=True))==1
print("OFFICIAL_POSTER_FIRST_AND_NO_AI_FALLBACK_PASS")
print("LICENSED_SAME_SERIES_REFERENCE_FALLBACK_PASS")
