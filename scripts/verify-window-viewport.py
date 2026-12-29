"""Verify native viewport sizing without moving a real window."""
from contextlib import nullcontext
import asyncio
from pathlib import Path
import sys
from threading import Lock
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parent/'paired-wifi'))
import window_viewport as viewport


def verify_fit(requested,available,expected):
    width,height=viewport.fitted_size(*requested,*available)
    assert (width,height)==expected
    assert width<=available[0] and height<=available[1]
    assert abs(width-height*requested[0]/requested[1])<=2


verify_fit((1800,2800),(1920,1032),(662,1032))
verify_fit((2800,1800),(1920,1032),(1604,1032))
verify_fit((2800,1800),(1280,1024),(1280,822))
verify_fit((1800,2800),(1080,1920),(1080,1680))
verify_fit((120,240),(1920,1032),(320,640))
assert viewport.fitted_size(390, 810, 1080, 2160, minimum_width=960) == (960, 1992)
assert viewport.fitted_size(420, 850, 800, 1080, minimum_width=1200) == (800, 1080)
wide, tall = viewport.fitted_size(960, 2800, 5000, 5000, minimum_width=3900)
assert wide == 3840 and tall % 2 == 0 and wide * tall <= 3840 * 2160


# A landscape viewer with a portrait ChatGPT surface on the primary screen.
assert viewport.aspect_correction((1280,720),(0,0,722,900),(1920,1032))==(1600,900)
assert viewport.aspect_correction((2560,1440),(0,0,722,900),(2560,1440))==(1600,900)
assert viewport.aspect_correction((2574,1447),(0,0,1294,1447),(2574,1447),(14,7))==(1294,727)
assert viewport.aspect_correction((1920,1080),(0,0,1920,1080),(1920,1080)) is None


def verify_phone_aspect():
    win = Windows(work_area=(0, 0, 3840, 2160))
    attached = [{'primary': True, 'attached': True, 'bounds': (0, 0, 3840, 2160), 'refresh': 60}]
    with patch.object(viewport, 'user', win), patch.object(viewport, 'identity', return_value='phone'), \
         patch.object(viewport, 'physical_pixels', nullcontext), patch.object(viewport, 'displays', return_value=attached):
        window = viewport.WindowPlacement(21, 'phone')
        try:
            for width, height in [(820, 2160), (2200, 840)]:
                window.resize(width, height, match_aspect=True)
                actual_width, actual_height = window.fitted_window_size
                assert abs(actual_width - actual_height * width / height) <= 2
        finally:
            window.close()


class Windows:
    def __init__(self, work_area=(0, 0, 1920, 1032), actual=(100, 100, 620, 780), *,
                 work_areas=None, zoomed=False, normal=None, alive=True, visible=True):
        self.placed=[]
        self.restored=[]
        self.shown=[]
        self.monitor_center=None
        self.work_area=work_area
        self.work_areas=work_areas or {}
        self.actual=actual
        self.normal=normal or actual
        self.zoomed=zoomed
        self.alive=alive
        self.visible=visible
        self.resize_override=None

    def MonitorFromPoint(self,center,mode):
        self.monitor_center=(center.x,center.y)
        assert mode==0
        if self.work_areas:
            for handle, area in self.work_areas.items():
                if area[0] <= center.x < area[2] and area[1] <= center.y < area[3]:
                    return handle
        return 7

    def GetMonitorInfoW(self,monitor,info):
        if self.work_areas and monitor in self.work_areas:
            area = self.work_areas[monitor]
        else:
            assert monitor==7
            area = self.work_area
        work=info._obj.work
        work.left,work.top,work.right,work.bottom=area
        return True

    def IsWindow(self,handle):
        return self.alive

    def IsWindowVisible(self,handle):
        return self.visible

    def IsZoomed(self,handle):
        return self.zoomed

    def IsIconic(self,handle):
        return False

    def ShowWindowAsync(self,handle,cmd):
        self.shown.append((handle,cmd))
        if cmd==3:
            self.zoomed=True
        elif cmd==4:
            self.zoomed=False
        return True

    def GetWindowPlacement(self,handle,placement):
        obj=placement._obj
        obj.show=3 if self.zoomed else 1
        x,y,width,height=self.normal
        obj.normal.left,obj.normal.top,obj.normal.right,obj.normal.bottom=x,y,x+width,y+height
        return True

    def GetWindowRect(self,handle,pointer):
        x,y,width,height=self.actual
        rect=pointer._obj
        rect.left,rect.top,rect.right,rect.bottom=x,y,x+width,y+height
        return True

    def SetWindowPlacement(self,handle,placement):
        self.restored.append(handle)
        obj=placement._obj
        self.actual=(obj.normal.left,obj.normal.top,obj.normal.right-obj.normal.left,obj.normal.bottom-obj.normal.top)
        self.zoomed=obj.show==3
        return True

    def SetWindowPos(self,handle,after,x,y,width,height,flags):
        self.last_flags=flags
        self.placed.append((x,y,width,height))
        self.actual=self.resize_override or self.placed[-1]
        self.resize_override=None
        return True


verify_phone_aspect()


