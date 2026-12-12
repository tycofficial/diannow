"""Exercise the clone-to-extend transition with new source names, without changing Windows."""
from unittest.mock import patch
import display_adaptive as adaptive
from display_target import DEVMODE


def mode(hz):
    record=DEVMODE()
    record.width,record.height,record.orientation,record.frequency,record.bits=2160,3840,1,hz,32
    return record


class Desktop:
    def __init__(self,reject=False):
        self.extended=False;self.applied=False;self.reject=reject;self.checked=[]
    def items(self):
        items=[dict(name='panel',virtual=False,attached=True,primary=True,bounds=[0,0,1920,1080],refresh=60)]
        if not self.extended:return items+[dict(name='old',virtual=True,attached=True,mirrored=True)]
        return items+[dict(name='old',virtual=True,attached=False),
                      dict(name='live',virtual=True,attached=True,primary=False,
                           bounds=[-2160,0,2160,3840] if self.applied else [-1920,0,1920,1080],refresh=60)]
    def SetDisplayConfig(self,a,b,c,d,flags):
        assert flags in (4|adaptive.APPLY,4|adaptive.VALIDATE)
        if flags&adaptive.APPLY:self.extended=True
        return 0
    def EnumDisplaySettingsW(self,name,number,ptr):
        assert self.extended and name=='live' and number==-1
        rec=ptr._obj
        rec.width,rec.height,rec.frequency,rec.x=1920,1080,60,-1920
        return True
    def ChangeDisplaySettingsExW(self,name,ptr,_,flag,unused):
        target=ptr._obj
        assert name=='live' and (target.x,target.y)==(-2160,0)
        if flag==2:
            self.checked.append(target.frequency)
            return -2 if self.reject or target.frequency==120 else 0
        assert flag==0 and target.frequency==60
        self.applied=True
        return 0


def enumerate_modes(name):
    assert name=='live'
    return [mode(60),mode(120)]


for reject in (False,True):
    os=Desktop(reject)
    with patch.object(adaptive,'paths',return_value='before'),patch.object(adaptive,'restore') as rollback, \
         patch.object(adaptive,'describe',return_value={'mirrored':True}),patch.object(adaptive,'api',os), \
         patch.object(adaptive,'displays',os.items),patch.object(adaptive,'supported_modes',enumerate_modes):
        if reject:
            try:adaptive.ensure_adaptive(2160,3840)
            except RuntimeError:pass
            else:raise AssertionError('Both modes were rejected')
            rollback.assert_called_once_with('before')
        else:
            result=adaptive.ensure_adaptive(2160,3840)
            assert result['name']=='live' and result['refresh']==60 and result['bounds']==[-2160,0,2160,3840]
            rollback.assert_not_called()
        assert os.checked==[120,60]

class Independent:
    def __init__(self, disturb=False):
        self.applied=False
        self.disturb=disturb
        self.history=[]
    def items(self):
        bounds = [1920,0,2560,1440] if self.applied else [1920,0,3840,2160]
        return [
            dict(name='panel',virtual=False,attached=True,primary=True,bounds=[0,0,1920,1080],refresh=60,
                 mirrored=True,sourceHz=60,mirrorHz=60 if self.applied and self.disturb else 30),
            dict(name='alias',virtual=True,attached=True,mirrored=True),
            dict(name='workspace',virtual=True,attached=True,independent=True,primary=False,bounds=bounds,
                 refresh=120 if self.applied else 60),
        ]
    def EnumDisplaySettingsW(self,name,index,ptr):
        assert name=='workspace' and index==-1
        entry=ptr._obj
        entry.x,entry.y,entry.width,entry.height=self.items()[-1]['bounds']
        entry.frequency=self.items()[-1]['refresh']
        return True
    def ChangeDisplaySettingsExW(self,name,ptr,window,flags,reserved):
        entry=ptr._obj
        assert name=='workspace' and (entry.x,entry.y,entry.width,entry.height)==(1920,0,2560,1440)
        assert entry.frequency==120 and flags in (2,0)
        self.history.append(flags)
        if flags==0:self.applied=True
        return 0


def two_k(name):
    assert name=='workspace'
    for hz in (60,120):
        record=mode(hz)
        record.width,record.height,record.orientation=2560,1440,0
        yield record


for changed_mirror in (False,True):
    windows=Independent(changed_mirror)
    with patch.object(adaptive,'paths',return_value='before'),patch.object(adaptive,'restore') as rollback, \
         patch.object(adaptive,'displays',windows.items),patch.object(adaptive,'api',windows), \
         patch.object(adaptive,'supported_modes',two_k),patch.object(adaptive.time,'sleep'):
        if changed_mirror:
            try:adaptive.ensure_adaptive(2560,1440)
            except RuntimeError:pass
            else:raise AssertionError('Changed mirror timing must cause rollback')
            rollback.assert_called_once_with('before')
        else:
            assert adaptive.ensure_adaptive(2560,1440)['refresh']==120
            assert adaptive.ensure_adaptive(2560,1440)['name']=='workspace'
            rollback.assert_not_called()
        assert windows.history==[2,0]

print('Verified rotated 4K, 2K at 120 Hz, unchanged clone timing, 60 Hz fallback and rollback on mocked Windows outputs.')
