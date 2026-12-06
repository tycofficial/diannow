"""Check wire changes for a synthetic native Windows form, without capturing a screen."""
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parent/'paired-wifi'))
import window_scene as scene

src=scene.WindowSource.__new__(scene.WindowSource)
src.hwnd=1;src.ident=(10,20);src.closed=False;src.lock=threading.Lock()
src.serial=1;src.processed=-1;src.size=src.box=None;src.hashes={};src.nodes={}
src.model={};src.sent_nodes={};src.pending=[];src.scanned=0
src.latest=np.full((128,192,4),245,dtype='uint8')
controls={'current':{'name':'Count 0','role':'text','enabled':True,'paint':True,'r':[8,6,60,20]}}
src.tree=SimpleNamespace(scan=lambda *args:{k:dict(v) for k,v in controls.items()},entries={})
with patch.object(scene,'bounds',return_value=(60,80,192,128)),patch.object(scene,'identity',return_value=src.ident):
    first=src.changes()
    assert first['nodes']['current']['name']=='Count 0' and len(first['tiles'])==4
    assert all(tile[-1]=='#f5f5f5' for tile in first['tiles'])
    assert src.changes() is None
    controls['current']['name']='Count 1';src.scanned=0
    change=src.changes()
    assert list(change)==['nodes'] and change['nodes']['current']['name']=='Count 1'
    src.latest[100:110,150:160,:3]=20;src.serial+=1
    change=src.changes()
    assert list(change)==['tiles'] and len(change['tiles'])==1 and change['tiles'][0][:2]==[96,96]
    controls.clear();src.scanned=0
    assert src.changes()=={'remove':['current']}
print('Semantic changes, stable frames, isolated visual tiles and removed controls verified.')

# Window input can use the newer unordered lane for motion while the
# reliable release controls the final Windows pointer position.
src.placement=None;src.box=(50,60,192,128);src.drag=None
operations=[]
def pointer(hwnd,box,event,target=None):
    operations.append((event['kind'],event.get('x'),event.get('delta'),event.get('moveFinal'),target))
    return 81
with patch.object(scene,'bounds',return_value=src.box),patch.object(scene,'identity',return_value=src.ident),\
     patch.object(scene,'focus_window'),patch.object(scene,'pixel_action',side_effect=pointer):
    src.act(dict(kind='down',gesture=1,x=.1,y=.2))
    src.act(dict(kind='move',gesture=1,seq=3,x=.5,y=.2))
    src.act(dict(kind='move',gesture=1,seq=2,x=.4,y=.2))
    src.act(dict(kind='up',gesture=1,x=.8,y=.2))
    src.act(dict(kind='move',gesture=1,seq=4,x=.9,y=.2))
    assert [(kind,x) for kind,x,_,_,_ in operations]==[('down',.1),('move',.5),('up',.8)]
    assert operations[-1][-2:]==(True,81) and src.drag is None
    operations.clear()
    for seq,total in ((1,70),(4,270),(3,135),(5,270),(6,225)):
        src.act(dict(kind='scrollBy',seq=seq,total=total,x=.5,y=.5))
    assert [(kind,delta) for kind,_,delta,_,_ in operations]==[('scroll',70),('scroll',200),('scroll',-45)]
print('Window drag final position, discarded stale motion, and cumulative scroll checkpoints verified.')


class FirstFrame:
    def __init__(self, results, placement):
        self.closed=False
        self.placement=placement
        self.first=SimpleNamespace(wait=lambda _:next(self.results))
        self.results=iter(results)
        self.latest=np.zeros((2,2,4),dtype=np.uint8)

    def close(self):
        self.closed=True
        if self.placement:self.placement.close()


original=SimpleNamespace(closed=False)
original.close=lambda:setattr(original,'closed',True)
waiting, ready=FirstFrame([False,False],original),FirstFrame([True],original)
with patch.object(scene,'WindowSource',side_effect=[waiting,ready]) as create,patch.object(scene,'reveal_window') as reveal:
    assert scene.open_selected_window(1,(10,20),original,None,lambda:True) is ready
    reveal.assert_called_once_with(1,(10,20))
    assert waiting.closed and not original.closed and create.call_count==2
with patch.object(scene,'WindowSource',return_value=FirstFrame([True],None)),patch.object(scene,'reveal_window') as reveal:
    assert scene.open_selected_window(1,(10,20),None,None,lambda:True)
    reveal.assert_not_called()
with patch.object(scene,'WindowSource',return_value=FirstFrame([False],None)),patch.object(scene,'reveal_window') as reveal:
    try:
        scene.open_selected_window(1,(10,20),None,None,lambda:False)
    except ValueError:
        pass
    else:
        raise AssertionError('A cancelled selection must stop before raising the window')
    reveal.assert_not_called()
print('Covered-window retry raises only the selected current window, reopens capture once and preserves placement.')

async def verify_stale_terminal_scroll_and_ended_track():
    import asyncio
    import json

    session=scene.WindowSession.__new__(scene.WindowSession)
    replies=[]
    first=SimpleNamespace(act=lambda *_:operations.append('applied'),close=lambda:None)
    channel=SimpleNamespace(label='input',readyState='open',send=lambda message:replies.append(json.loads(message)))
    attach=[]
    session.__dict__.update(source=first,epoch=7,token='token',jobs=set(),
                            channel=channel,disposed=False,stream=SimpleNamespace(attach=attach.append),
                            desktop=SimpleNamespace(track=None,set_video_enabled=lambda on:replies.append(on),
                                                    input=SimpleNamespace(release_owner=lambda *args:None)),
                            keyboard_epoch=0,keyboard_owner='test/window',keyboard_reset=None,
                            task=None,motion_job=None,pool=SimpleNamespace(submit=lambda *args:None))
    async def queue(fun,*args):
        event=args[-1]
        assert isinstance(event['_arrived'],float) and event['_arrived']!=-500
        event['_arrived']-=.4
        fun(*args)
    session.run=queue
    operations.clear()
    packet=dict(type='winAct',kind='scrollBy',seq=1,total=270,x=.5,y=.5,id='t',window='token',_arrived=-500)
    assert session.dispatch(packet,channel)
    await asyncio.gather(*session.jobs)
    assert not operations and replies[0]['ok'] is True

    session.ended('模拟恢复')
    assert attach==[None] and session.source is None
    assert replies[1]=={'type':'windowDelta','window':'token','ended':True,'reason':'模拟恢复'}
    assert replies[2] is True


if __name__=='__main__':
    import asyncio
    asyncio.run(verify_stale_terminal_scroll_and_ended_track())
    print('Late reliable scroll tails are discarded and a stopped native track can safely return to desktop.')