def verify_tablet_uses_real_4k_workspace():
    attached = [
        {'primary': True, 'attached': True, 'bounds': (0, 0, 1920, 1080), 'refresh': 60},
        {'primary': False, 'attached': True, 'independent': True, 'name': 'workspace',
         'bounds': (1920, 0, 3840, 2160), 'refresh': 120},
    ]
    win = Windows(work_area=(1920, 0, 5760, 2160))
    with patch.object(viewport, 'user', win), patch.object(viewport, 'identity', return_value='tablet'), \
         patch.object(viewport, 'physical_pixels', nullcontext), patch.object(viewport, 'displays', return_value=attached):
        from window_scene import WindowSession
        smooth = viewport.WindowPlacement(25, 'tablet')
        try:
            event = {'width': 1280, 'height': 720, 'matchAspect': True}
            WindowSession.fit_window(smooth, event)
            assert smooth.fitted_window_size == (2560, 1440) and smooth.quality == '2k'
            assert WindowSession.workspace(smooth)['targetFps'] == 120
            placed = len(win.placed)
            WindowSession.fit_window(smooth, {**event, 'fps': 60})
            assert smooth.target_fps == 60 and len(win.placed) == placed
            shared = viewport.WindowPlacement(25, 'tablet')
            try:
                WindowSession.fit_window(shared, {**event, 'fps': 120})
                assert shared.target_fps == 120 and smooth.target_fps == 60
                assert not shared.fit_owner and len(win.placed) == placed
            finally:
                shared.close()
            WindowSession.fit_window(smooth, {**event, 'quality': '4k'})
            assert smooth.fitted_window_size == (3840, 2160)
            WindowSession.fit_window(smooth, {**event, 'quality': '2k'})
            assert smooth.fitted_window_size == (2560, 1440)
            attached[1]['refresh'] = 60
            WindowSession.fit_window(smooth, {**event, 'fps': 120})
            assert smooth.target_fps == 60, 'Never claim 120 Hz from a 60 Hz source'
            for invalid in ({'fps': True}, {'fps': 30}, {'quality': '8k'}):
                try:
                    WindowSession.fit_window(smooth, {**event, **invalid})
                except ValueError:
                    pass
                else:
                    raise AssertionError('Invalid window settings should be rejected')
            smooth.resize(1980, 1520, '2k', match_aspect=True)
            assert smooth.output == 'virtual' and smooth.fitted_window_size == (1874, 1440)
            placed_2k = len(win.placed)
            smooth.resize(1980, 1520, 'hd', match_aspect=True)
            assert smooth.fitted_window_size == (1874, 1440) and len(win.placed) == placed_2k
        finally:
            smooth.close()
        legacy = viewport.WindowPlacement(27, 'tablet')
        try:
            for quality in ('hd', 'auto'):
                legacy.resize(1980, 1520, quality, match_aspect=True)
                assert legacy.quality == '2k' and legacy.fitted_window_size == (1874, 1440)
        finally:
            legacy.close()
        window = viewport.WindowPlacement(26, 'tablet')
        try:
            for width, height in [(1080, 768), (817, 836)]:
                window.resize(width, height, '4k', match_aspect=True)
                actual = window.fitted_window_size
                assert window.output == 'virtual' and window.monitor_size == (3840, 2160)
                assert actual[1] == 2160 and abs(actual[0] - actual[1] * width / height) <= 2
                assert viewport.rendition_size(*actual, '4k') == actual
                window.resize(width, height, '2k', match_aspect=True)
                reduced = window.fitted_window_size
                assert min(reduced) == 1440 and abs(reduced[0] - reduced[1] * width / height) <= 2
                assert min(viewport.rendition_size(*actual, 'hd')) == 1440
        finally:
            window.close()


def verify_workspace_restore_on_missing_independent():
    primary_only = [{'primary': True, 'attached': True, 'bounds': (0, 0, 1920, 1080), 'refresh': 60}]
    with_workspace = primary_only + [
        {'primary': False, 'attached': True, 'independent': True, 'name': 'workspace',
         'bounds': (1920, 0, 3840, 2160), 'refresh': 60},
    ]
    calls = {'displays': 0, 'restored': 0}

    def dynamic_displays():
        calls['displays'] += 1
        return primary_only if calls['restored'] == 0 else with_workspace

    def fake_restore():
        calls['restored'] += 1
        return True

    win = Windows(work_area=(1920, 0, 5760, 2160))
    with patch.object(viewport, 'user', win), patch.object(viewport, 'identity', return_value='resume'), \
         patch.object(viewport, 'physical_pixels', nullcontext), \
         patch.object(viewport, 'displays', side_effect=dynamic_displays), \
         patch.object(viewport, '_try_restore_workspace', side_effect=fake_restore):
        window = viewport.WindowPlacement(29, 'resume')
        try:
            window.resize(1080, 768, '4k', match_aspect=True)
            assert calls['restored'] == 1
            assert window.output == 'virtual' and window.monitor_size == (3840, 2160)
        finally:
            window.close()


verify_tablet_uses_real_4k_workspace()
verify_workspace_restore_on_missing_independent()

win=Windows()
with patch.object(viewport,'user',win),patch.object(viewport,'identity',return_value='window'), \
     patch.object(viewport,'physical_pixels',nullcontext), \
     patch.object(viewport,'get_window_dpi',return_value=0), \
     patch.object(viewport,'displays',return_value=[{'primary':True,'virtual':False,'attached':True,
                                                    'bounds':(0,0,1920,1080),'refresh':60}]):
    window=viewport.WindowPlacement(12,'window')
    window.resize(1800,2800)
    window.resize(962,1028)
    assert len(win.placed)==1, 'Small viewport jitter must not resize the native window'
    assert window.fit_owner and window.fitted_window_size==(960,1032)
    win.actual=(480,0,1240,1032)
    window.resize(1800,2800)
    assert len(win.placed)==2 and window.fitted_window_size==(960,1032)
    second=viewport.WindowPlacement(12,'window')
    second.resize(2800,1800)
    window.resize(1200,600)
    assert len(win.placed)==2
    assert second.output==window.output=='desktop'
    assert second.fitted_window_size==(960,1032) and not second.fit_owner and not window.fit_owner
    window.close()
    assert win.actual==(480,0,960,1032) and len(win.placed)==2 and win.restored==[]
    second.close()
    assert win.actual==(100,100,620,780)
assert win.monitor_center==(960,540)
assert win.placed==[(480,0,960,1032),(480,0,960,1032),(100,100,620,780)]
assert window.output=='desktop' and window.target_fps==60


