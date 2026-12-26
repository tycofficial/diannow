"""Enforce Windows session and lid decisions at the host, including old peers."""
import asyncio
import secrets


class LidDenied(RuntimeError):
    pass


def release_display(agent):
    owner = getattr(agent, 'lid_lease', None)
    if owner:
        import extended_pool
        extended_pool.release(owner)
        agent.lid_lease = None


def _make_view(native):
    import extended_pool
    from lid_capture import graphics_target, topology
    owner = 'view-' + secrets.token_hex(12)
    try:
        signature = topology()
        display = extended_pool.claim(owner)
        if (not display.get('virtual') or not display.get('independent')
                or not display.get('attached') or display.get('primary')
                or display.get('mirrored') or display.get('headless')):
            raise RuntimeError('No independent virtual display')
        target = graphics_target(display)
        if signature != topology():
            raise RuntimeError('Display configuration changed')
        agent = native.DesktopAgent(desktop_target=target, wifi_readonly=True)
        agent.lid_lease = owner
        agent.desktop_topology = signature
        return agent
    except Exception as exc:
        extended_pool.release(owner)
        raise LidDenied('host-view-unavailable') from exc


async def _watch_view(service, agent):
    from lid_capture import topology
    # Never use the ordinary desktop rebind path for a view-only connection.
    while not agent.closed:
        await asyncio.sleep(1)
        if agent.closed or not agent.wifi_access_allowed():
            return
        try:
            if await asyncio.to_thread(topology) == agent.desktop_topology:
                continue
        except Exception:
            pass
        agent.lid_source_valid = False
        # Retire the lease and reconnect without rebinding to a different output.
        service._lid_changed(force=True)
        return


class LidAccess:
    lid_guard = None
    _lid_cleanup = None
    _lid_unavailable = False

    def _start_lid(self):
        if self.lid_guard is not None:
            self.lid_guard.start()

    def _lid_snapshot(self):
        guard = self.lid_guard
        return (guard.epoch, guard.mode) if guard is not None else (0, 'full')

    def _lid_permits(self, snapshot):
        return (snapshot[1] in ('view', 'full') and self._lid_cleanup is None
                and self._lid_snapshot() == snapshot)

    def _lid_access(self):
        mode = self._lid_snapshot()[1]
        if mode == 'blocked':
            return 'locked'
        if self._lid_cleanup is not None or (mode == 'view' and self._lid_unavailable):
            return 'waiting'
        return 'control' if mode == 'full' else 'readonly'

    def _require_lid(self, desc, snapshot=None):
        now = self._lid_snapshot()
        if now[1] == 'blocked':
            raise LidDenied('host-session-locked')
        if not self._lid_permits(snapshot if snapshot is not None else now):
            raise LidDenied('host-view-unavailable')
        if now[1] == 'view' and desc.get('mode') == 'pad':
            raise LidDenied('host-pad-readonly')
        return now

    def _lid_changed(self, force=False):
        self._lid_unavailable = False
        epoch = self._lid_snapshot()[0]
        if not force and epoch == getattr(self, '_lid_seen', None):
            self.status()
            return
        self._lid_seen = epoch
        if self._lid_cleanup is None and (
                self.agent is not None or self.pad is not None or self.media_tasks
                or getattr(self, 'pad_prep_job', None) or getattr(self, 'workspace_task', None)):
            self._lid_cleanup = asyncio.create_task(self._retire_lid_media())
            self._lid_cleanup.add_done_callback(self.media_cleanup_finished)
        self.status()

    async def _retire_lid_media(self):
        try:
            await self._drain_media()
        finally:
            self._lid_cleanup = None
            self.status()

    def _get_pad(self, snapshot):
        from pad_host import PadHost
        from desktop_apps import DesktopApps
        self._require_lid({'mode':'pad'}, snapshot)
        if self.pad is None:
            allowed = lambda: self._lid_permits(snapshot)
            self.pad = PadHost(self.input_timing, DesktopApps(access_allowed=allowed))
            self.pad.access_allowed = allowed
        return self.pad

    async def _open_desktop(self, snapshot):
        from lid_capture import create_desktop_agent, watch_desktop
        view = snapshot[1] == 'view'
        work = asyncio.to_thread(_make_view, self.native) if view else asyncio.to_thread(
            create_desktop_agent, self.native, self.state,
            closed_lid=self.lid_guard is not None and self.lid_guard.lid_open is False)
        building = asyncio.create_task(work)
        try:
            agent = await asyncio.shield(building)
        except asyncio.CancelledError:
            # Native construction may still own a display after cancellation.
            result = (await asyncio.gather(building, return_exceptions=True))[0]
            if not isinstance(result, BaseException):
                try:
                    await result.close()
                finally:
                    release_display(result)
            raise
        except LidDenied:
            self._lid_unavailable = True
            raise
        self.agent = agent
        self._lid_unavailable = False
        def allowed():
            return (self.agent is agent and self._lid_permits(snapshot)
                    and getattr(agent, 'lid_source_valid', True) and not agent.closed)
        agent.wifi_access_allowed = allowed
        agent.wifi_closed_lid = lambda: (not view and allowed() and self.lid_guard is not None
                                        and self.lid_guard.lid_open is False)
        try:
            self._require_lid({}, snapshot)
            agent.wifi_peer_factory = self.take_peer
            agent.wifi_input_timing = self.input_timing
            agent.wifi_reload_capture = self.reload_capture
            agent.quiet_power = getattr(self, 'quiet_power', None)
            if not view:
                from shared_microphone import SharedMicrophone
                from desktop_apps import DesktopApps
                from deferred_audio import configure
                from camera_share import CameraSource
                from file_transfer import DesktopFiles
                from camera_light import CameraLight
                agent.input.access_allowed = allowed
                agent.audio_router.shared_microphone = SharedMicrophone(self.state, self.rolling)
                agent.wifi_apps = DesktopApps(access_allowed=allowed)
                agent.wifi_audio_setup = lambda session,pc,offer,cnames: configure(session,pc,offer,cnames,self.native)
                agent.wifi_camera = CameraSource(diag=self.diag, light=CameraLight())
                agent.wifi_files = DesktopFiles
                agent.accessory_password = self.accessory_password
            self.clock = self.native.WindowsTimerResolution()
            self.clock.__enter__()
            self.desktop_watcher = asyncio.create_task(
                _watch_view(self, agent) if view else watch_desktop(agent, self.state))
        except BaseException:
            await self.close_desktop()
            raise
