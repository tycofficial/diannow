"""One import-only process for quick re-joins. Never recycle a used media process."""
from __future__ import annotations

import asyncio
import contextlib
import os
from pathlib import Path
import subprocess
import sys
import threading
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


class _ColdSlot:
    __slots__ = ("module","owner","epoch","guard_epoch","deadline","verify",
                 "process","task","ready","changed","cancelled","claimed","revoked")

    def __init__(self,module,owner,epoch,guard_epoch,deadline,verify):
        self.module = module
        self.owner = owner
        self.epoch = epoch
        self.guard_epoch = guard_epoch
        self.deadline = deadline
        self.verify = verify
        self.process = None
        self.task = None
        self.ready = asyncio.Event()
        self.changed = asyncio.Event()
        self.cancelled = False
        self.claimed = False
        self.revoked = False


class Reserve:
    # No child at boot. After a real first frame, keep at most one process
    # blocked on stdin, for at most a short grace period past the last viewer.
    # For the first cold paired join only, one round-bound waiting process may
    # overlap with initial engine.session import under the same safety gates.
    def __init__(self,host):
        self.host = host
        self.job = self.idle = self.entry = None
        self.cold = None
        self._retiring = set()
        self.closed = False
        self.closing = asyncio.Event()
        self.barrier = 0
        self.deferred = self.recovered_at = None
        self.changed = asyncio.Event()

    def allowed(self):
        return (not self.closed and not self.host.halt.is_set() and self.host.guard.mode=="control"
                and not self.host.power.active and not self.host.power.parked)

    def _guard_epoch(self):
        return getattr(getattr(self.host,"guard",None),"epoch",None)

    def _cold_valid(self,slot):
        return (self.cold is slot and not slot.cancelled and not slot.claimed
                and not slot.revoked
                and slot.epoch==self.barrier and self.allowed()
                and self._guard_epoch()==slot.guard_epoch
                and time.monotonic()<slot.deadline)

    def _track_cold(self,slot):
        task = slot.task
        if task is not None and not task.done():
            self._retiring.add(task)
            task.add_done_callback(self._retiring.discard)
        return task

    async def _cold_verified(self,slot,*,deadline=None):
        limit = slot.deadline if deadline is None else min(slot.deadline,deadline)
        if (slot.changed.is_set() or self.closing.is_set()
                or not self._cold_valid(slot) or time.monotonic()>=limit):
            return False
        if slot.verify is None:
            return True
        loop = asyncio.get_running_loop()
        check = loop.create_future()

        def finish(ok):
            if not check.done():
                check.set_result(ok)

        def probe():
            ok = False
            try:
                ok = bool(slot.verify())
            except Exception:
                ok = False
            finally:
                with contextlib.suppress(RuntimeError):
                    loop.call_soon_threadsafe(finish,ok)

        try:
            threading.Thread(target=probe,name="diannow-cold-verify",daemon=True).start()
        except RuntimeError:
            return False

        changed = asyncio.create_task(slot.changed.wait())
        closing = asyncio.create_task(self.closing.wait())
        try:
            while not check.done():
                if slot.changed.is_set() or self.closing.is_set() or not self._cold_valid(slot):
                    return False
                left = min(limit,slot.deadline)-time.monotonic()
                if left<=0:
                    return False
                done,_ = await asyncio.wait((check,changed,closing),timeout=min(.25,left),
                                            return_when=asyncio.FIRST_COMPLETED)
                if changed in done or closing in done:
                    return False
                if check in done:
                    break
        finally:
            if not check.done():
                check.cancel()
            for waiter in (changed,closing):
                if not waiter.done():
                    waiter.cancel()
            await asyncio.gather(changed,closing,return_exceptions=True)

        if (check.cancelled() or slot.changed.is_set() or self.closing.is_set()
                or not self._cold_valid(slot) or time.monotonic()>=min(limit,slot.deadline)):
            return False
        ok = check.result()
        if not ok:
            slot.revoked = True
            return False
        return True

    def _retire_cold(self,slot):
        if not slot.claimed:
            slot.cancelled = True
        if self.cold is slot:
            self.cold = None
        slot.changed.set()
        slot.ready.set()
        return self._track_cold(slot)

    def has_cold(self,owner):
        slot = self.cold
        return bool(owner is not None and slot is not None and slot.owner==owner and self._cold_valid(slot))

    def start_cold(self,module,owner,*,verify=None,lifetime=12.):
        if (owner is None or self.job is not None or self.entry is not None
                or not self.allowed()
                or module not in ("engine.worker","tests.feed")):
            return False
        if self.cold is not None:
            if self._cold_valid(self.cold):
                return False
            self._retire_cold(self.cold)
        if memory_sample().get("freeMB",0)<640:
            return False
        deadline = time.monotonic()+max(.05,float(lifetime))
        slot = _ColdSlot(module,owner,self.barrier,self._guard_epoch(),deadline,verify)
        self.cold = slot
        slot.task = asyncio.create_task(self._keep_cold(slot))
        self._track_cold(slot)
        return True

    def cancel_cold(self,owner):
        slot = self.cold
        if owner is None or slot is None or slot.owner!=owner:
            return None
        return self._retire_cold(slot)

    async def _keep_cold(self,slot):
        process = None
        launcher = None
        try:
            if not await self._cold_verified(slot) or not self._cold_valid(slot):
                return
            launcher = asyncio.create_task(launch(slot.module,True))
            waiter = asyncio.create_task(slot.changed.wait())
            closing = asyncio.create_task(self.closing.wait())
            try:
                while not launcher.done():
                    left = slot.deadline-time.monotonic()
                    if left<=0 or not self._cold_valid(slot):
                        break
                    done,_ = await asyncio.wait((launcher,waiter,closing),timeout=min(.25,left),
                                                return_when=asyncio.FIRST_COMPLETED)
                    if launcher in done:
                        break
                    if waiter in done or closing in done or not self._cold_valid(slot):
                        break
            finally:
                for task in (waiter,closing):
                    if not task.done():
                        task.cancel()
                await asyncio.gather(waiter,closing,return_exceptions=True)

            if not launcher.done():
                slot.cancelled = True
                if self.cold is slot:
                    self.cold = None
                slot.changed.set()
                slot.ready.set()
                if not self.closed and time.monotonic()<slot.deadline:
                    closing = asyncio.create_task(self.closing.wait())
                    try:
                        grace = min(1.5,max(.01,slot.deadline-time.monotonic()))
                        done,_ = await asyncio.wait((launcher,closing),timeout=grace,
                                                    return_when=asyncio.FIRST_COMPLETED)
                    finally:
                        if not closing.done():
                            closing.cancel()
                        await asyncio.gather(closing,return_exceptions=True)
                    if launcher in done and not launcher.cancelled() and launcher.exception() is None:
                        process = launcher.result()
                return

            process = launcher.result()
            if not await self._cold_verified(slot) or not self._cold_valid(slot) or process.returncode is not None:
                return
            if memory_sample().get("freeMB",0)<480:
                return
            if not self._cold_valid(slot) or process.returncode is not None:
                return
            slot.process = process
            slot.ready.set()
            while (self._cold_valid(slot) and slot.process is process
                   and process.returncode is None):
                if memory_sample().get("freeMB",0)<480:
                    break
                left = slot.deadline-time.monotonic()
                if left<=0:
                    break
                try:
                    await asyncio.wait_for(slot.changed.wait(),min(1.,left))
                except TimeoutError:
                    if not await self._cold_verified(slot):
                        break
                    continue
                break
        except (OSError,RuntimeError):
            pass
        finally:
            if not slot.claimed:
                slot.cancelled = True
            slot.process = None
            if self.cold is slot:
                self.cold = None
            slot.changed.set()
            slot.ready.set()
            if launcher is not None and not launcher.done():
                launcher.cancel()
                with contextlib.suppress(Exception,asyncio.CancelledError):
                    maybe = await launcher
                    if process is None and not slot.claimed:
                        process = maybe
            elif (launcher is not None and process is None and not slot.claimed
                  and not launcher.cancelled() and launcher.exception() is None):
                process = launcher.result()
            if slot.claimed:
                process = None
            if process is not None:
                await release(process)

    def _take_cold_slot(self,slot,module,owner,*,deadline=None):
        if (self.cold is not slot or slot.owner!=owner or slot.module!=module
                or slot.process is None or slot.process.returncode is not None
                or not self._cold_valid(slot)
                or (deadline is not None and time.monotonic()>=deadline)):
            return None
        process = slot.process
        try:
            process.stdin.write(b"Y")
        except (OSError,RuntimeError):
            self._retire_cold(slot)
            return None
        slot.claimed = True
        slot.process = None
        self.cold = None
        slot.changed.set()
        slot.ready.set()
        self._track_cold(slot)
        return process

    async def claim(self,module,owner=None,*,wait=2.):
        if owner is not None:
            slot = self.cold
            if slot is not None and slot.owner==owner and slot.module==module:
                until = min(slot.deadline,time.monotonic()+max(.05,float(wait)))
                try:
                    while self.cold is slot and not slot.ready.is_set() and self._cold_valid(slot):
                        left = until-time.monotonic()
                        if left<=0:
                            self._retire_cold(slot)
                            return None
                        try:
                            await asyncio.wait_for(slot.ready.wait(),min(.25,left))
                        except TimeoutError:
                            continue
                    if slot.revoked:
                        if self.cold is slot and not slot.claimed:
                            self._retire_cold(slot)
                        raise PermissionError()
                    if self.cold is not slot:
                        return None
                    if not self._cold_valid(slot) or time.monotonic()>=until:
                        self._retire_cold(slot)
                        return None
                    if slot.process is None:
                        self._retire_cold(slot)
                        return None
                    if not await self._cold_verified(slot,deadline=until):
                        if not slot.claimed:
                            self._retire_cold(slot)
                        if slot.revoked:
                            raise PermissionError()
                        return None
                    process = self._take_cold_slot(slot,module,owner,deadline=until)
                    if process is None and self.cold is slot and not slot.claimed:
                        self._retire_cold(slot)
                    return process
                except BaseException:
                    if self.cold is slot and not slot.claimed:
                        self._retire_cold(slot)
                    raise
            return None
        return self.take(module)

    def start(self,module):
        if (self.job is not None or self.cold is not None
                or not self.allowed() or module not in ("engine.worker","tests.feed")):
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
        if self.cold is not None:
            self._retire_cold(self.cold)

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
        self.closing.set()
        self.discard()
        tasks = set(self._retiring)
        if self.job:
            tasks.add(self.job)
        if self.cold and self.cold.task:
            tasks.add(self.cold.task)
        if tasks:
            await asyncio.gather(*tasks,return_exceptions=True)