win = Windows((-1920, 16, 0, 1048), (-1820, 100, 620, 780))
with patch.object(viewport,'user',win), patch.object(viewport,'identity',return_value='window'), \
     patch.object(viewport,'physical_pixels',nullcontext), \
     patch.object(viewport,'get_window_dpi',return_value=120) as dpi, \
     patch.object(viewport,'displays',return_value=[{'primary':True,'virtual':False,'attached':True,
                                                    'bounds':(-1920,0,1920,1080),'refresh':60}]):
    window = viewport.WindowPlacement(17,'window')
    window.resize(1800,2800)
    dpi.assert_called_once_with(17)
    window.resize(1400,760)
    dpi.assert_called_once_with(17)
    window.close()
assert win.monitor_center == (-960,540)
assert win.placed == [(-1560,16,1200,1032), (-1660,152,1400,760), (-1820,100,620,780)]
assert win.actual == (-1820,100,620,780)


win = Windows((1920,0,5760,2160))
win.resize_override=(3032,0,2156,2186)
with patch.object(viewport,'user',win), patch.object(viewport,'identity',return_value='window'), \
     patch.object(viewport,'physical_pixels',nullcontext), \
     patch.object(viewport,'get_window_dpi',return_value=144), \
     patch.object(viewport,'displays',return_value=[{'primary':False,'virtual':True,'independent':True,
                                                    'attached':True,'bounds':(1920,0,3840,2160),'refresh':60}]):
    window=viewport.WindowPlacement(18,'window')
    window.resize(1636,2186,'4k')
    assert len(win.placed)==2 and win.placed[0]==win.placed[1]
    placed_width,placed_height=window.fitted_window_size
    assert (placed_width,placed_height)==(1616,2160)
    assert abs(placed_width/placed_height - 1636/2186)<.001
    window.close()
assert win.actual==(3530,690,620,780)
assert len(win.placed)==3 and win.placed[-1]==(3530,690,620,780)


def verify_restore_maximized_origin_and_stale():
    attached = [
        {'name': '\\\\.\\DISPLAY1', 'primary': True, 'attached': True, 'bounds': (0, 0, 1920, 1080), 'refresh': 60},
        {'name': '\\\\.\\DISPLAY2', 'primary': False, 'attached': True, 'bounds': (-1920, 0, 1920, 1080), 'refresh': 60},
        {'name': '\\\\.\\DISPLAY3', 'primary': False, 'attached': True, 'independent': True, 'virtual': True,
         'bounds': (1920, 0, 3840, 2160), 'refresh': 120},
    ]
    work_areas = {1: (0, 0, 1920, 1040), 2: (-1920, 0, 0, 1040), 3: (1920, 0, 5760, 2160)}

    # Maximized window on secondary physical display restores to original display and re-maximizes.
    win = Windows(actual=(-1920, 0, 1920, 1040), normal=(-1720, 80, 1200, 800), zoomed=True, work_areas=work_areas)
    with patch.object(viewport, 'user', win), patch.object(viewport, 'identity', return_value='max-origin'), \
         patch.object(viewport, 'physical_pixels', nullcontext), patch.object(viewport, 'displays', return_value=attached):
        window = viewport.WindowPlacement(31, 'max-origin')
        window.resize(1280, 720, '2k', match_aspect=True)
        assert window.output == 'virtual' and not win.zoomed and win.actual[0] >= 1920
        window.close()
    assert win.actual == (-1720, 80, 1200, 800)
    assert win.zoomed and win.shown[-1] == (31, 3)

    # Window starting on virtual screen falls back to primary physical screen on close.
    win = Windows(actual=(2200, 200, 1000, 700), work_areas=work_areas)
    with patch.object(viewport, 'user', win), patch.object(viewport, 'identity', return_value='from-virtual'), \
         patch.object(viewport, 'physical_pixels', nullcontext), patch.object(viewport, 'displays', return_value=attached):
        window = viewport.WindowPlacement(32, 'from-virtual')
        window.resize(1280, 720, '2k', match_aspect=True)
        window.close()
    assert win.actual == (460, 170, 1000, 700)

    # Stale identity, destroyed window, and hidden window must not be moved on close.
    for reason in ('identity', 'destroyed', 'hidden'):
        current_id = ['alive-id']
        win = Windows(actual=(100, 100, 620, 780), work_areas=work_areas)
        with patch.object(viewport, 'user', win), patch.object(viewport, 'identity', side_effect=lambda _: current_id[0]), \
             patch.object(viewport, 'physical_pixels', nullcontext), patch.object(viewport, 'displays', return_value=attached):
            window = viewport.WindowPlacement(33, 'alive-id')
            window.resize(1280, 720, '2k', match_aspect=True)
            before_close = (len(win.placed), len(win.restored), len(win.shown), win.actual)
            if reason == 'identity':
                current_id[0] = 'reused-hwnd'
            elif reason == 'destroyed':
                win.alive = False
            else:
                win.visible = False
            window.close()
        assert (len(win.placed), len(win.restored), len(win.shown), win.actual) == before_close


