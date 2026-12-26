"""Follow the primary mirrored VDD when Windows removes the laptop panel.

Observe active paths only. Never change display topology or the saved display
preference, and never redirect a desktop viewer to the separate app workspace.
"""
import asyncio
import json
from pathlib import Path
import time

import display_target as outputs
import display_workspace as ccd


def topology():
    snapshot = ccd.paths()
    return tuple(sorted((key, ccd.record_key(path.source), ccd.source_bounds(snapshot, path),
                         path.target.rotation, path.target.refresh.hz())
                        for key, path in ccd.active_paths(snapshot).items()))


def primary_vdd(state, active):
    # The app monitor has the same model and friendly name as the mirror.
    # Only a non-workspace VDD on the real desktop origin may replace it.
    with (Path(state) / 'workspace-monitor-id.txt').open('rb') as handle:
        workspace = handle.read(513).decode('ascii').strip().casefold()
    parts = workspace.split('\\')
    if (len(workspace) > 512 or len(parts) != 3 or parts[0] != 'display'
            or not parts[1].startswith('mtt') or not parts[2]):
        raise ValueError('Invalid workspace identity')
    snapshot = ccd.paths()
    # Windows can map several cloned VDD targets to one desktop source.
    # Count distinct main desktops, never the number of monitor plugs.
    candidates = {}
    for path in ccd.active_paths(snapshot).values():
        virtual, model, *_ = ccd.target_model(path.target)
        if not virtual:
            raise RuntimeError('The panel is still transitioning')
        if model != parts[1] or ccd.monitor_instance(path) == workspace:
            continue
        bounds = ccd.source_bounds(snapshot, path)
        source = ccd.name(path.source, False).name
        for item in active:
            if (item['name'] == source and item['primary'] and item.get('independent')
                    and item['virtual'] and bounds[:2] == (0, 0) and tuple(item['bounds']) == bounds):
                candidates.setdefault((source, tuple(bounds)), item)
    if len(candidates) != 1:
        raise RuntimeError('No verified primary mirror VDD is active')
    if not outputs.interactive_desktop():
        raise PermissionError('The Windows user desktop is unavailable')
    return dict(next(iter(candidates.values())), headless=True)


def graphics_target(target):
    from wgc_desktop import matching_monitor

    if not outputs.interactive_desktop():
        raise PermissionError('The Windows user desktop is unavailable')
    with outputs.physical_pixels():
        matching_monitor(target.get('captureName') or target['name'], tuple(target['bounds']))
    return dict(target, captureBackend='wgc'), None, None


def desktop_target(state, *, stalled=False, closed_lid=False):
    active = [item for item in outputs.displays() if item['attached'] and min(item['bounds'][2:]) > 0]
    preference = outputs.get_preference()
    if any(not item['virtual'] for item in active):
        target = outputs.select_capture_display(active, preference)
    else:
        target = primary_vdd(state, active)
    # Removing a VDD may leave only Windows' fallback primary. During a
    # closed-lid session keep the original desktop on a verified HMONITOR
    # across workspace resizes, including the loss of every virtual output.
    original = target.get('headless') or (preference == 'original' and not target['virtual'])
    if closed_lid and original and target.get('primary') and tuple(target['bounds'][:2]) == (0, 0):
        return graphics_target(target)
    mirrored = target.get('headless') or target.get('mirrored')
    if stalled and mirrored:
        return graphics_target(target)
    try:
        adapter, output, _, _ = outputs.live_output(target)
    except outputs.OutputMissing:
        # The indirect display driver may publish only an HMONITOR. Never
        # turn a permission error, COM failure or protected frame into a retry.
        if not mirrored:
            raise
        return graphics_target(target)
    return target, adapter, output


def create_desktop_agent(native, state, *, closed_lid=False):
    # QueryDisplayConfig and EnumDisplayDevices can settle on different ticks.
    # Retry only this known transitional condition, never permission failures.
    for delay in (0, .12, .24, .48, .8):
        if delay:
            time.sleep(delay)
        try:
            signature = topology()
            target = desktop_target(state, closed_lid=closed_lid)
            if topology() != signature:
                raise RuntimeError('The panel is still transitioning')
            break
        except RuntimeError as error:
            if (delay == .8 or str(error) not in ('The panel is still transitioning',
                    'No verified primary mirror VDD is active')):
                raise
    agent = native.DesktopAgent(desktop_target=target)
    agent.desktop_topology = signature
    return agent


async def rebind(agent, target, output, signature):
    """Release just the stale camera. Keep peers, media tracks and input owners."""
    from shared_video import SharedVideoProfiles

    await agent.reconfigure_display_capture(agent.camera.prepare_output)
    try:
        agent.capture_rate = agent.capture_ready_rate = 0
        agent.adopt_capture_display(target, output, True)
        agent.frame_source.refresh = agent.refresh
        agent.frame_source.video_profiles = SharedVideoProfiles()
        agent.desktop_topology = signature
    finally:
        agent.display_changing = False
        agent.update_capture_demand()
    print(json.dumps({'desktopRebound': True, 'headless': bool(target.get('headless')),
                      'backend': target.get('captureBackend', 'dxgi')}), flush=True)


