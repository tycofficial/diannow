import ctypes,time,threading
import remote_input as module

captured=[];batches=[]
def record(inputs):captured.extend(inputs);batches.append((time.perf_counter(),list(inputs)))
module.emit=record
foreground_probe=module.elevated_window
module.elevated_window=lambda hwnd:False
remote=module.RemoteInput()
remote.enabled=True
remote.apply({'type':'button','button':0,'down':True,'x':1,'y':0})
assert captured[-2].mi.dx==65535 and captured[-2].mi.dy==0
assert remote.buttons=={0}
remote.disable()
assert remote.buttons==set() and not remote.enabled
captured.clear();remote.apply({'type':'text','text':'中文A😀'})
assert len(captured)==10
assert [item.ki.dwFlags for item in captured]==[4,6]*5
captured.clear();batch_count=len(batches)
remote.apply({'type':'text','text':'甲\r\n😀\n乙\r丙'})
assert len(batches)==batch_count+7,'Each logical character streams in its own SendInput batch'
assert len(captured)==16
assert [(item.ki.wScan,item.ki.dwFlags) for item in captured if item.ki.dwFlags in [8,10]]==[(28,8),(28,10)]*3
unicode_units=[item.ki.wScan for item in captured if item.ki.dwFlags==4]
assert unicode_units==[ord('甲'),0xd83d,0xde00,ord('乙'),ord('丙')]
assert all(item.ki.dwFlags in [4,6,8,10] for item in captured)
captured.clear();batches.clear()
remote.apply({'type':'text','text':'diannow worktrees'})
assert len(batches)==17
assert [item.ki.wScan for item in captured if item.ki.dwFlags==4]==[ord(ch) for ch in 'diannow worktrees']
assert batches[4][0]-batches[3][0]>=.014,'Consecutive identical n must separate cleanly'
assert batches[15][0]-batches[14][0]>=.014,'Consecutive identical e must separate cleanly'
captured.clear();remote.apply({'type':'key','key':'a','modifiers':['Control']})
assert [(item.ki.wScan,item.ki.dwFlags) for item in captured]==[(29,8),(30,8),(30,10),(29,10)]
assert batches[-1][0]-batches[-2][0]>=.035
captured.clear();remote.apply({'type':'key','key':'Escape'})
assert [(item.ki.wScan,item.ki.dwFlags) for item in captured]==[(1,8),(1,10)]
captured.clear();remote.apply({'type':'key','key':'ArrowLeft'})
assert [(item.ki.wScan,item.ki.dwFlags) for item in captured]==[(75,9),(75,11)]
assert ctypes.sizeof(module.INPUT)==40

# Later no-op events must not erase a failed click before the viewer reads it.
complete=threading.Event();results=[]
def acknowledge(identifier,error):results.append((identifier,error));complete.set()
def fail_click(event):
    if event['type']=='button':raise OSError('mock click failed')
remote.apply=fail_click;remote.enabled=True
remote.submit({'type':'button','down':True,'id':1},acknowledge)
assert complete.wait(1);complete.clear()
assert remote.error=='mock click failed' and results[-1][1]=='mock click failed'
for kind in ['move','release']:
    remote.submit({'type':kind,'id':2},acknowledge)
    assert complete.wait(1);complete.clear()
    assert remote.error=='mock click failed'
remote.submit({'type':'key','id':3},acknowledge)
assert complete.wait(1);complete.clear()
assert remote.error is None and results[-1]==(3,None)

# A queue event that arrives after disconnect must not report a false success.
remote.enabled=False;remote.events.put(({'type':'key','id':4},acknowledge))
assert complete.wait(1)
assert results[-1][0]==4 and 'not connected' in results[-1][1]

