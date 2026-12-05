"""Exercise live Windows file locks across processes using simulated capture endpoints."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0,str(Path(__file__).parent/'paired-wifi'))
from shared_microphone import SharedMicrophone, primary_capability, try_lock


class Core:
    def __init__(self):
        self.defaults=['physical-console','physical-media','physical-comms']
        self.writes=[]

    def default(self,flow,role):
        assert flow==1
        return self.defaults[role]

    def set_default(self,identifier,role):
        self.writes.append((role,identifier))
        self.defaults[role]=identifier


def child_lease(state):
    controller=SharedMicrophone(state,False)
    controller.publish_lease(True)
    print('active',flush=True)
    sys.stdin.readline()
    os._exit(0)


def run(state):
    core=Core()
    before=core.defaults.copy()
    rolling=SharedMicrophone(state,True)
    primary=SharedMicrophone(state,False)
    with (state/'running.lock').open('a+b') as guard:
        assert try_lock(guard)
        # A stale successful status must never masquerade as a compatible process.
        (state/'status.json').write_text('{"mediaBuild":39,"sharedMicrophone":1}',encoding='utf8')
        rolling.apply(core,(), 'virtual',True)
        assert rolling.deferred and not core.writes
        core.defaults[:]=['old-v36-microphone']*3
        rolling.restore(core)
        assert core.defaults==['old-v36-microphone']*3 and not core.writes
        # The old host would restore its own original defaults as it exits.
        core.defaults[:]=before
        with primary_capability(state,False):
            child=subprocess.Popen([sys.executable,__file__,'hold',str(state)],stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True)
            try:
                assert child.stdout.readline().strip()=='active'
                rolling.apply(core,(),'virtual',True)
                assert not rolling.deferred and core.defaults==['virtual']*3
                rolling.restore(core)
                assert core.defaults==['virtual']*3
                primary.apply(core,(),'replacement-virtual',True)
                assert core.defaults==['replacement-virtual']*3
                primary.restore(core)
                assert core.defaults==['replacement-virtual']*3
                child.communicate('\n',timeout=5)
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait()
            core.defaults[1]='user-picked-device'
            rolling.apply(core,(),'replacement-virtual',False)
            assert core.defaults==[before[0],'user-picked-device',before[2]]
            assert not (state/'audio-owners'/'capture.json').exists()
            assert not list((state/'audio-owners').glob('*.lease'))
    # An alias alone can take ownership, then return all original roles.
    before=core.defaults.copy()
    rolling.apply(core,(),'virtual',True)
    assert not rolling.deferred and core.defaults==['virtual']*3
    rolling.restore(core)
    assert core.defaults==before


if __name__=='__main__':
    if len(sys.argv)>1:
        child_lease(Path(sys.argv[2]))
    else:
        with tempfile.TemporaryDirectory() as folder:
            run(Path(folder))
        print('Verified v36 coexistence, live capability, two-process ownership, crashed lease, endpoint replacement and per-role restore; simulated audio only.')
