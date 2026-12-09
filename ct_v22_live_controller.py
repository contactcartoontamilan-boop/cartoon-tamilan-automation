"""One scoped V22 deployment. No uploads, queue mutation or media deletion."""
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
NEW="ae16984f16f429fa4c0702444ece6bc8f63e05be"
MIN="35ec6de0e04acb434a95d62f16055e6d215ae192"
FILES={"ct_v14_news_publish.py","ct_v14_news_media.py","ct_v15_news_motion.py",
       "ct_v15_visual.py","ct_v14_hourly_media.py","ct_v15_sound.py","ct_v22_official_visuals.py"}
TOOLING={"ct_v20_news_rowfix_controller.py","ct_v20_news_receiptfix_controller.py",
         "ct_v21_creative_controller.py","ct_v21_creative_preview_controller.py","ct_v20_production_controller.py"}
def main():
    os.umask(0o077)
    controller=BASE/"production-controller.py"
    spec=importlib.util.spec_from_file_location("controller",controller)
    c=importlib.util.module_from_spec(spec);spec.loader.exec_module(c)
    with ExitStack() as stack:
        try:c.locks(stack,("activation.lock","production-controller.lock","live-scheduler.lock"))
        except BlockingIOError:raise SystemExit("HOLD: scheduler busy; no changes")
        a=c.read(c.ACT);old=c.release(a)
        if old==NEW or c.is_ancestor(NEW,old):
            print("V22_ALREADY_ACTIVE");return
        if not c.is_ancestor(MIN,old) or not c.is_ancestor(old,NEW):
            raise SystemExit("HOLD: unexpected release ancestry")
        before=c.cron();c.validate_cron(before)
        if not c.ci_pass(NEW):raise SystemExit("HOLD: exact V22 CI not passed")
        raw=c.git("diff","--name-status","--no-renames",old,NEW).decode().splitlines()
        changes=[]
        for line in raw:
            kind,name=line.split("\t",1)
            if name in FILES and kind in {"A","M"}:changes.append((kind,name))
            elif name in TOOLING or name.startswith(".github/"):continue
            else:raise SystemExit("HOLD: unexpected runtime path "+name)
        source=c.source_of(a)
        if any(p.is_symlink() for p in source.rglob("*")):raise SystemExit("HOLD: source symlink")
        disk=shutil.disk_usage(BASE)
        if disk.free<8*1024**3 or disk.used/disk.total>=.75:raise SystemExit("HOLD: storage")
        dest=Path(tempfile.mkdtemp(prefix="official-v22-",dir=BASE))/"source"
        shutil.copytree(source,dest,ignore=shutil.ignore_patterns("__pycache__","*.pyc"))
        for kind,name in changes:
            new=c.git("show",NEW+":"+name)
            if kind=="A":
                if (source/name).exists():raise SystemExit("HOLD: file collision "+name)
            else:
                baseline=c.git("show",old+":"+name);current=(source/name).read_bytes()
                if current!=baseline:
                    if name!="ct_v14_news_media.py":raise SystemExit("HOLD: local edit "+name)
                    # Preserve previously merged Oracle news-media modifications.
                    with tempfile.TemporaryDirectory(dir=BASE) as tmp:
                        p=Path(tmp)
                        for n,data in (("local",current),("base",baseline),("new",new)):
                            (p/n).write_bytes(data)
                        merged=subprocess.run(["git","merge-file","-p",str(p/"local"),str(p/"base"),str(p/"new")],capture_output=True,timeout=30)
                        if merged.returncode:raise SystemExit("HOLD: local news media merge conflict")
                        new=merged.stdout
            (dest/name).write_bytes(new)
        for f in dest.rglob("*.py"):compile(f.read_bytes(),str(f),"exec")
        tests=dest/".github/tests";tests.mkdir(parents=True,exist_ok=True)
        env=dict(os.environ,DRY_RUN="true",ENABLE_AI_MEDIA_API="false",PYTHONDONTWRITEBYTECODE="1",
                 CT_V15_NEWS_MOTION="true",CT_V15_TAMIL_NEWS="true")
        for name in ("official_visuals.py","creative_quality.py","news_transaction.py"):
            path=tests/name;path.write_bytes(c.git("show",NEW+":.github/tests/"+name))
            subprocess.run([sys.executable,str(path)],cwd=dest,env=env,check=True,timeout=90)
        subprocess.run([sys.executable,str(dest/"ct_v14_scheduler.py"),"--help"],cwd=c.LIVE,env=env,check=True,timeout=60,stdout=subprocess.DEVNULL)
        # Inspect real rights inventory without network, rendering or publishing.
        code=r'''
import sys,sqlite3,json
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from ct_v22_official_visuals import official_records,POSTER,OTHER
p=Path("data/v14_news.sqlite3")
with sqlite3.connect(p.resolve().as_uri()+"?mode=ro",uri=True) as db:
    links=db.execute("SELECT DISTINCT source_link FROM jobs WHERE status IN ('pending','preflight_wait','preparation_failed','waiting_source_photo')").fetchall()
ready=0
for (link,) in links:
    roles={r["role"] for r in official_records({"source_link":link})}
    if roles&POSTER and roles&OTHER:ready+=1
print(json.dumps({"pending_news_links":len(links),"registered_asset_candidates":ready,"held_missing_visual_approval":len(links)-ready,"actual_images_tested":False}))
'''
        subprocess.run([sys.executable,"-c",code,str(dest)],cwd=c.LIVE,env=env,check=True,timeout=60)
        prior_controller=controller.read_bytes()
        if prior_controller!=c.git("show",old+":ct_v20_production_controller.py"):
            raise SystemExit("HOLD: stable controller changed")
        new_controller=c.git("show",NEW+":ct_v20_production_controller.py")
        compile(new_controller,str(controller),"exec")
        if c.cron()!=before or c.read(c.ACT)!=a:raise SystemExit("HOLD: configuration changed")
        for name,data in (("previous-controller.py",prior_controller),("previous-activation.json",c.ACT.read_bytes()),("previous-policy.json",c.POLICY.read_bytes())):
            (dest.parent/name).write_bytes(data)
        stamp=datetime.now(timezone.utc).isoformat()
        c.atomic(controller,new_controller)
        c.save(c.POLICY,{"commit":NEW,"activated_at":stamp,"cleanup_apply":False})
        c.save(c.ACT,dict(a,source=str(dest),integrated_release=NEW,integrated_at=stamp,first_live_run_verified=False,verified_cleanup_mode="preview"))
        print("V22_OFFICIAL_VISUALS_LIVE; no random images; unapproved news held")
if __name__=="__main__":main()
