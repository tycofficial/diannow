"""Read the most recent S4 evidence on demand. No timers, writes, or log export."""
import ctypes as c
from datetime import datetime
import os
from xml.etree import ElementTree as ET


def _latest(api, provider, event_id):
    # Query only the newest entry per provider and keep handles on this thread.
    query = f"*[System[Provider[@Name='{provider}'] and EventID={event_id}]]"
    result = api.EvtQuery(None, 'System', query, 0x201)  # ChannelPath | ReverseDirection
    if not result:
        return None
    event, count = c.c_void_p(), c.c_uint32()
    try:
        if not api.EvtNext(result, 1, c.byref(event), 250, 0, c.byref(count)) or not count.value:
            return None
        # Unusually large events are not needed for this small summary.
        buffer = c.create_unicode_buffer(16384)
        used, props = c.c_uint32(), c.c_uint32()
        if not api.EvtRender(None, event, 1, c.sizeof(buffer), buffer, c.byref(used), c.byref(props)):
            return None
        return ET.fromstring(buffer.value)
    finally:
        if event.value:
            api.EvtClose(event)
        api.EvtClose(result)


def _stamp(text):
    if not text:
        return None
    try:
        moment = datetime.fromisoformat(text.replace('Z', '+00:00'))
        if moment.tzinfo is not None and 2000 <= moment.year < 2200:
            return round(moment.timestamp())
    except (ValueError, OverflowError, OSError):
        pass
    return None


def _summary(resume, timer):
    def field(event, key):
        if event is not None:
            return event.findtext(f"./{{*}}EventData/{{*}}Data[@Name='{key}']")

    def s4(event):
        return field(event, 'TargetState') == field(event, 'EffectiveState') == '5'

    def display(seconds):
        return datetime.fromtimestamp(seconds).strftime('%Y-%m-%d %H:%M:%S')

    if not s4(resume):
        return None
    start = _stamp(field(resume, 'SleepTime'))
    actual = _stamp(field(resume, 'WakeTime'))
    if not start or not actual or actual <= start:
        return None
    result = {'slept': display(start), 'resumed': display(actual)}
    if not s4(timer):
        return result
    written = timer.find('./{*}System/{*}TimeCreated')
    at = _stamp(written.get('SystemTime')) if written is not None else None
    ac = _stamp(field(timer, 'ProgrammedWakeTimeAc'))
    dc = _stamp(field(timer, 'ProgrammedWakeTimeDc'))
    # Don't attribute a different sleep interval's timer, choose between
    # conflicting AC/DC alarms, or infer the wake source from their timing.
    if at and abs(at - start) <= 120 and ac and ac == dc and ac > start:
        result['planned'] = display(ac)
    return result


def latest_s4():
    if os.name != 'nt':
        return None
    api = c.WinDLL('wevtapi.dll', use_last_error=True, winmode=0x800)
    handle, number, string = c.c_void_p, c.c_uint32, c.c_wchar_p
    api.EvtQuery.argtypes = [handle, string, string, number]
    api.EvtQuery.restype = handle
    api.EvtNext.argtypes = [handle, number, c.POINTER(handle), number, number, c.POINTER(number)]
    api.EvtRender.argtypes = [handle, handle, number, number, handle, c.POINTER(number), c.POINTER(number)]
    api.EvtClose.argtypes = [handle]
    return _summary(_latest(api, 'Microsoft-Windows-Power-Troubleshooter', 1),
                    _latest(api, 'Microsoft-Windows-Kernel-Power', 107))
