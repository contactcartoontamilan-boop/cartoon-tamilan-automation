"""Recognize only the exact previously reviewed local scheduler patch."""
import ast

DISK_GUARD = b'''        import shutil
        disk = shutil.disk_usage(Path("."))
        if disk.used / disk.total >= 0.80:
            raise ValueError("Storage protection: disk usage >= 80%")
'''
V15_GUARD = b'''        if os.getenv("CT_V15_AUTO_LOCAL_SCENES", "").lower() == "true":
            from ct_v15_auto_scenes import disk_guard
            disk_guard(folder.parent if folder.parent.is_dir() else Path.cwd())
'''

def scheduler_guard_reconciled(original, local, candidate):
    if local.count(DISK_GUARD)!=1 or local.replace(DISK_GUARD,b"",1)!=original:
        return False
    if candidate.count(DISK_GUARD+V15_GUARD)!=1:
        return False
    try:
        # Check exact placement before preparing new media, not cached queues.
        for source,block in ((local,DISK_GUARD),(candidate,DISK_GUARD+V15_GUARD)):
            text=source.decode()
            fn=next(n for n in ast.parse(text).body if isinstance(n,ast.FunctionDef) and n.name=="_prepare_bundle")
            segment="\n".join(text.splitlines()[fn.lineno-1:fn.end_lineno]).encode()+b"\n"
            if block+b"        preview = prepare_image_posts(" not in segment:return False
        return True
    except (SyntaxError,UnicodeError,StopIteration):
        return False

if __name__=="__main__":
    original=b'def _prepare_bundle():\n    if True:\n        pass\n    else:\n        preview = prepare_image_posts()\n'
    local=original.replace(b'        preview',DISK_GUARD+b'        preview')
    candidate=local.replace(DISK_GUARD,DISK_GUARD+V15_GUARD)
    assert scheduler_guard_reconciled(original,local,candidate)
    assert not scheduler_guard_reconciled(original,local+b'# unknown edit\n',candidate)
    assert not scheduler_guard_reconciled(original,local,local)
    from pathlib import Path
    actual=Path(__file__).with_name("ct_v14_scheduler.py").read_bytes()
    assert actual.count(DISK_GUARD+V15_GUARD)==1, "Actual scheduler differs from tested fixture"
    local_shape=actual.replace(V15_GUARD,b"",1)
    original_shape=local_shape.replace(DISK_GUARD,b"",1)
    assert scheduler_guard_reconciled(original_shape,local_shape,actual)
    print("EXACT_SCHEDULER_GUARD_TEST_PASS")
