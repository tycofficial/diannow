"""Original-screen defaults and DXGI selection; no real display changes."""
import ctypes
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType,SimpleNamespace
from unittest.mock import patch

import display_target as display


def monitor(name,virtual=False,primary=False,attached=True):
    return {'name':name,'title':name,'virtual':virtual,'primary':primary,
            'attached':attached,'bounds':[0,0,1920,1080],'refresh':60}


physical=monitor('physical',primary=True)
secondary=monitor('secondary')
virtual=monitor('virtual',virtual=True,primary=True)
assert display.select_capture_display([virtual,physical]) is physical
assert display.select_capture_display([virtual,secondary],'original') is secondary
assert display.select_capture_display([virtual,physical],'broken') is physical
assert display.select_capture_display([virtual,physical],'virtual') is virtual
assert display.select_capture_display([{**virtual,'attached':False},physical],'virtual') is physical
assert display.select_capture_display([{**physical,'attached':False},secondary,virtual]) is secondary
for items in [[virtual],[{**physical,'attached':False},virtual],[{**physical,'bounds':[0,0,0,0]},virtual],[]]:
    try:display.select_capture_display(items)
    except RuntimeError as error:assert 'physical desktop' in str(error)
    else:raise AssertionError('Default must never capture a virtual monitor implicitly')

# Installing/preparing a virtual display must not silently select it. Only
# the explicit viewer command owns set_preference('virtual').
with patch('display_clone.ensure_clone') as clone,patch.object(display,'displays',lambda:[physical,virtual]),patch.object(display,'set_preference') as selected:
    display.activate_virtual()
    clone.assert_called_once_with(120)
    selected.assert_not_called()
with patch('display_clone.describe',return_value={'mirrored':True,'targets':[
        {'source':physical['name'],'virtual':False,'refresh':60},
        {'source':physical['name'],'virtual':True,'refresh':120}]}):
    targets=display.mirror_targets([dict(physical),dict(virtual)])
    paired=next(item for item in targets if item['virtual'])
    assert paired['captureName']==physical['name'] and paired['refresh']==120 and paired['sourceHz']==60


main = monitor('display1', primary=True)
workspace = {**monitor('display2'), 'bounds':[1920,0,1440,2560], 'refresh':120}
workspace_alias = {**workspace, 'name':'display6', 'virtual':True}
mirror_alias = monitor('display5', virtual=True)
mixed_paths = {'mirrored':False, 'targets':[
    {'source':'display1','virtual':False,'refresh':60},
    {'source':'display1','title':'VDD by MTT','virtual':True,'refresh':120},
    {'source':'display2','title':'VDD by MTT','virtual':True,'refresh':120},
]}
with patch('display_clone.describe', return_value=mixed_paths):
    mixed = display.mirror_targets([workspace, main, workspace_alias, mirror_alias])
    assert display.select_capture_display(mixed) is main
    assert display.select_capture_display(mixed, 'virtual') is mirror_alias
    assert display.select_capture_display(mixed, 'adaptive') is workspace
    for invalid in ([main,mirror_alias], [workspace,{**workspace,'name':'other'}]):
        try:display.select_capture_display(invalid,'adaptive')
        except RuntimeError:pass
        else:raise AssertionError('An adaptive request needs one identified independent output')
    assert mirror_alias['mirrored'] and mirror_alias['captureName'] == 'display1'
    assert main['mirrored'] and main['sourceHz'] == 60 and main['mirrorHz'] == 120
    assert [item for item in mixed if item.get('independent')] == [workspace]
    assert workspace['virtual'] and workspace['attached'] and not workspace.get('mirrored')
    assert workspace['bounds'] == [1920,0,1440,2560]
    assert not workspace_alias['attached']

    # A VDD source can already be labeled virtual in GDI. Keep it separate
    # even when Windows has no distinct adapter row for the mirrored target.
    virtual_workspace = monitor('display2', virtual=True)
    physical_desktop = monitor('display1', primary=True)
    mixed = display.mirror_targets([virtual_workspace, physical_desktop])
    alias = display.select_capture_display(mixed, 'virtual')
    assert alias is not virtual_workspace and alias['captureName'] == 'display1'
    assert virtual_workspace['independent'] and virtual_workspace['attached']

with patch('display_clone.describe', side_effect=OSError):
    raw = monitor('display5', virtual=True)
    assert display.mirror_targets([raw]) == [raw] and not raw.get('independent')


class Description(ctypes.Structure):
    _fields_=[('DeviceName',ctypes.c_wchar*32),('AttachedToDesktop',ctypes.c_bool)]


class Output:
    def __init__(self,name,attached=True):self.name=name;self.attached=attached
    def GetDesc(self,ptr):ptr._obj.DeviceName=self.name;ptr._obj.AttachedToDesktop=self.attached


io=ModuleType('dxcam.util.io');dxgi=ModuleType('dxcam._libs.dxgi')
io.enum_dxgi_adapters=lambda:['first','second']
io.enum_dxgi_outputs=lambda adapter:[Output('virtual'),Output('physical',False)] if adapter=='first' else [Output('physical')]
dxgi.DXGI_OUTPUT_DESC=Description
with TemporaryDirectory(prefix='display-target-test-') as directory,patch.object(display,'STATE',Path(directory)):
    path=Path(directory)/'display-preference.json'
    assert display.get_preference()=='original'
    for value in ['{broken','null','[]','42','"virtual"','{}','{"mode":"nonsense"}']:
        path.write_text(value,encoding='utf-8');assert display.get_preference()=='original'
    display.set_preference('original');assert display.get_preference()=='original'
    display.set_preference('virtual','adaptive');assert display.get_preference()=='adaptive'
    display.set_preference('original')
    with patch.object(display,'displays',lambda:[virtual,physical]),patch.dict('sys.modules',{'dxcam.util.io':io,'dxcam._libs.dxgi':dxgi}):
        selected,adapter,output=display.capture_target()
        assert selected is physical and (adapter,output)==(1,0),'Skip detached duplicate DXGI outputs'
        display.set_preference('virtual')
        selected,adapter,output=display.capture_target()
        assert selected is virtual and (adapter,output)==(0,0)
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(display.set_preference,['original','virtual']*25))
    assert json.loads(path.read_text(encoding='utf-8'))['mode'] in ['original','virtual']
    assert not list(Path(directory).glob('*.tmp'))
    try:display.set_preference('other')
    except ValueError:pass
    else:raise AssertionError('Invalid preference must fail')

print('Physical default, mirrored desktop with an independent virtual workspace, disconnected display filtering, atomic preferences and DXGI selection verified. All display enumeration was mocked.')
