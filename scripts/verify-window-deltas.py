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