def verify_extended_pool_isolation():
    import extended_pool

    attached = [
        {'name': '\\\\.\\DISPLAY1', 'primary': True, 'attached': True, 'bounds': (0, 0, 1920, 1080), 'refresh': 60},
        {'name': '\\\\.\\DISPLAY4', 'primary': False, 'attached': True, 'independent': True, 'virtual': True,
         'bounds': (1920, 0, 2560, 1440), 'refresh': 60},
    ]
    work_areas = {1: (0, 0, 1920, 1040), 4: (1920, 0, 4480, 1440)}
    restore_calls = 0

    def fake_restore():
        nonlocal restore_calls
        restore_calls += 1
        return True

    win = Windows(actual=(100, 100, 620, 780), work_areas=work_areas)
    with patch.object(viewport, 'user', win), patch.object(viewport, 'identity', return_value='primary-app'), \
         patch.object(viewport, 'physical_pixels', nullcontext), patch.object(viewport, 'displays', return_value=attached), \
         patch.object(viewport, '_try_restore_workspace', side_effect=fake_restore), \
         patch.object(extended_pool, 'reserved_names', return_value={'\\\\.\\DISPLAY4'}):
        window = viewport.WindowPlacement(34, 'primary-app')
        try:
            window.resize(1280, 720, '2k', match_aspect=True)
            assert restore_calls == 0
            assert window.output == 'desktop'
            assert viewport.centered_on(win.actual, (0, 0, 1920, 1080))
        finally:
            window.close()

    # Window already on a leased extended display must not be claimed or moved.
    win = Windows(actual=(2100, 100, 800, 600), work_areas=work_areas)
    with patch.object(viewport, 'user', win), patch.object(viewport, 'identity', return_value='on-extended'), \
         patch.object(viewport, 'physical_pixels', nullcontext), patch.object(viewport, 'displays', return_value=attached), \
         patch.object(viewport, '_try_restore_workspace', side_effect=fake_restore), \
         patch.object(extended_pool, 'reserved_names', return_value={'\\\\.\\DISPLAY4'}):
        try:
            viewport.WindowPlacement(35, 'on-extended')
        except ValueError:
            pass
        else:
            raise AssertionError('Window on a leased extended screen must not be claimed')
        assert win.placed == [] and (35, 'on-extended') not in viewport.WindowPlacement.claimed

    # Window moved onto a leased extended display after claim must not be hijacked on resize or close.
    win = Windows(actual=(100, 100, 620, 780), work_areas=work_areas)
    with patch.object(viewport, 'user', win), patch.object(viewport, 'identity', return_value='moved-to-ext'), \
         patch.object(viewport, 'physical_pixels', nullcontext), patch.object(viewport, 'displays', return_value=attached), \
         patch.object(viewport, '_try_restore_workspace', side_effect=fake_restore), \
         patch.object(extended_pool, 'reserved_names', return_value={'\\\\.\\DISPLAY4'}):
        window = viewport.WindowPlacement(36, 'moved-to-ext')
        win.actual = (2100, 100, 800, 600)
        try:
            window.resize(1280, 720, '2k', match_aspect=True)
        except ValueError:
            pass
        else:
            raise AssertionError('Window moved onto a leased extended screen must not be hijacked')
        assert restore_calls == 0 and win.placed == []
        window.close()
        assert win.actual == (2100, 100, 800, 600) and win.placed == []


verify_restore_maximized_origin_and_stale()
verify_extended_pool_isolation()


