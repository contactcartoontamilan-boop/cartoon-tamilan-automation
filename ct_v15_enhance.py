"""Optional CPU neural upscaling through the isolated vision environment."""
import hashlib
from pathlib import Path
import subprocess
import tempfile
from PIL import Image,ImageOps,ImageEnhance,ImageFilter

STACK=Path.home()/"ct-ai/free-stack"

def enhanced(path):
    path=Path(path)
    py=STACK/"vision-venv/bin/python"
    model=STACK/"fsrcnn-source/models/FSRCNN_x2.pb"
    proof=STACK/"fsrcnn-model.sha256"
    if not (py.is_file() and model.is_file() and proof.is_file()):
        return path
    try:
        model_hash=hashlib.sha256(model.read_bytes()).hexdigest()
        if proof.read_text().split()[0]!=model_hash:return path
        key=hashlib.sha256(path.read_bytes()+model_hash.encode()).hexdigest()[:20]
        cache=path.parent/"enhanced"
        cache.mkdir(exist_ok=True)
        dest=cache/(key+".png")
        def valid(p):
            with Image.open(p) as im:
                im.load()
                return im.size==(1024,1024)
        if dest.exists() and valid(dest):return dest
        from ct_v15_auto_scenes import disk_guard
        disk_guard(cache)
        code="""import cv2,sys
cv2.setNumThreads(1)
a=cv2.imread(sys.argv[1],cv2.IMREAD_COLOR)
assert a is not None and a.shape==(512,512,3)
sr=cv2.dnn_superres.DnnSuperResImpl_create()
sr.readModel(sys.argv[2]);sr.setModel('fsrcnn',2)
assert cv2.imwrite(sys.argv[3],sr.upsample(a))
"""
        with tempfile.TemporaryDirectory(dir=cache) as d:
            candidate=Path(d)/"image.png"
            subprocess.run([str(py),"-c",code,str(path),str(model),str(candidate)],check=True,timeout=35,capture_output=True)
            if not valid(candidate):return path
            candidate.replace(dest)
        return dest
    except (OSError,ValueError,IndexError,subprocess.SubprocessError):
        return path
