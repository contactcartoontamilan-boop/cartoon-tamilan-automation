"""Verify the merged Oracle YouTube cooldown without an account or upload."""
import ast
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace

def check(path):
    source=Path(path).read_text(encoding="utf-8")
    tree=ast.parse(source)
    selected=[]
    for node in tree.body:
        if isinstance(node,ast.Assign) and any(isinstance(t,ast.Name) and t.id=="YOUTUBE_UPLOAD_LIMIT" for t in node.targets):
            selected.append(node)
        elif isinstance(node,(ast.FunctionDef,ast.ClassDef)) and node.name in {"_youtube_session_post","YouTubeGrantError"}:
            selected.append(node)
    if len(selected)!=3:raise ValueError("Missing YouTube cooldown implementation")
    upload=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=="_publish_youtube_video")
    if not any(isinstance(n,ast.Call) and isinstance(n.func,ast.Name) and n.func.id=="_youtube_session_post" for n in ast.walk(upload)):
        raise ValueError("Upload session bypasses cooldown")
    retries=[n for n in ast.walk(tree) if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=="auth_retry" for t in n.targets)]
    if not any(any(isinstance(n,ast.Name) and n.id=="YOUTUBE_UPLOAD_LIMIT" for n in ast.walk(x.value)) for x in retries):
        raise ValueError("Missing safe retry classification")
    calls=[]
    limited=SimpleNamespace(status_code=400,json=lambda:{"error":{"errors":[{"reason":"uploadLimitExceeded"}]}})
    ok=SimpleNamespace(status_code=200)
    def post(*a,**k):
        calls.append(1)
        return limited if len(calls)==1 else ok
    scope={"Path":Path,"requests":SimpleNamespace(post=post)}
    exec(compile(ast.Module(body=selected,type_ignores=[]),str(path),"exec"),scope)
    old=Path.cwd()
    with tempfile.TemporaryDirectory() as d:
        try:
            os.chdir(d)
            for _ in range(2):
                try:scope["_youtube_session_post"]("mock")
                except scope["YouTubeGrantError"] as e:
                    if str(e)!=scope["YOUTUBE_UPLOAD_LIMIT"]:raise
                else:raise AssertionError("Cooldown did not hold upload")
            if len(calls)!=1:raise AssertionError("Repeated provider call during cooldown")
            pause=Path("data/youtube_upload_cooldown.txt")
            if not pause.is_file():raise AssertionError("Cooldown not persisted")
            pause.write_text("0")
            if scope["_youtube_session_post"]("mock") is not ok or len(calls)!=2:
                raise AssertionError("Expired cooldown did not resume")
        finally:os.chdir(old)
    print("YOUTUBE_COOLDOWN_MOCK_PASS; no provider requests sent")

if __name__=="__main__":
    check(Path(sys.argv[1]).resolve())