def verify_temporary_workspace():
    """Use real window sizing and temporary-mode code, never an OS mode change."""
    import quiet_workspace as temp
    from window_scene import WindowSession
    def mode(w,h,angle=0,hz=30):
        return SimpleNamespace(x=800,y=0,width=w,height=h,orientation=angle,frequency=hz,bits=32)
    portrait=mode(1440,2560,1)
    visible=(800,0,1440,2560)
    assert temp.same_geometry(portrait,visible,(800,0,2560,1440),2)
    assert temp.same_geometry(portrait,visible,visible,2)
    assert not temp.same_geometry(portrait,visible,(799,0,2560,1440),2)
    assert not temp.same_geometry(portrait,visible,(800,0,2560,1440),1)
    assert not temp.same_geometry(mode(800,600),(800,0,800,600),(800,0,600,800),1)
    primary=dict(name='main',primary=True,attached=True,virtual=True,independent=True,bounds=(0,0,800,600),refresh=30)
    active=[mode(800,600)]
    calls=[]
    def display():
        return dict(name='vdd',virtual=True,independent=True,primary=False,attached=True,
                    refresh=active[0].frequency,bounds=temp.spec(active[0])[:4])
    def outputs():
        return [primary,display()]
    def inspect(name):
        assert name=='vdd'
        return temp.Output(display(),('target','source','panel'),active[0],{'main':(800,600)})
    def submit(name,change,*,test):
        assert name=='vdd'
        if not test:
            calls.append(temp.spec(change)[2:4])
            active[0]=change
        return True
    ui=Windows()
    closed=[True]
    owner=SimpleNamespace(wifi_readonly=False,wifi_closed_lid=lambda:closed[0])
    desk=SimpleNamespace(owner=owner,quiet_quality='480',_quiet_2k_channel=None)
    session=WindowSession.__new__(WindowSession)
    session.__dict__.update(desktop=desk,stream=None,disposed=False)
    event=dict(width=390,height=844,matchAspect=True,quality='2k')
    from contextlib import ExitStack
    with ExitStack() as stack:
        for obj,key,value in (
            (viewport,'physical_pixels',nullcontext),(viewport,'user',ui),(viewport,'identity',lambda _:42),
            (viewport,'displays',outputs),(viewport,'monitor_work_area',lambda bounds:tuple(bounds)),
            (temp,'physical_pixels',nullcontext),(temp,'inspect',inspect),(temp,'submit',submit),
            (temp,'supported_modes',lambda _: [mode(768,1366,1),mode(1440,2560,1),mode(2560,1440),mode(1080,1920,1),mode(1920,1080)])):
            stack.enter_context(patch.object(obj,key,value))
        place=viewport.WindowPlacement(21,42)
        try:
            session.fit_owned(place,event)
            assert not calls and place.monitor_size==(800,600)
            desk.quiet_quality='1440'
            session.fit_owned(place,event)
            assert not calls, 'a claimed quality without an explicit ordered-channel grant must not switch'
            desk._quiet_2k_channel=object()
            closed[0]=False
            session.fit_owned(place,event)
            assert not calls
            closed[0]=True
            session.fit_owned(place,event)
            assert calls==[(1440,2560)] and place.fitted_window_size==(1182,2560), (calls,place.fitted_window_size)
            session.fit_owned(place,event)
            assert len(calls)==1
            # A rate change alone can require a new VDD mode. Unavailable
            # refreshes must fall back without claiming a faster source.
            for requested, offered, selected in (
                (60, (120,30,60), 60), (120, (30,120,60), 120),
                (60, (90,30,120), 30), (120, (60,90,30), 90),
                (60, (120,90), 90), (15, (60,30,120), 30),
            ):
                desk.quiet_fps=requested
                choices=[mode(1440,2560,1,hz) for hz in offered]
                with patch.object(temp,'supported_modes',return_value=choices):
                    count=len(calls)
                    session.fit_owned(place,event)
                    assert active[0].frequency==place.source_fps==selected, (requested,offered,active[0])
                    assert place.target_fps==min(requested,selected)
                    session.fit_owned(place,event)
                    assert len(calls)<=count+1, 'Repeated fits must not reapply an unchanged mode'
            del desk.quiet_fps
            session.fit_owned(place,dict(event,width=1280,height=720))
            assert calls[-1]==(2560,1440) and place.fitted_window_size==(2560,1440)
            desk.quiet_quality='480'
            session.fit_owned(place,event)
            assert calls[-1]==(800,600) and place.monitor_size==(800,600)
            desk.quiet_quality='1440'
            session.fit_owned(place,event)
            assert calls[-1]==(1440,2560)
            closed[0]=False
            owner.wifi_access_allowed=lambda:False
        finally:
            place.close()
        assert calls[-1]==(800,600) and primary['bounds']==(0,0,800,600)
        assert active[0].frequency==30
        closed[0]=True
        owner.wifi_access_allowed=lambda:True
        owner.quiet_power=SimpleNamespace(mode='fake_off')
        ch=SimpleNamespace(label='input',ordered=True,readyState='open')
        desk.primary_input=ch
        desk.closed=desk.input_retired=False
        desk.quiet_transport_ready=lambda:True
        desk._quiet_2k_channel=None
        desk.quiet_quality='480'
        reader=viewport.WindowPlacement(21,42)
        phone=dict(width=1126,height=1798,matchAspect=True,phone=True,mobileRead=True,quality='2k')
        try:
            session.fit_owned(reader,phone)
            assert calls[-1]==(800,600),'A winFit alone cannot authorize a switch'
            reader.allow_reading=lambda:session.allow_reading(ch)
            ch.ordered=False
            session.fit_owned(reader,phone)
            assert calls[-1]==(800,600)
            ch.ordered=True
            session.fit_owned(reader,phone)
            assert calls[-1]==(768,1366) and reader.fitted_window_size==(520,830), (calls,reader.fitted_window_size)
            assert viewport.rendition_size(520,830,quiet_quality='480')==(480,766)
            desk.primary_input=None
            session.fit_owned(reader,phone)
            assert calls[-1]==(800,600)
            desk.primary_input=ch
            session.fit_owned(reader,phone)
            assert calls[-1]==(768,1366)
            desk.quiet_quality='1440'
            desk._quiet_2k_channel=ch
            session.fit_owned(reader,phone)
            assert calls[-1]==(1440,2560)
        finally:
            reader.close()
        assert calls[-1]==(800,600)
        # The same logical window must survive tier changes on a small VDD.
        stable=viewport.WindowPlacement(21,42)
        stable.allow_layout=lambda:session.allow_reading(ch)
        try:
            for w,h in ((1080,720),(440,894),(996,1018)):
                for tier in ('480','576','1080','1440','480'):
                    desk.quiet_quality=tier
                    desk._quiet_2k_channel=None if tier=='480' else ch
                    session.fit_owned(stable,dict(event,width=w,height=h,browserFit=True))
                    assert stable.fitted_window_size==(w,h), (tier,stable.fitted_window_size)
                    assert max(stable.monitor_size)==(2560 if tier=='1440' else 1920)
            # A native app with a 640 px minimum width still gets a portrait
            # canvas, not a clipped center or a 640x880 letterboxed image.
            stable.resize(490,944,match_aspect=True)
            ui.resize_override=(1000,500,640,880)
            session.fit_owned(stable,dict(event,width=440,height=880,browserFit=True))
            assert stable.fitted_window_size==(640,1280),stable.fitted_window_size
            count=len(ui.placed)
            session.fit_owned(stable,dict(event,width=440,height=880,browserFit=True))
            assert len(ui.placed)==count
            ch.ordered=False
            session.fit_owned(stable,dict(event,browserFit=True))
            assert calls[-1]==(800,600)
            ch.ordered=True
        finally:
            stable.close()
        assert calls[-1]==(800,600)
        # An unrelated change is never overwritten on exit.
        lease=temp.TemporaryMode()
        lease.apply(display(),False,lambda:True)
        active[0]=mode(1920,1080)
        assert not lease.restore() and calls[-1]==(2560,1440)
        assert not any(temp.eligible(dict(display(),**reject)) for reject in
                       [dict(primary=True),dict(virtual=False),dict(mirrored=True),dict(independent=False)])
    print('PASS: explicit quiet-mode portrait, landscape, 480p restore, lid and stale display protection')


verify_temporary_workspace()


