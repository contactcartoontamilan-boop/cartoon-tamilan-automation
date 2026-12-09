"""Scoped creative release: render a real admitted bulletin before switching.
Preserve queue, credentials, merged Oracle fixes and previous active source.
Preview is local only, never an additional social upload."""
from contextlib import ExitStack
from datetime import datetime,timezone
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

BASE=Path.home()/"ct-ai/v15-master"
TARGET="2136cb62d90b6e23d4f0135dade3dd6ca6aee9d7"
MINIMUM="35ec6de0e04acb434a95d62f16055e6d215ae192"
FILES={"ct_v14_news_publish.py","ct_v14_news_media.py","ct_v15_news_motion.py","ct_v15_visual.py","ct_v14_hourly_media.py"}

def main():
    os.umask(0o077)
    spec=importlib.util.spec_from_file_location("controller",BASE/"production-controller.py")
    c=importlib.util.module_from_spec(spec);spec.loader.exec_module(c)
    with ExitStack() as stack:
        try:c.locks(stack,("activation.lock","production-controller.lock","live-scheduler.lock"))
        except BlockingIOError:raise SystemExit("HOLD: existing scheduler busy; unchanged")
        a=c.read(c.ACT);old=c.release(a)
        if old==TARGET or c.is_ancestor(TARGET,old):
            print("CREATIVE_RELEASE_ALREADY_ACTIVE");return
        if not c.is_ancestor(MINIMUM,old) or not c.is_ancestor(old,TARGET):
            raise SystemExit("HOLD: unexpected active revision")
        before=c.cron();c.validate_cron(before)
        if not c.ci_pass(TARGET):raise SystemExit("HOLD: release CI")
        source=c.source_of(a)
        disk=shutil.disk_usage(BASE)
        if disk.free<8*1024**3 or disk.used/disk.total>=.75:raise SystemExit("HOLD: storage")
        changed=c.git("diff","--name-status","--no-renames",old,TARGET).decode().splitlines()
        replacements={}
        for line in changed:
            kind,name=line.split("\t",1)
            if name.startswith(".github/") or name.endswith("_controller.py"):continue
            if name not in FILES or kind!="M":raise SystemExit("HOLD: unreviewed path "+name)
            existing=(source/name).read_bytes()
            original=c.git("show",old+":"+name)
            updated=c.git("show",TARGET+":"+name)
            if existing==original:replacements[name]=updated
            elif name=="ct_v14_news_media.py":
                # The Oracle copy contains a preserved local five-line fix.
                # Only change the exact format literal, never overwrite the merge.
                marker=b"source-motion-tamil-voice-v15"
                next_marker=b"source-motion-tamil-illustrated-v21"
                if original.count(marker)!=1 or original.replace(marker,next_marker)!=updated or existing.count(marker)!=1:
                    raise SystemExit("HOLD: unknown merged news-media change")
                replacements[name]=existing.replace(marker,next_marker)
            else:raise SystemExit("HOLD: local modification "+name)
        if any(p.is_symlink() for p in source.rglob("*")):raise SystemExit("HOLD: source symlink")
        folder=Path(tempfile.mkdtemp(prefix="creative-release-",dir=BASE))
        dest=folder/"source"
        shutil.copytree(source,dest,ignore=shutil.ignore_patterns("__pycache__","*.pyc"))
        for name,body in replacements.items():(dest/name).write_bytes(body)
        for f in dest.rglob("*.py"):compile(f.read_bytes(),str(f),"exec")
        env=dict(os.environ,ENABLE_AI_MEDIA_API="false",DRY_RUN="false",
                 CT_V15_NEWS_MOTION="true",CT_V15_TAMIL_NEWS="true",
                 CT_V15_AUTO_LOCAL_SCENES="true",CT_V15_VISUAL_PROFILE="editorial",
                 CT_V14_REEL_VOICE="indic_tiny",CT_TAMIL_VOICE_SPEED="1.3",
                 PYTHONDONTWRITEBYTECODE="1")
        sample=folder/"preview"
        sample.mkdir()
        # Explicit live-style rendering but no publishing adapter is called.
        # Run in the real project directory for local TTS model discovery.
        code=r'''
import json,sqlite3,sys
from pathlib import Path
from contextlib import closing
sys.path.insert(0,sys.argv[1])
from ct_v14_news_media import render_bulletin
from ct_v15_tamil_news import script
from ct_v15_creative_review import probe
dbpath=Path("data/v14_news.sqlite3")
with closing(sqlite3.connect(dbpath.resolve().as_uri()+"?mode=ro",uri=True,timeout=5)) as db:
    db.row_factory=sqlite3.Row
    rows=db.execute("""SELECT DISTINCT i.*,a.candidates AS photo_candidates
      FROM items i JOIN jobs j USING(source_link) LEFT JOIN item_photos a USING(source_link)
      WHERE j.status='published' ORDER BY i.published_at DESC LIMIT 60""").fetchall()
item=None
for row in rows:
    try:script(dict(row));item=dict(row);break
    except (ValueError,KeyError,TypeError):pass
if item is None:raise ValueError("No supported published news sample")
out=render_bulletin(item,Path(sys.argv[2]))
record=json.loads(out.with_name("media.json").read_text())
info=probe(out)
streams=info["streams"]
v=next(x for x in streams if x["codec_type"]=="video")
assert (v["width"],v["height"])==(1080,1920)
assert any(x["codec_type"]=="audio" for x in streams)
assert record["audio"]=="tamil_narration_with_music"
assert len(record["slides"])==4
assert all(x["kind"] in {"licensed_source_photo","original_ai_illustration"} for x in record["slides"])
print(json.dumps({"status":"REAL_NEWS_PREVIEW_TECHNICAL_PASS","file":str(out),"duration":info["format"]["duration"],"slides":[x["kind"] for x in record["slides"]],"music":record.get("music_provenance"),"subjective_quality_verified":False},ensure_ascii=False))
'''
        subprocess.run([sys.executable,"-c",code,str(dest),str(sample)],cwd=c.LIVE,
                       env=env,check=True,timeout=1800)
        if c.cron()!=before or c.read(c.ACT)!=a:raise SystemExit("HOLD: configuration changed")
        (folder/"previous-activation.json").write_bytes(c.ACT.read_bytes())
        (folder/"previous-policy.json").write_bytes(c.POLICY.read_bytes())
        stamp=datetime.now(timezone.utc).isoformat()
        c.save(c.POLICY,{"commit":TARGET,"activated_at":stamp,"cleanup_apply":False})
        c.save(c.ACT,dict(a,source=str(dest),integrated_release=TARGET,integrated_at=stamp,
                         first_live_run_verified=False,verified_cleanup_mode="preview"))
        print("CREATIVE_RELEASE_LIVE; new eligible jobs use new renderer; previous posts untouched")
if __name__=="__main__":main()
