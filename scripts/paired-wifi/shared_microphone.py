"""Coordinate Windows capture defaults across overlapping hosts in the same installation."""
from contextlib import contextmanager
import json
import msvcrt
import os
from pathlib import Path
import time
import uuid


def try_lock(file):
    file.seek(0)
    try:
        msvcrt.locking(file.fileno(),msvcrt.LK_NBLCK,1)
        return True
    except OSError:
        return False


def held(path):
    try:
        with path.open('r+b') as file:
            return not try_lock(file)
    except FileNotFoundError:
        return False


@contextmanager
def primary_capability(state,rolling):
    """A live kernel lock distinguishes current primary code from a v36 process."""
    if rolling:
        yield
        return
    path=Path(state)/'shared-primary.lock'
    path.touch(exist_ok=True)
    with path.open('r+b') as marker:
        if not try_lock(marker):
            raise OSError('Primary microphone coordinator is already running')
        marker.seek(1)
        marker.write(str(os.getpid()).encode('ascii'))
        marker.truncate()
        marker.flush()
        yield


def primary_process_alive(state,pid):
    marker=state/'shared-primary.lock'
    if type(pid) is not int or pid<=0 or not held(state/'running.lock') or not held(marker):
        return False
    try:
        with marker.open('rb',buffering=0) as file:
            file.seek(1)
            return file.read(20)==str(pid).encode('ascii')
    except OSError:
        return False


class SharedMicrophone:
    def __init__(self,state,rolling):
        self.state=Path(state)
        self.dir=self.state/'audio-owners'
        self.dir.mkdir(exist_ok=True)
        self.rolling=rolling
        self.file=self.dir/('mic-'+uuid.uuid4().hex+'.lease')
        self.lease=None
        self.deferred=False

    def legacy_primary(self):
        return self.rolling and held(self.state/'running.lock') and not held(self.state/'shared-primary.lock')

    def release_lease(self):
        if self.lease is not None:
            self.lease.close()
            self.lease=None
        # The next lock holder discards the inactive file while serialized.

    def publish_lease(self,enabled):
        if enabled and self.lease is None:
            lease=self.file.open('a+b')
            if not try_lock(lease):
                lease.close()
                raise OSError('Microphone lease unavailable')
            self.lease=lease
        elif not enabled:
            self.release_lease()

    def apply(self,core,capture,mic,enabled,closing=False):
        with (self.dir/'capture.lock').open('a+b') as guard:
            for attempt in range(100 if closing else 1):
                if try_lock(guard):
                    break
                if closing:time.sleep(.02)
            else:
                if closing:self.release_lease()
                return
            self.publish_lease(enabled)
            active=self.lease is not None
            for path in self.dir.glob('mic-*.lease'):
                if self.lease and path==self.file:continue
                if held(path):active=True
                else:path.unlink(missing_ok=True)
            self.deferred=self.legacy_primary()
            if self.deferred:
                return
            statefile=self.dir/'capture.json'
            try:record=json.loads(statefile.read_text(encoding='utf8'))
            except FileNotFoundError:record=None
            if active and mic:
                if not record or mic not in record['targets']:
                    if not record:
                        record={'defaults':[core.default(1,r) for r in range(3)],'targets':[]}
                    record['targets'].append(mic)
                    tmp=statefile.with_suffix('.tmp')
                    tmp.write_text(json.dumps(record),encoding='utf8')
                    os.replace(tmp,statefile)
                for role in range(3):
                    if core.default(1,role)!=mic:core.set_default(mic,role)
            elif not active and record:
                for role,previous in enumerate(record['defaults']):
                    if core.default(1,role) in record['targets']:core.set_default(previous,role)
                statefile.unlink(missing_ok=True)

    def restore(self,core):
        self.apply(core,(),None,False,closing=True)
