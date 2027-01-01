"""One import-only process for quick re-joins. Never recycle a used media process."""
from __future__ import annotations

import asyncio
import contextlib
import os
from pathlib import Path
import subprocess
import sys
import time

from .windows import memory_sample

PROJECT = Path(__file__).resolve().parents[1]


async def launch(module, waiting=False):
    python = Path(sys.executable).with_name("python.exe")
    if not python.is_file():
        python = Path(sys.executable)
    pipe = asyncio.subprocess.PIPE
    flags = 0
    if os.name=="nt":
        priority = subprocess.BELOW_NORMAL_PRIORITY_CLASS if waiting else subprocess.ABOVE_NORMAL_PRIORITY_CLASS
        flags = subprocess.CREATE_NO_WINDOW | priority
    binary = sys._base_executable if os.name=='nt' else str(python)
    return await asyncio.create_subprocess_exec(binary,"-B","-u","-m",module,
        cwd=PROJECT,creationflags=flags,stdin=pipe,stdout=pipe,
        stderr=None if os.getenv("DIANNOW_DIAG") else asyncio.subprocess.DEVNULL,
        env=dict(os.environ,__PYVENV_LAUNCHER__=str(python),OPENBLAS_NUM_THREADS="1",OMP_NUM_THREADS="1",
                 PYTHONUTF8="1",PYTHONNOUSERSITE="1",OPENCV_LOG_LEVEL="ERROR",
                 DIANNOW_WAIT_FOR_SESSION="1" if waiting else "0"))


async def release(proc):
    """The unpublished process has never received a selection or a media frame."""
    if proc.returncode is not None:
        return
    with contextlib.suppress(OSError,RuntimeError):
        proc.stdin.close()
    try:
        await asyncio.wait_for(proc.wait(),1.3)
    except TimeoutError:
        with contextlib.suppress(OSError,ProcessLookupError):
            proc.kill()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(proc.wait(),1.)


class Reserve:
    # No child at boot. After a real first frame, keep at most one process
    # blocked on stdin, for at most a short grace period past the last viewer.
    def __init__(self,host):
        self.host = host
        self.job = self.idle = self.entry = None
        self.closed = False
        self.barrier = 0
        self.deferred = self.recovered_at = None
        self.changed = asyncio.Event()

    def allowed(self):
        return (not self.closed and not self.host.halt.is_set() and self.host.guard.mode=="control"
                and not self.host.power.active and not self.host.power.parked)

    def start(self,module):
        if self.job is not None or not self.allowed() or module not in ("engine.worker","tests.feed"):
            return
        # A prepared worker measured 48 MB. Leave space for the active
        # viewer, the system and another startup even before the first claim.
        self.recovered_at = None
        if memory_sample().get("freeMB",0)<640:
            self.deferred = module
            return
        self.deferred = None
        self.changed.clear()
        self.job = asyncio.create_task(self.keep(module,self.barrier))

    def recover(self, now):
        # A low-memory first frame used to disable the spare until the next
        # login. Require a sustained recovery, and a still-authorized viewer.
        if self.deferred is None or self.job is not None:
            return
        active = any(s.can_send() and s.video.accepted and s.video.worker_module==self.deferred
                     and s.selected in ("desktop","window") for s in tuple(self.host.sessions.values()))
        if not self.allowed() or not active:
            self.deferred = self.recovered_at = None
        elif memory_sample().get("freeMB",0)<768:
            self.recovered_at = None
        elif self.recovered_at is None:
            self.recovered_at = now
        elif now-self.recovered_at>=8:
            self.start(self.deferred)

    def discard(self):
        self.deferred = self.recovered_at = None
        self.barrier += 1
        self.changed.set()

    async def keep(self,module,epoch):
        offered = False
        process = None
        try:
            process = await launch(module,True)
            if epoch!=self.barrier or not self.allowed():
                return
            self.entry = module,process,epoch
            offered = True
            self.idle = None
            while self.entry and self.allowed() and self.barrier==epoch and process.returncode is None:
                if memory_sample().get("freeMB",0)<480:
                    self.deferred,self.recovered_at = module,None
                    break
                if any(s.can_send() for s in tuple(self.host.sessions.values())):
                    self.idle = None
                elif self.idle is None:
                    self.idle = time.monotonic()
                elif time.monotonic()-self.idle>=18:
                    break
                try:
                    await asyncio.wait_for(self.changed.wait(),3.)
                except TimeoutError:
                    continue
                break
        except (OSError,RuntimeError):
            pass  # An unavailable spare must never prevent a regular login.
        finally:
            # take() can also run while the timer is completing.
            if offered and self.entry is None:
                process = None
            self.entry = None
            try:
                if process is not None:
                    await release(process)
            finally:
                self.job = self.idle = None

    def take(self,module):
        if not self.entry or not self.allowed():
            return None
        prepared,process,epoch = self.entry
        if prepared!=module or epoch!=self.barrier or process.returncode is not None:
            return None
        try:
            process.stdin.write(b"Y")
        except (OSError,RuntimeError):
            self.discard()
            return None
        self.entry = None
        # Resuming or recovering the same selection can use the spare too.
        # Only replenish it for a real viewer after RAM has recovered.
        self.deferred,self.recovered_at = module,None
        self.changed.set()
        return process

    async def close(self):
        self.closed = True
        self.discard()
        if self.job:
            await asyncio.gather(self.job,return_exceptions=True)