def _viewing(agent, now):
    if (agent.closed or not agent.display.get('headless') or getattr(agent, 'display_changing', False)
            or agent.display_switch.pending is not None or agent.display_switch.restarting
            or getattr(agent.quiet_power, 'mode', None) != 'fake_off'
            or not agent.wifi_closed_lid()):
        return False
    for session in tuple(agent.sessions):
        seen = getattr(session, 'visible_video_at', None)
        if (seen is not None and 0 <= now - seen < 8 and not session.closed
                and not session.readonly and not session.input_retired
                and not getattr(session, '_wifi_revoked', False)
                and session.pc and session.pc.connectionState == 'connected'
                and (session.video_enabled or
                     getattr(getattr(session.track, 'window_frames', None), 'source', None) is not None)):
            return True
    return False


def _pulse_virtual_display():
    # One-shot display idle reset only. No continuous request, wake input,
    # change to the power plan, or system sleep override.
    import ctypes
    return bool(ctypes.windll.kernel32.SetThreadExecutionState(0x00000002))


def keep_virtual_video(agent, signature):
    now = time.monotonic()
    if not _viewing(agent, now):
        agent._virtual_stamp = None
        return
    camera = agent.camera
    stamp = getattr(camera, 'source_stamp', None) if agent.capture_ready_rate else None
    previous = getattr(agent, '_virtual_stamp', None)
    if not stamp or previous != stamp:
        if stamp and previous and stamp[0] == previous[0]:
            agent._virtual_retry = 0
        agent._virtual_stamp = stamp
        agent._virtual_since = now
    stale = (stamp and now - agent._virtual_since >= 7 and
             now >= getattr(agent, '_virtual_retry', 0))
    if not stale and now < getattr(agent, '_next_display_pulse', 0):
        return
    with ccd.WORKSPACE_LOCK:
        active = ccd.active_paths(ccd.paths())
        if (not active or not all(ccd.target_model(p.target)[0] for p in active.values())
                or topology() != signature or not outputs.interactive_desktop()
                or not _viewing(agent, time.monotonic())):
            return
        if now >= getattr(agent, '_next_display_pulse', 0) and _pulse_virtual_display():
            agent._next_display_pulse = now + 5
        # DXGI and WGC can keep returning the very same present forever.
        # Use the single reader to replace only the producer, never the peer.
        # A static document should not trigger a tight restart cycle.
        if stale and camera.reopen_if_unchanged(stamp):
            agent._virtual_retry = now + (60 if getattr(agent, '_virtual_retry', 0) else 20)


def probe(agent, state):
    signature = topology()
    stalled = False
    if signature == agent.desktop_topology:
        if agent.display.get('headless') and getattr(agent, 'wifi_closed_lid', None):
            try:
                keep_virtual_video(agent, signature)
            except (AttributeError, OSError, RuntimeError, ValueError, KeyError):
                # A transient display query must never disable lid tracking.
                pass
        # Screen-off can halt duplication without removing the panel from CCD.
        # Ignore a single stall, resource pressure and COM / access failures.
        if (not agent.capture_ready_rate or agent.display.get('captureBackend') == 'wgc'
                or not (agent.display.get('headless') or agent.display.get('mirrored'))):
            return
        stats = agent.camera.diagnostics
        if stats['lastError'] != 'RuntimeError' or stats['consecutiveFailures'] < 2:
            return
        stalled = True
    if not outputs.interactive_desktop():
        raise PermissionError('The Windows user desktop is unavailable')
    closed_lid = getattr(agent, 'wifi_closed_lid', lambda: False)() is True
    selected = desktop_target(state, stalled=stalled, closed_lid=closed_lid)
    if topology() == signature:
        return signature, selected


async def refresh_desktop(agent, state):
    switch = agent.display_switch
    current = agent.display
    if agent.closed or switch.pending is not None or switch.restarting:
        return
    result = await asyncio.to_thread(probe, agent, state)
    if not result or agent.closed or agent.display is not current or switch.pending is not None or switch.restarting:
        return
    signature, (target, adapter, output) = result
    if current != target or agent.capture_output != (adapter, output):
        # Serialize a lid transition with a simultaneous viewer display request.
        task = asyncio.create_task(rebind(agent, target, (adapter, output), signature))
        # Internal work has no external owner. Keep the same key shape as
        # explicit switches so session cleanup may safely run during rebind.
        switch.pending = {'key': (None, None), 'task': task}
        try:
            # Shutdown must wait for the native camera release and matching
            # geometry update before DesktopAgent.close() releases resources.
            await asyncio.shield(task)
        except asyncio.CancelledError:
            await asyncio.gather(task, return_exceptions=True)
            raise
        finally:
            switch.pending = None
    else:
        agent.desktop_topology = signature


async def watch_desktop(agent, state):
    warned = None
    while not agent.closed:
        await asyncio.sleep(1)
        # The host keeps a short-lived idle desktop after the last viewer.
        # Follow a lid transition now without starting a capture producer.
        if agent.closed or agent.display_switch.pending is not None:
            continue
        try:
            await refresh_desktop(agent, state)
            warned = None
        except Exception as error:
            # QueryDisplayConfig and DXGI may settle on different ticks.
            if warned != type(error).__name__:
                warned = type(error).__name__
                print(json.dumps({'desktopRebindPending': warned}), flush=True)