def verify_private_app_fit():
    from window_scene import WindowSession
    from contextlib import ExitStack
    main=dict(name='main',primary=True,attached=True,virtual=False,bounds=(0,0,1024,768),refresh=60)
    original=(110,60,620,540)
    ui=Windows(work_area=(0,0,1024,720),actual=original)
    owner=SimpleNamespace(wifi_readonly=False,wifi_closed_lid=lambda:True,sessions=[])
    desk=SimpleNamespace(owner=owner,quiet_quality='1080',_quiet_2k_channel=object(),quiet_window_pixels=False)
    session=WindowSession.__new__(WindowSession)
    session.__dict__.update(desktop=desk,stream=None,disposed=False)
    event=dict(width=480,height=720,browserFit=True,matchAspect=True,windowPixels=True)
    with ExitStack() as stack:
        for key,value in (('physical_pixels',nullcontext),('user',ui),('identity',lambda _:42),
                          ('displays',lambda:[main]),('_reserved_extended_names',set)):
            stack.enter_context(patch.object(viewport,key,value))
        place=viewport.WindowPlacement(21,42)
        try:
            session.fit_owned(place,event)
            assert place.fitted_window_size==(480,720),'winFit cannot grant a larger surface'
            desk.quiet_window_pixels=True
            for tier,w,h in (('576',576,864),('1080',1080,1620),('1440',1440,2160)):
                desk.quiet_quality=tier
                session.fit_owned(place,event)
                assert place.fitted_window_size==(w,h), (tier,place.fitted_window_size)
                assert place.monitor_size==(1024,768) and place.output=='desktop'
                assert ui.actual[0]>=0 and ui.actual[1]>=0
                assert viewport.rendition_size(w,h,quiet_quality=tier)==(w,h)
            session.fit_owned(place,dict(event,width=960,height=540))
            assert place.fitted_window_size==(2560,1440) and ui.last_flags&0x0400
            with patch.object(viewport,'capture_padding',lambda *_:(14,7)):
                session.fit_owned(place,dict(event,width=960,height=540))
                assert ui.actual==(0,0,2574,1447) and place.fitted_window_size==(2560,1440)
            session.fit_owned(place,dict(event,windowZoom=150))
            assert place.fitted_window_size==(960,1440)
            owner.sessions=[SimpleNamespace(closed=False)]
            session.fit_owned(place,event)
            assert place.fitted_window_size==(480,720),'second viewer revokes enlargement'
            owner.sessions=[]
            owner.wifi_closed_lid=lambda:False
            session.fit_owned(place,event)
            assert place.fitted_window_size==(480,720)
            owner.wifi_closed_lid=lambda:True
            desk.quiet_quality='480'
            session.fit_owned(place,event)
            assert place.fitted_window_size==(480,720) and not ui.last_flags&0x0400
            desk.quiet_quality='1440'
            session.fit_owned(place,event)
            assert place.fitted_window_size==(1440,2160)
        finally:
            place.close()
        assert ui.actual==original and main['bounds']==(0,0,1024,768)
    main['bounds']=(0,0,1920,1080)
    ui=Windows(work_area=(0,0,1920,1032),actual=original)
    with ExitStack() as stack:
        for key,value in (('physical_pixels',nullcontext),('user',ui),('identity',lambda _:42),
                          ('displays',lambda:[main]),('_reserved_extended_names',set)):
            stack.enter_context(patch.object(viewport,key,value))
        stack.enter_context(patch.object(viewport,'WINDOW_RESIZE_TIMEOUT',.02))
        place=viewport.WindowPlacement(21,42)
        try:
            for enlarged in (False,True):
                desk.quiet_window_pixels=enlarged
                ui.resize_override=(100,20,722,900)
                session.fit_owned(place,dict(event,width=1280,height=720))
                assert place.fitted_window_size==(1600,900), place.fitted_window_size
                assert ui.actual==(160,66,1600,900)
                before=len(ui.placed)
                session.fit_owned(place,dict(event,width=1280,height=720))
                assert len(ui.placed)==before,'Repeated fit should leave the corrected window alone'
        finally:
            place.close()
        assert ui.actual==original
    print('PASS: landscape correction, app fit, 480p reset, closed-lid checks and original window restore')


verify_private_app_fit()


async def verify_still():
    def synthetic():
        return SimpleNamespace(latest=np.zeros((8, 12, 4), np.uint8), serial=0, captured=0.1,
                               lock=Lock(), placement=SimpleNamespace(target_fps=60), closed=False)
    first, second = synthetic(), synthetic()
    frames=viewport.NativeWindowFrames(session_id='test', settle_refresh=.04, refresh_interval=.08)
    frames.attach(first)
    delivered=await asyncio.wait_for(frames.next_frame(first), 1)
    assert delivered.opaque['windowVideo'] and delivered.opaque['sessionId']=='test'
    assert delivered.opaque['windowFresh']
    assert not delivered.opaque['windowRefresh']
    # The source never publishes again, but the same pixels are transmitted
    # as a fresh IDR even when neither the mouse nor the window moves.
    refreshed=await asyncio.wait_for(frames.next_frame(first), 1)
    assert refreshed.opaque['windowRefresh'] and refreshed.width==12 and not refreshed.opaque['windowFresh']
    assert (refreshed.to_ndarray() == delivered.to_ndarray()).all()
    frames.attach(second)
    assert not frames.request_refresh(first) and frames.request_refresh(second)
    assert (await asyncio.wait_for(frames.next_frame(second), 1)).opaque['windowRefresh']