original_process_integrity=module.process_integrity
module.elevated_window=foreground_probe
module.process_integrity=lambda pid:12288 if pid!=__import__('os').getpid() else 8192
assert 'higher Windows privileges' in module.input_failure(0,1,0)
module.process_integrity=lambda pid:8192
assert 'higher Windows privileges' not in module.input_failure(0,1,5)
module.process_integrity=original_process_integrity
module.elevated_window=lambda hwnd:False
print('Input checks passed: coordinates, release, Unicode with multiline batches, modifiers, Esc hold, extended scan codes, persistent failure diagnostics and disconnected acknowledgements. No desktop input was injected.')

# A phone releasing its controls must not release an iPad's held key.
other=module.RemoteInput();captured.clear()
other.apply({'type':'keyState','code':'ShiftLeft','down':True,'_owner':'ipad'})
other.apply({'type':'button','button':0,'down':True,'_owner':'phone'})
other.apply({'type':'release','_owner':'phone'})
assert 160 in other.pressed and not other.buttons
other.apply({'type':'keyState','code':'KeyA','down':True,'_owner':'ipad'})
other.release_owner('phone');assert other.pressed=={160,65}
other.release_owner('ipad');assert not other.pressed
other.apply({'type':'keyState','code':'ControlLeft','down':True,'_owner':'ipad'})
other.apply({'type':'keyState','code':'ControlLeft','down':True,'_owner':'phone'})
other.release_owner('phone');assert 162 in other.pressed
other.release_owner('ipad');assert not other.pressed
captured.clear()
for _ in range(10):other.apply({'type':'relative','dx':.2,'dy':.1,'_owner':'phone'})
assert sum(e.mi.dx for e in captured)==2 and sum(e.mi.dy for e in captured)==1
print('Cooperating viewers retain independent held keys/buttons, and trackpad motion preserves subpixel deltas.')

# App typing must never send a new key to an unrelated foreground app.
other.enabled=True
captured.clear()
window_owner='ipad/window'
no_check=lambda:None
def focus_lost():
    raise ValueError('Window lost focus')
other.apply_window_key({'code':'ShiftLeft','down':True},window_owner,no_check)
other.apply_window_key({'code':'KeyA','down':True},window_owner,no_check)
other.apply_window_key({'code':'KeyA','down':False},window_owner,no_check)
assert other.pressed=={160}
try:other.apply_window_key({'code':'KeyB','down':True},window_owner,focus_lost)
except ValueError:pass
else:raise AssertionError('A key was sent after window focus changed')
assert not other.pressed and len(captured)==4 and captured[-1].ki.dwFlags&2
other.apply_window_key({'code':'KeyB','down':False},window_owner,focus_lost)
assert len(captured)==4
print('Physical app keys follow the selected window and held modifiers are released on focus loss.')

# A blocked administrator dialog must not leave a phantom button or touch held.
other._pointer_target=lambda event:42 if event.get('x')==.8 else 17
module.elevated_window=lambda hwnd:hwnd==42
other.touch.apply=lambda event:None
captured.clear()
for event in ({'type':'button','down':True,'x':.8,'y':.4},
              {'type':'touch','phase':'down','gesture':1,'touchSeq':1,'x':.8,'y':.4}):
    try:other.apply(event)
    except PermissionError:pass
    else:raise AssertionError('Protected click was not rejected')
assert not other.buttons and other.touch_owner is None and other.native_touch
other.apply({'type':'button','down':True,'x':.2,'y':.4})
def fail_release(inputs):
    if inputs and inputs[0].mi.dwFlags==4:raise OSError('release denied')
    return record(inputs)
module.emit=fail_release
try:other.apply({'type':'button','down':False})
except OSError:pass
else:raise AssertionError('Test did not reach the failing button release')
assert not other.buttons
module.emit=record
other.apply({'type':'button','down':True,'x':.2,'y':.4})
other.apply({'type':'button','down':False})
assert captured[-2].mi.dwFlags==2 and captured[-1].mi.dwFlags==4
print('Protected clicks and failed releases leave the same connection usable.')
