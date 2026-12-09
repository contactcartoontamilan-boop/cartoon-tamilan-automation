"""Scoped creative renderer update with real local news preview before activation.

Preserve production queue, journals, credentials, cron, and previous source.
Preview calls rendering only; no social upload.
"""
from contextlib import ExitStack
from datetime import datetime,timezone
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

BASE=Path.home()/"ct-ai/v15-master"
NEW="7a981241545aa691f805438ef849e975f2a6ec04"
MINIMUM="35ec6de0e04acb434a95d62f16055e6d215ae192"
FILES={"ct_v14_news_publish.py","ct_v14_news_media.py","ct_v15_news_motion.py",
       "ct_v15_visual.py","ct_v14_hourly_media.py","ct_v15_sound.py"}
BEFORE=b'"source-motion-tamil-voice-v15" if TAMIL_NEWS'
AFTER=b'"source-motion-tamil-illustrated-v21" if TAMIL_NEWS'

PREVIEW=r'''
import json,sqlite3,sys
from pathlib import Path
from contextlib import closing
source,output=map(Path,sys.argv[1:3])
sys.path.insert(0,str(source))
from ct_v15_tamil_news import script
from ct_v14_news_media import render_bulletin
from ct_v15_creative_review import probe
dbpath=Path("data/v14_news.sqlite3")
with closing(sqlite3.connect(dbpath.resolve().as_uri()+"?mode=ro",uri=True,timeout=5)) as db:
    db.row_factory=sqlite3.Row
    rows=db.execute("SELECT i.* FROM items i ORDER BY EXISTS(SELECT 1 FROM jobs j WHERE j.source_link=i.source_link AND j.status='published') DESC,published_at DESC LIMIT 100").fetchall()
selected=None
for row in rows:
    try:script(dict(row))
    except (ValueError,KeyError,TypeError):continue
    selected=dict(row);break
if not selected:raise ValueError("No supported actual news for preview")
selected["photo_candidates"]=[]
movie=render_bulletin(selected,output)
record=json.loads(movie.with_name("media.json").read_text())
assert record.get("slide_count")==4 and record.get("audio")=="tamil_narration_with_music"
assert all(s.get("kind")=="original_ai_illustration" for s in record["slides"])
assert len(record["slides"])==4
streams=probe(movie)["streams"]
assert any(s.get("codec_type")=="video" and s.get("width")==1080 and s.get("height")==1920 for s in streams)
assert any(s.get("codec_type")=="audio" for s in streams)
print(json.dumps({"status":"REAL_NEWS_PREVIEW_RENDERED","file":str(movie),"seconds":record.get("seconds"),"illustrations":4,"voice":"local Tamil female","subjective_quality_approved":False,"published":False},ensure_ascii=False))
'''

def main():
    os.umask(0o077)
    spec=importlib.util.spec_from_file_location("controller",BASE/"production-controller.py")
    c=importlib.util.module_from_spec(spec);spec.loader.exec_module(c)
    with ExitStack() as stack:
        try:c.locks(stack,("activation.lock","production-controller.lock","live-scheduler.lock"))
        except BlockingIOError:raise SystemExit("HOLD: scheduler busy; no live changes")
        a=c.read(c.ACT);old=c.release(a)
        if old==NEW or c.is_ancestor(NEW,old):
            print("CREATIVE_RELEASE_ALREADY_ACTIVE");return
        if not c.is_ancestor(MINIMUM,old) or not c.is_ancestor(old,NEW):
            raise SystemExit("HOLD: unexpected release ancestry")
        before=c.cron();c.validate_cron(before)
        if b"production-policy.json" not in c.WRAPPER.read_bytes():raise SystemExit("HOLD: stable controller not installed")
        if not c.ci_pass(NEW):raise SystemExit("HOLD: exact creative CI not passed")
        raw=c.git("diff","--name-only",old,NEW).decode().splitlines()
        if any(name not in FILES and not name.startswith(".github/") and name!="ct_v20_news_rowfix_controller.py" for name in raw):
            raise SystemExit("HOLD: unreviewed change in release")
        source=c.source_of(a)
        if any(p.is_symlink() for p in source.rglob("*")):raise SystemExit("HOLD: symlink")
        disk=shutil.disk_usage(BASE)
        if disk.free<8*1024**3 or disk.used/disk.total>=.75:raise SystemExit("HOLD: storage")
        dest=Path(tempfile.mkdtemp(prefix="creative-v21-",dir=BASE))/"source"
        shutil.copytree(source,dest,ignore=shutil.ignore_patterns("__pycache__","*.pyc"))
        for name in sorted(FILES.intersection(raw)):
            base=c.git("show",old+":"+name);new=c.git("show",NEW+":"+name)
            current=(source/name).read_bytes()
            if name=="ct_v14_news_media.py" and current!=base:
                # Preserve the known Oracle-local news media delta; only the
                # reviewed cache-format token may be changed in this file.
                if base.count(BEFORE)!=1 or base.replace(BEFORE,AFTER,1)!=new or current.count(BEFORE)!=1:
                    raise SystemExit("HOLD: local news media merge requires review")
                new=current.replace(BEFORE,AFTER,1)
            elif current!=base:
                raise SystemExit("HOLD: unreviewed live modification: "+name)
            (dest/name).write_bytes(new)
        for f in dest.rglob("*.py"):compile(f.read_bytes(),str(f),"exec")
        # Materialize the exact offline soundtrack regression, outside live data.
        tests=dest/".github/tests";tests.mkdir(parents=True,exist_ok=True)
        test=tests/"creative_quality.py";test.write_bytes(c.git("show",NEW+":.github/tests/creative_quality.py"))
        env=dict(os.environ,ENABLE_AI_MEDIA_API="false",DRY_RUN="true",PYTHONDONTWRITEBYTECODE="1")
        subprocess.run([sys.executable,str(test)],cwd=dest,env=env,check=True,timeout=60)
        # Explicitly use the live illustration path but no publisher function.
        preview=dest.parent/"preview";preview.mkdir()
        rights=preview/"empty-rights.json";rights.write_text("{}")
        env.update(DRY_RUN="false",CT_V15_NEWS_MOTION="true",CT_V15_TAMIL_NEWS="true",
            CT_V15_VISUAL_PROFILE="editorial",CT_V14_REEL_VOICE="indic_tiny",
            CT_TAMIL_VOICE_SPEED="1.3",CT_V15_AUTO_LOCAL_SCENES="true",
            CT_V15_NEWS_PHOTO_RIGHTS=str(rights),HF_HUB_OFFLINE="1",TRANSFORMERS_OFFLINE="1")
        print("RENDERING_REAL_NEWS_PREVIEW_ONLY; no social upload",flush=True)
        subprocess.run([sys.executable,"-c",PREVIEW,str(dest),str(preview)],cwd=c.LIVE,env=env,check=True,timeout=1500)
        if c.cron()!=before or c.read(c.ACT)!=a:raise SystemExit("HOLD: configuration changed")
        (dest.parent/"previous-activation.json").write_bytes(c.ACT.read_bytes())
        (dest.parent/"previous-policy.json").write_bytes(c.POLICY.read_bytes())
        stamp=datetime.now(timezone.utc).isoformat()
        c.save(c.POLICY,{"commit":NEW,"activated_at":stamp,"cleanup_apply":False})
        c.save(c.ACT,dict(a,source=str(dest),integrated_release=NEW,integrated_at=stamp,
                         first_live_run_verified=False,verified_cleanup_mode="preview"))
        print("CREATIVE_V21_LIVE; existing scheduler resumes normal publishing",flush=True)
if __name__=="__main__":main()