async def verify_idle_cadence():
    pixels=np.arange(7*13*4,dtype=np.uint8).reshape(7,13,4)
    pixels.setflags(write=False)
    source=SimpleNamespace(latest=pixels,serial=0,captured=0.1,lock=Lock(),
                           placement=SimpleNamespace(target_fps=60),closed=False)
    frames=viewport.NativeWindowFrames(settle_refresh=5, idle_interval=.03)
    frames.attach(source)
    first=await asyncio.wait_for(frames.next_frame(source),1)
    assert (first.height,first.width)==(6,12)
    assert first.planes[0].buffer_ptr==pixels.ctypes.data
    assert np.array_equal(first.to_ndarray(),pixels[:6,:12])
    for _ in range(3):
        repeat=await asyncio.wait_for(frames.next_frame(source),.3)
        assert not repeat.opaque['windowRefresh'] and repeat.planes[0].buffer_ptr==pixels.ctypes.data
        assert not repeat.opaque['windowFresh']
    assert (frames.fresh_frames,frames.repeated_frames)==(1,3)
    source.latest=np.zeros_like(pixels)
    source.serial+=1
    frames.wake()
    resumed=await asyncio.wait_for(frames.next_frame(source),.3)
    assert not resumed.opaque['windowRefresh'] and not resumed.to_ndarray().any()
    assert frames.fresh_frames==2
    source.serial+=1
    assert not (await frames.next_frame(source)).opaque['windowRefresh']

    relay=viewport.NativeWindowFrames(relayed=True,settle_refresh=5,idle_interval=.03)
    relay.attach(source)
    await relay.next_frame(source)
    try:
        await asyncio.wait_for(relay.next_frame(source),.12)
    except TimeoutError:
        pass
    else:
        raise AssertionError('A relayed window emitted extra idle traffic')
    source.serial+=1
    assert not (await relay.next_frame(source)).opaque['windowRefresh']

async def verify_window_quality():
    source=SimpleNamespace(latest=np.zeros((2880,1440,4),np.uint8),serial=1,captured=.1,lock=Lock(),
                           placement=SimpleNamespace(target_fps=60,quality='4k'),closed=False)
    frames=viewport.NativeWindowFrames(settle_refresh=5)
    frames.attach(source)
    high=await frames.next_frame(source)
    assert (high.width,high.height)==(1440,2880)
    source.placement.quality='hd'
    frames.wake()
    standard=await asyncio.wait_for(frames.next_frame(source),1)
    assert (standard.width,standard.height)==(1280,2560) and standard.opaque['windowRefresh']
    assert not standard.opaque['windowFresh']
    repeated=await asyncio.wait_for(frames.next_frame(source),1)
    assert repeated.planes[0].buffer_ptr==standard.planes[0].buffer_ptr
    source.placement.quality='4k'
    restored=await asyncio.wait_for(frames.next_frame(source),1)
    assert (restored.width,restored.height)==(1440,2880) and restored.opaque['windowRefresh']
    assert source.latest.shape==(2880,1440,4)


async def verify_scroll_cadence():
    # Consume as fast as the encoder can ask. Advance a synthetic clock to
    # the next WGC callback or timeout, whichever comes first.
    for rate, target, quality in ((30, 120, '2k'), (60, 60, '2k'), (120, 120, '2k'), (120, 60, '2k'),
                                  (60, 60, '4k'), (120, 120, '4k'), (120, 60, '4k')):
        width, height = viewport.WINDOW_QUALITY[quality]
        source = SimpleNamespace(latest=np.zeros((height, width, 4), np.uint8), serial=0, captured=0.,
                                 lock=Lock(), placement=SimpleNamespace(target_fps=target, source_fps=120, quality=quality), closed=False)
        clock = SimpleNamespace(now=0.)
        frames = viewport.NativeWindowFrames(clock=lambda: clock.now)
        frames.attach(source)

        async def next_event(waiter, timeout):
            waiter.close()
            arrival = (source.serial + 1) / rate if source.serial < rate else float('inf')
            if arrival > clock.now + timeout:
                clock.now += timeout
                raise TimeoutError
            source.serial += 1
            clock.now = source.captured = arrival

        with patch.object(asyncio, 'wait_for', next_event):
            expected = min(rate, target)
            for index in range(expected + 1):
                frame = await frames.next_frame(source)
                assert frame.opaque['capturedAt'] == index / expected, 'A repeat displaced an active capture'
                assert frame.opaque['fps'] == target and frame.opaque['windowFresh']
                assert (frame.width, frame.height) == (width, height)
                assert frame.planes[0].buffer_ptr == source.latest.ctypes.data
            assert (frames.fresh_frames, frames.repeated_frames) == (expected + 1, 0)
            # A stopped scroll still drains the encoder, then returns to idle.
            for remaining in (1, 0):
                assert not (await frames.next_frame(source)).opaque['windowFresh']
                assert frames.flush_remaining == remaining
            assert 1 < clock.now < 1.12
            frames.attach(source)
            await frames.next_frame(source)
            assert frames.flush_remaining == 2 and frames.capture_interval == 0, 'The new source needs its own codec drain'


async def verify_final_capture():
    clock = SimpleNamespace(now=0.)
    source = SimpleNamespace(latest=np.zeros((8, 12, 4), np.uint8), serial=0, captured=0.,
                             lock=Lock(), placement=SimpleNamespace(target_fps=60, source_fps=120), closed=False)
    frames = viewport.NativeWindowFrames(clock=lambda: clock.now)
    frames.attach(source)
    await frames.next_frame(source)
    # The gesture stops halfway through the next 60 fps slot. There will
    # never be another callback to deliver its final position.
    source.serial += 1
    source.captured = clock.now = 1 / 120
    source.latest = np.ones_like(source.latest)

    async def no_more_captures(waiter, timeout):
        waiter.close()
        clock.now += timeout
        raise TimeoutError

    with patch.object(asyncio, 'wait_for', no_more_captures):
        final = await frames.next_frame(source)
        assert final.opaque['windowFresh'] and final.to_ndarray().all()
        assert 1 / 60 <= clock.now < .020
        source.placement.target_fps = 120
        switched = await frames.next_frame(source)
        assert switched.opaque['fps'] == 120 and switched.opaque['windowRefresh']
        assert not switched.opaque['windowFresh'] and (frames.fresh_frames, frames.repeated_frames) == (2, 1)


