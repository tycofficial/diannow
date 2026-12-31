"""Smoke test the actual Windows GUI Python runtime without opening a screen."""
import asyncio
import json
import os
import sys
from pathlib import Path


async def run(report):
    from engine.frames import Profile
    from engine.layout import Target
    from engine.stream import Stream, is_idr
    os.environ["PRO_GENERATED_SIZE"] = "584x332"
    stream = Stream(lambda: True, lambda why: report.update(error=why))
    stream.worker_module = 'tests.feed'
    try:
        meta = await stream.select(Target("window"), Profile("480", 30))
        first = await asyncio.wait_for(stream.recv(), 3)
        second = await asyncio.wait_for(stream.recv(), 3)
        report.update(backend=meta["backend"], codec=meta["encoder"],
                      key=is_idr(bytes(first)), advancing=second.pts>first.pts)
    finally:
        stream.stop()
        await asyncio.wait_for(stream.shutdown, 5)
        report.update(released=not stream.active)


if __name__ == "__main__":
    assert Path(sys.executable).name.lower()=="pythonw.exe"
    result = dict(parent=Path(sys._base_executable).name)
    try:
        asyncio.run(run(result))
    except Exception as e:
        result["error"] = type(e).__name__
    folder = Path("reports") / "entry"
    folder.mkdir(exist_ok=True,parents=True)
    (folder/"status.json").write_text(json.dumps(result),encoding="utf8")
    if not (result.get("backend")=="Generated" and result.get("key") and result.get("advancing")
            and result.get("released") and not result.get("error")):
        raise SystemExit(1)