async def verify_heartbeat():
    for relayed in (False,True):
        clock=SimpleNamespace(now=0.)
        async def advance(waiter,timeout):
            waiter.close()
            clock.now+=timeout
            raise TimeoutError
        stream=viewport.NativeWindowFrames(relayed=relayed,clock=lambda:clock.now)
        stream.quiet_quality='480'
        source=SimpleNamespace(latest=np.zeros((80,128,4),np.uint8),serial=1,captured=0.,
                               lock=Lock(),placement=SimpleNamespace(target_fps=60),closed=False)
        with patch.object(asyncio,'wait_for',advance):
            stream.attach(source)
            stream.request_refresh(source)
            first=await stream.next_frame(source)
            assert first.opaque['windowRefresh'] and first.opaque['windowFresh']
            for n in range(2):
                follow=await stream.next_frame(source)
                assert not follow.opaque['windowFresh'] and not follow.opaque['windowRefresh']
            assert .12<=clock.now<=.35
            for n in range(21):
                before=clock.now
                repeat=await stream.next_frame(source)
                assert not repeat.opaque['windowFresh'] and not repeat.opaque['windowRefresh']
                assert .99 <= clock.now-before <= 1.01
            assert clock.now>20
            clock.now+=.1
            source.serial+=1
            source.captured=clock.now
            source.latest=np.full_like(source.latest,77)
            changed=await stream.next_frame(source)
            assert changed.opaque['windowFresh'] and changed.to_ndarray()[0,0,0]==77
            assert clock.now==source.captured, 'Heartbeat delayed a new picture'
            stream.attach(None)
            assert await stream.next_frame(source) is None

async def verify_recovery():
    import windows_capture
    import window_scene as scene
    blank=np.full((140,240,4),255,np.uint8)
    drawn=blank.copy()
    drawn[30:60,60:200,:3]=40
    assert scene.blank_preview(blank) and scene.blank_preview(np.zeros_like(blank))
    assert not scene.blank_preview(drawn)
    drawn[:,:,3]=0
    assert not scene.blank_preview(drawn), 'BGRX content is not a transparent empty window'
    placement=SimpleNamespace(close=lambda:None)
    with patch.object(windows_capture,'NativeWindowsCapture'), patch.object(windows_capture.WindowsCapture,'start_free_threaded'), patch.object(scene,'identity',return_value=(2,3)):
        source=scene.WindowSource(1,(2,3),placement)
        old=source.capture
        old.frame_handler(SimpleNamespace(frame_buffer=blank,timespan=1),None)
        def draw(hwnd,ident):
            old.frame_handler(SimpleNamespace(frame_buffer=drawn,timespan=2),None)
        with patch.object(scene,'WindowSource',return_value=source),patch.object(scene,'request_paint',side_effect=draw) as paint:
            assert scene.open_selected_window(1,(2,3),placement,None,lambda:True) is source
            paint.assert_called_once()
        assert source.serial==2 and not scene.blank_preview(source.latest)
        with patch.object(scene,'identity',return_value=(4,5)):
            assert not source.renew_capture()
        assert source.renew_capture() and source.capture is not old
        old.frame_handler(SimpleNamespace(frame_buffer=blank,timespan=3),None)
        old.closed_handler()
        assert not source.closed and source.serial==2 and not scene.blank_preview(source.latest)
        source.capture.frame_handler(SimpleNamespace(frame_buffer=drawn,timespan=2),None)
        assert source.serial==3
        source.close()

async def verify_mapped_capture():
    import weakref
    import windows_capture
    import window_scene

    # Exercise the installed wrapper's real padded-row conversion, without
    # constructing a native session, touching a window or reading a display.
    placement = SimpleNamespace(target_fps=60, quality='4k', close=lambda: None)
    with patch.object(windows_capture, 'NativeWindowsCapture'), \
         patch.object(windows_capture.WindowsCapture, 'start_free_threaded'):
        source = window_scene.WindowSource(1, (2, 3), placement)
    frames = viewport.NativeWindowFrames()
    frames.attach(source)
    try:
        backing = np.arange(7 * 64, dtype=np.uint8)
        owner = weakref.ref(backing)
        native = SimpleNamespace(bytes_per_row=64, buffer_view=backing.data.toreadonly)
        source.capture.on_frame_arrived(native, backing.nbytes, 13, 7, [], 1)
        source.capture.on_frame_arrived(native, backing.nbytes, 13, 7, [], 1)
        assert source.serial == 1 and source.duplicate_frames == 1
        frame = await frames.next_frame(source)
        assert frame.planes[0].buffer_ptr == backing.ctypes.data
        assert frame.planes[0].line_size == 64 and not source.latest.flags.writeable
        expected = backing.reshape(7, 16, 4)[:6, :12].copy()
        del backing, native
        # A callback-only backend must still snapshot its borrowed storage.
        borrowed = np.full((7, 13, 4), 11, np.uint8)
        source.capture.frame_handler(SimpleNamespace(frame_buffer=borrowed), None)
        assert source.serial == 2
        borrowed.fill(0)
        assert (source.latest == 11).all() and not source.latest.flags.writeable
        source.capture.frame_handler(SimpleNamespace(frame_buffer=borrowed, timespan=0), None)
        borrowed[0, 0, 0] = 5
        source.capture.frame_handler(SimpleNamespace(frame_buffer=borrowed, timespan=0), None)
        assert source.serial == 4 and source.latest[0, 0, 0] == 5, 'Missing timestamps must not hide a small change'
    finally:
        frames.attach(None)
        source.close()
    assert owner() is not None and np.array_equal(frame.to_ndarray(), expected)
    del frame
    assert owner() is None, 'A retired mapped texture remained pinned'


asyncio.run(verify_still())
asyncio.run(verify_idle_cadence())
asyncio.run(verify_window_quality())
asyncio.run(verify_scroll_cadence())
asyncio.run(verify_final_capture())
asyncio.run(verify_heartbeat())
asyncio.run(verify_recovery())
asyncio.run(verify_mapped_capture())
print('Verified 2K/4K window placement, mapped BGRA lifetime, 60/120 fps pacing, duplicate timestamps, final updates and relay isolation.')
