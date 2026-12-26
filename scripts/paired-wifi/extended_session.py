"""Per-session extended desktop lifecycle, isolated capture/input, and protocol dispatch."""
import asyncio
import concurrent.futures
import json
import math
import re
import threading
import time

from capture_recovery import RecoveringCamera
from desktop_apps import desktop_control_allowed
from display_target import open_capture
from remote_input import RemoteInput
from stream_profile import stream_dimensions

REQUEST_ID_RE = re.compile(r'[A-Za-z0-9_-]{1,64}')
CHINESE_RE = re.compile(r'[\u4e00-\u9fff]')
EXT_VERBS = frozenset({'extList', 'extStart', 'extEnd'})
QUALITY_MAP = {'2k': '1440', '4k': '2160'}


def valid_request_id(value):
    return isinstance(value, str) and bool(REQUEST_ID_RE.fullmatch(value))


def _chinese_error(error, fallback):
    text = str(error).strip() if error is not None else ''
    if text and CHINESE_RE.search(text):
        return text[:160]
    return fallback


def _effective_refresh(display):
    refresh = int(display.get('refresh') or 0)
    source = round(display.get('sourceHz') or 0)
    return max(30, min(240, max(refresh, source) or 60))


def _valid_bounds(bounds):
    if not isinstance(bounds, (list, tuple)) or len(bounds) != 4:
        return False
    x, y, w, h = bounds
    return (all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in (x, y, w, h))
            and w > 0 and h > 0)


def _close_input(ext_input):
    if ext_input is None:
        return
    try:
        ext_input.disable()
    except Exception:
        pass
    if hasattr(ext_input, 'running'):
        ext_input.running = False
    events = getattr(ext_input, 'events', None)
    sentinel = getattr(ext_input, '_reset_queue', None)
    if events is not None and sentinel is not None:
        try:
            events.put_nowait(({'type': sentinel, '_inputEpoch': -1}, None))
        except Exception:
            pass
    thread = getattr(ext_input, 'thread', None)
    if thread is not None and thread.is_alive():
        thread.join(timeout=1.0)


def _close_capture(frame_source, camera):
    if frame_source is not None:
        try:
            frame_source.stop_capture()
        except Exception:
            pass
        try:
            frame_source.close()
        except Exception:
            pass
    if camera is not None:
        try:
            camera.stop()
        except Exception:
            pass
        try:
            camera.release()
        except Exception:
            pass


def _clear_sender_stale_frames(desktop):
    sender = getattr(desktop, 'video_sender', None)
    if sender is None:
        return
    pipeline = getattr(sender, '_encoded_pipeline', None)
    if pipeline is not None and hasattr(pipeline, 'invalidate'):
        pipeline.invalidate()
    encoder = getattr(sender, '_RTCRtpSender__encoder', None)
    if encoder is not None:
        if getattr(encoder, 'shared_stream', None) is not None:
            encoder.shared_stream = None
            encoder.shared_key = None
            encoder.shared_pool = None
        if hasattr(encoder, 'ready_pictures'):
            encoder.ready_pictures.clear()
        if hasattr(encoder, 'require_keyframe'):
            encoder.require_keyframe()
        elif hasattr(encoder, 'last_keyframe_seconds'):
            encoder.last_keyframe_seconds = None
    if hasattr(sender, '_send_keyframe'):
        sender._send_keyframe()


def _default_frame_source(camera, refresh, *, hardware=False):
    from rtc_agent import SharedFrameSource
    return SharedFrameSource(camera, refresh, hardware=hardware)


class ExtendedSession:
    """Own one viewer's independent extended desktop capture, input, and lease."""

    def __init__(
        self,
        desktop,
        *,
        pool=None,
        open_capture_fn=None,
        camera_factory=None,
        frame_source_factory=None,
        input_factory=None,
        list_timeout=5.0,
        start_timeout=8.0,
        end_timeout=5.0,
        place_timeout=5.0,
        max_pending=4,
    ):
        self.desktop = desktop
        self.owner_id = desktop.session_id
        self._pool = pool
        self._open_capture = open_capture_fn or open_capture
        self._camera_factory = camera_factory or RecoveringCamera
        self._frame_source_factory = frame_source_factory or _default_frame_source
        self._input_factory = input_factory or RemoteInput
        self.list_timeout = float(list_timeout)
        self.start_timeout = float(start_timeout)
        self.end_timeout = float(end_timeout)
        self.place_timeout = float(place_timeout)
        self.max_pending = max(1, int(max_pending))

        self._executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix='ExtendedDesktop',
        )
        self._op_lock = asyncio.Lock()
        self._pending_tasks = set()
        self._pending_ids = set()
        self._aux_tasks = set()

        self.epoch = 0
        self.active = False
        self.switching = False
        self.offline = False
        self.disposed = False

        self.display = None
        self.screen = None
        self.quality = None
        self.camera = None
        self.frame_source = None
        self.input = None
        self.capture_rate = 0
        self._pending_rate = None
        self._saved_quality = None

    @property
    def uses_own_capture(self):
        return self.active or self.offline or self.switching

    @property
    def capture_ready(self):
        return (
            self.active
            and not self.switching
            and not self.offline
            and not self.disposed
            and self.camera is not None
            and self.frame_source is not None
        )

    @property
    def blocks_display_switch(self):
        return self.active or self.switching

    @property
    def blocks_window_mode(self):
        return self.active or self.switching or self.offline

    @property
    def fenced(self):
        return self.switching or self.offline

    def _get_pool(self):
        if self._pool is not None:
            return self._pool
        owner_pool = getattr(getattr(self.desktop, 'owner', None), 'extended_pool', None)
        if owner_pool is not None:
            return owner_pool
        try:
            import extended_pool
            return extended_pool
        except Exception:
            return None

    async def _run_worker(self, func, *args):
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._executor, func, *args)

    def _allowed(self):
        return not self.disposed and desktop_control_allowed(self.desktop)

    def _reply(self, channel, req_id, **fields):
        if not self._allowed():
            return
        if channel is None or getattr(channel, 'readyState', None) != 'open':
            return
        payload = json.dumps({'type': 'appsReply', 'id': req_id, **fields}, ensure_ascii=False, separators=(',', ':'))
        try:
            channel.send(payload)
        except Exception:
            pass

    def _connection_active(self):
        pc = getattr(self.desktop, 'pc', None)
        return pc is not None and getattr(pc, 'connectionState', None) == 'connected'

    def _sync_input_enabled(self):
        ext_input = self.input
        if ext_input is None:
            return
        should_enable = (
            self.active
            and not self.switching
            and not self.offline
            and self._allowed()
            and self._connection_active()
        )
        if should_enable:
            ext_input.enabled = True
        else:
            ext_input.disable()

    def on_connection_state(self, state):
        self._sync_input_enabled()
        owner = getattr(self.desktop, 'owner', None)
        if hasattr(owner, 'update_capture_tracks'):
            owner.update_capture_tracks()
        elif getattr(self.desktop, 'track', None) is not None and self.uses_own_capture:
            self.desktop.track.set_streaming(
                self.capture_ready and getattr(self.desktop, 'video_enabled', True) and state == 'connected'
            )

    def check_input(self, event):
        """Return a Chinese error string to reject input that would target another screen."""
        if not isinstance(event, dict):
            return None
        kind = event.get('type')
        if kind == 'release':
            return None
        if not self._allowed():
            return '远控权限已变化'
        if kind == 'relative' and not event.get('dx') and not event.get('dy') and 'totalX' not in event:
            return None
        if self.switching:
            return '正在切换扩展屏，请稍候'
        if self.offline:
            return '扩展屏已离线，请重新选择或退出扩展屏'
        if not self.active:
            return None
        screen_id = event.get('screenId')
        if screen_id is not None and isinstance(self.screen, dict):
            current_id = self.screen.get('id') if 'id' in self.screen else self.screen.get('screenId')
            if current_id is not None and screen_id != current_id:
                return '输入目标不是当前扩展屏'
        if kind == 'keyState' and not event.get('down'):
            return None
        if kind == 'button' and not event.get('down'):
            return None
        if kind == 'touch' and event.get('phase') in ('up', 'cancel'):
            return None
        if kind in ('key', 'text', 'keyState'):
            if self.input is None:
                return '请先点选此扩展屏内的窗口'
            guard = getattr(self.input, 'check_foreground_guard', None)
            if callable(guard):
                return guard()
            return '请先点选此扩展屏内的窗口'
        if 'x' in event or 'y' in event:
            x, y = event.get('x'), event.get('y')
            if (
                type(x) not in (int, float)
                or type(y) not in (int, float)
                or not (math.isfinite(x) and math.isfinite(y))
                or not (0 <= x <= 1 and 0 <= y <= 1)
            ):
                return '输入超出当前扩展屏范围'
        elif kind in ('button', 'wheel', 'wheelStream'):
            cursor = self.input.cursor() if self.input is not None else None
            if not isinstance(cursor, dict) or cursor.get('visible') is not True:
                return '指针不在当前扩展屏内'
        return None

    def discard_input(self):
        if self.input is not None:
            try:
                self.input.discard_owner_input(self.owner_id)
            except Exception:
                pass

    def release_held_input(self):
        if self.input is not None:
            try:
                self.input.discard_owner_input(self.owner_id)
                self.input.submit({'type': 'release', '_owner': self.owner_id}, None)
            except Exception:
                pass

    def update_fps(self, fps):
        if not self.active or self.camera is None or self.frame_source is None or self.display is None:
            return
        limit = getattr(self.desktop, 'quiet_quality', None)
        rate = max(15, min(120, _effective_refresh(self.display), getattr(self.desktop,'quiet_fps',15) if limit else int(fps)))
        # The rate may be lowered on entering quiet mode even if the source is
        # a 120 Hz virtual display. Serialize a rapid mode reversal as well.
        if self._pending_rate == (self.epoch, rate):
            return
        if self._pending_rate is None and (rate == self.capture_rate or (not limit and rate < self.capture_rate)):
            return
        request = self._pending_rate = (self.epoch, rate)
        camera = self.camera
        frame_source = self.frame_source
        epoch = self.epoch

        async def apply_rate():
            try:
                await self._run_worker(lambda: camera.start(target_fps=rate, video_mode=True))
                if epoch == self.epoch and self.camera is camera:
                    self.capture_rate = rate
                    frame_source.refresh = rate
            except Exception:
                pass
            finally:
                if self._pending_rate is request:
                    self._pending_rate = None

        task = asyncio.create_task(apply_rate())
        self._aux_tasks.add(task)
        task.add_done_callback(self._aux_tasks.discard)

    def _on_capture_lost(self, epoch, error=None):
        if self.disposed or epoch != self.epoch or not self.active:
            return
        try:
            loop = asyncio.get_running_loop()
            loop.call_soon(lambda: self.mark_offline('扩展屏已离线'))
        except RuntimeError:
            pass

    def mark_offline(self, reason='扩展屏已离线'):
        if self.disposed or not self.active:
            return
        self.epoch += 1
        self.active = False
        self.offline = True
        self.switching = False
        old_camera, self.camera = self.camera, None
        old_source, self.frame_source = self.frame_source, None
        old_input, self.input = self.input, None
        self.display = None
        self.screen = None
        self.capture_rate = 0

        track = getattr(self.desktop, 'track', None)
        if track is not None:
            track.set_streaming(False)
            track.invalidate_source()
        _clear_sender_stale_frames(self.desktop)
        self.desktop.media_progress = None

        pool = self._get_pool()

        def cleanup():
            _close_input(old_input)
            _close_capture(old_source, old_camera)
            if pool is not None:
                try:
                    pool.release(self.owner_id)
                except Exception:
                    pass

        task = asyncio.create_task(self._run_worker(cleanup))
        self._aux_tasks.add(task)
        task.add_done_callback(self._aux_tasks.discard)

    def _reclaim_late_start(self, future, epoch, pool):
        def done(fut):
            if fut.cancelled():
                return
            try:
                result = fut.result()
            except BaseException:
                if pool is not None and self.epoch == epoch:
                    threading.Thread(target=self._safe_release, args=(pool,), daemon=True).start()
                return
            _, _, camera, frame_source, ext_input, _, _ = result

            def cleanup():
                _close_input(ext_input)
                _close_capture(frame_source, camera)
                if pool is not None and self.epoch == epoch:
                    self._safe_release(pool)

            threading.Thread(target=cleanup, name='ExtendedReclaim', daemon=True).start()

        future.add_done_callback(done)

    def _safe_release(self, pool):
        try:
            pool.release(self.owner_id)
        except Exception:
            pass

    def _start_worker(self, pool, screen_id, quality, requested_fps, hardware, cancelled, holder, release_on_fail=False):
        claimed = bool(release_on_fail)
        camera = None
        frame_source = None
        ext_input = None
        try:
            if cancelled.is_set() or not self._allowed():
                raise RuntimeError('已取消切换扩展屏')
            display = pool.claim(self.owner_id, screen_id, quality)
            claimed = True
            if not isinstance(display, dict) or not _valid_bounds(display.get('bounds')):
                raise ValueError('扩展屏信息无效')
            if cancelled.is_set() or not self._allowed():
                raise RuntimeError('已取消切换扩展屏')

            refresh = _effective_refresh(display)
            rate = max(15, min(120, refresh, requested_fps))
            camera = self._camera_factory(
                lambda: self._open_capture(display),
                log=lambda event: print(json.dumps({'sessionId': self.owner_id, 'extended': True, **event}), flush=True),
            )
            holder['camera'] = camera
            frame_source = self._frame_source_factory(camera, min(120, refresh), hardware=hardware)
            holder['frame_source'] = frame_source
            camera.start(target_fps=rate, video_mode=True)

            # Verify that the new capture actually produces a valid first frame before switching the track.
            raw, _, _ = frame_source.snapshot()
            if raw is None or getattr(raw, 'ndim', 0) < 2 or raw.shape[0] <= 0 or raw.shape[1] <= 0:
                raise RuntimeError('扩展屏未提供有效画面')
            if cancelled.is_set() or not self._allowed():
                raise RuntimeError('已取消切换扩展屏')

            screens = pool.inventory(self.owner_id)
            if not isinstance(screens, list):
                raise RuntimeError('扩展屏列表无效')
            mine = next((item for item in screens if isinstance(item, dict) and item.get('mine')), None)
            if mine is None:
                raise RuntimeError('扩展屏状态未就绪')

            if cancelled.is_set() or not self._allowed():
                raise RuntimeError('已取消切换扩展屏')
            ext_input = self._input_factory()
            ext_input.access_allowed = self._allowed
            bounds = tuple(int(v) for v in display['bounds'])
            ext_input.bounds = bounds
            ext_input.strict_bounds_guard = True
            if getattr(ext_input, 'touch', None) is not None:
                ext_input.touch.bounds = bounds
            return display, mine, camera, frame_source, ext_input, refresh, rate
        except BaseException:
            _close_input(ext_input)
            _close_capture(frame_source, camera)
            if claimed:
                self._safe_release(pool)
            raise

    async def _handle_list(self, req_id, channel):
        pool = self._get_pool()
        if pool is None:
            self._reply(channel, req_id, error='扩展屏服务未就绪')
            return
        try:
            screens = await asyncio.wait_for(
                asyncio.to_thread(pool.inventory, self.owner_id),
                timeout=self.list_timeout,
            )
        except asyncio.TimeoutError:
            self._reply(channel, req_id, error='读取扩展屏列表超时，请重试')
            return
        except Exception as error:
            self._reply(channel, req_id, error=_chinese_error(error, '无法读取扩展屏列表'))
            return
        if not isinstance(screens, list):
            self._reply(channel, req_id, error='无法读取扩展屏列表')
            return
        self._reply(channel, req_id, screens=screens)

    async def _handle_start(self, req_id, event, channel):
        screen_id = event.get('screenId', '')
        if screen_id is None:
            screen_id = ''
        if not isinstance(screen_id, str) or len(screen_id) > 128:
            self._reply(channel, req_id, error='扩展屏参数无效')
            return
        quality = event.get('quality', '2k')
        if quality is None:
            quality = '2k'
        if not isinstance(quality, str) or quality not in QUALITY_MAP:
            self._reply(channel, req_id, error='扩展屏清晰度无效')
            return

        async with self._op_lock:
            if not self._allowed():
                return
            window_scene = getattr(self.desktop, 'window_scene', None)
            if window_scene is not None and (getattr(window_scene, 'active', False) or getattr(window_scene, 'busy', False)):
                self._reply(channel, req_id, error='请先退出单窗口模式，再启用扩展屏')
                return
            pool = self._get_pool()
            if pool is None:
                self._reply(channel, req_id, error='扩展屏服务未就绪')
                return

            was_extended = self.active or self.offline
            self.switching = True
            self.epoch += 1
            epoch = self.epoch

            # Stop and release any prior extended capture before claiming/reconfiguring.
            if self.camera is not None or self.frame_source is not None or self.input is not None:
                old_camera, self.camera = self.camera, None
                old_source, self.frame_source = self.frame_source, None
                old_input, self.input = self.input, None
                self.display = None
                self.screen = None
                self.active = False
                self.capture_rate = 0
                track = getattr(self.desktop, 'track', None)
                if track is not None:
                    track.set_streaming(False)
                try:
                    await asyncio.wait_for(
                        self._run_worker(lambda: (_close_input(old_input), _close_capture(old_source, old_camera))),
                        timeout=self.end_timeout,
                    )
                except Exception:
                    pass

            hardware = bool(getattr(getattr(getattr(self.desktop, 'owner', None), 'frame_source', None), 'hardware', False))
            requested_fps = getattr(self.desktop,'quiet_fps',15) if getattr(self.desktop, 'quiet_quality', None) else int(getattr(self.desktop, 'requested_fps', 60) or 60)
            cancelled = threading.Event()
            holder = {}
            worker_future = asyncio.ensure_future(
                self._run_worker(
                    self._start_worker,
                    pool,
                    screen_id,
                    quality,
                    requested_fps,
                    hardware,
                    cancelled,
                    holder,
                    was_extended,
                )
            )
            try:
                display, mine, camera, frame_source, ext_input, refresh, rate = await asyncio.wait_for(
                    asyncio.shield(worker_future),
                    timeout=self.start_timeout,
                )
            except asyncio.TimeoutError:
                cancelled.set()
                fs = holder.get('frame_source')
                if fs is not None:
                    try:
                        fs.close()
                    except Exception:
                        pass
                self._reclaim_late_start(worker_future, epoch, pool)
                self.switching = False
                if was_extended:
                    self.offline = True
                self._reply(channel, req_id, error='启动扩展屏超时，请重试')
                return
            except asyncio.CancelledError:
                cancelled.set()
                fs = holder.get('frame_source')
                if fs is not None:
                    try:
                        fs.close()
                    except Exception:
                        pass
                self._reclaim_late_start(worker_future, epoch, pool)
                self.switching = False
                raise
            except MemoryError:
                self.switching = False
                if was_extended:
                    self.offline = True
                self._reply(channel, req_id, error='系统内存不足，无法启动扩展屏')
                return
            except Exception as error:
                self.switching = False
                if was_extended:
                    self.offline = True
                self._reply(channel, req_id, error=_chinese_error(error, '无法启用扩展屏'))
                return

            if not self._allowed() or epoch != self.epoch:
                if epoch == self.epoch:
                    self.switching = False
                await self._run_worker(lambda: (_close_input(ext_input), _close_capture(frame_source, camera), self._safe_release(pool)))
                return

            # Release any held keys on the shared default input before entering extended mode.
            default_input = getattr(self.desktop, 'input', None)
            if default_input is not None:
                try:
                    default_input.discard_owner_input(self.owner_id)
                    default_input.submit({'type': 'release', '_owner': self.owner_id}, None)
                except Exception:
                    pass

            if self._saved_quality is None:
                normal = getattr(self.desktop, 'normal_video', {})
                self._saved_quality = normal.get('quality') or getattr(self.desktop, 'requested_quality', '1440')

            self.display = dict(display)
            self.screen = dict(mine)
            self.quality = quality
            self.camera = camera
            self.frame_source = frame_source
            self.input = ext_input
            self.capture_rate = rate
            self.active = True
            self.offline = False
            self.switching = False

            self._sync_input_enabled()

            self.desktop.source_width = int(display['bounds'][2])
            self.desktop.source_height = int(display['bounds'][3])
            self.desktop.refresh = refresh
            # Re-read the live cap after the worker yields. The requested
            # display resolution and the transmitted resolution are independent.
            limit = getattr(self.desktop, 'quiet_quality', None)
            self.desktop.requested_quality = limit or QUALITY_MAP[quality]

            width, height = stream_dimensions(
                self.desktop.source_width,
                self.desktop.source_height,
                self.desktop.requested_quality,
            )
            fps = max(15,min(refresh,getattr(self.desktop,'quiet_fps',15))) if limit else max(15, min(120, refresh, int(getattr(self.desktop, 'requested_fps', 60) or 60)))
            if rate != fps:
                self.update_fps(fps)
            track = getattr(self.desktop, 'track', None)
            if track is not None:
                track.switch_source(
                    camera,
                    frame_source,
                    width,
                    height,
                    fps,
                    extended=True,
                    on_capture_lost=lambda err=None: self._on_capture_lost(epoch, err),
                )
            _clear_sender_stale_frames(self.desktop)
            self.desktop.media_progress = None

            owner = getattr(self.desktop, 'owner', None)
            if hasattr(owner, 'update_capture_demand'):
                owner.update_capture_demand()
            elif track is not None:
                track.set_streaming(
                    self.capture_ready
                    and getattr(self.desktop, 'video_enabled', True)
                    and self._connection_active()
                )

            self._reply(channel, req_id, screen=dict(mine))

    async def _handle_end(self, req_id, channel):
        async with self._op_lock:
            if not self._allowed():
                return
            self.epoch += 1
            was_using_extended = self.active or self.offline or self.camera is not None or self.frame_source is not None
            self.switching = True
            old_camera, self.camera = self.camera, None
            old_source, self.frame_source = self.frame_source, None
            old_input, self.input = self.input, None
            self.display = None
            self.screen = None
            self.quality = None
            self.capture_rate = 0
            self.active = False
            self.offline = False

            track = getattr(self.desktop, 'track', None)
            if was_using_extended and track is not None:
                track.set_streaming(False)

            pool = self._get_pool()

            def teardown():
                _close_input(old_input)
                _close_capture(old_source, old_camera)
                if pool is not None:
                    pool.release(self.owner_id)

            try:
                await asyncio.wait_for(self._run_worker(teardown), timeout=self.end_timeout)
            except asyncio.TimeoutError:
                self.switching = False
                self._restore_default_desktop(was_using_extended)
                self._reply(channel, req_id, error='退出扩展屏超时，请重试')
                return
            except Exception as error:
                self.switching = False
                self._restore_default_desktop(was_using_extended)
                self._reply(channel, req_id, error=_chinese_error(error, '无法退出扩展屏'))
                return

            self.switching = False
            self._restore_default_desktop(was_using_extended)
            self._reply(channel, req_id, ended=True)

    def _restore_default_desktop(self, was_using_extended):
        if not self._allowed():
            return
        owner = getattr(self.desktop, 'owner', None)
        if was_using_extended and owner is not None:
            self.desktop.source_width = owner.source_width
            self.desktop.source_height = owner.source_height
            self.desktop.refresh = owner.refresh
            limit = getattr(self.desktop, 'quiet_quality', None)
            if self._saved_quality is not None or limit:
                self.desktop.requested_quality = limit or self._saved_quality
                self._saved_quality = None
            width, height = stream_dimensions(
                self.desktop.source_width,
                self.desktop.source_height,
                getattr(self.desktop, 'requested_quality', '1440'),
            )
            fps = max(15,min(self.desktop.refresh,getattr(self.desktop,'quiet_fps',15))) if limit else max(15, min(120, self.desktop.refresh, int(getattr(self.desktop, 'requested_fps', 60) or 60)))
            track = getattr(self.desktop, 'track', None)
            if track is not None:
                track.switch_source(
                    owner.camera,
                    owner.frame_source,
                    width,
                    height,
                    fps,
                    extended=False,
                    on_capture_lost=None,
                )
            _clear_sender_stale_frames(self.desktop)
            self.desktop.media_progress = None
            if hasattr(owner, 'update_capture_demand'):
                owner.update_capture_demand()
            elif track is not None:
                track.set_streaming(getattr(self.desktop, 'video_enabled', True) and self._connection_active())

    async def place_app(self, window_key):
        if not self.active or not self._allowed() or not window_key:
            return
        pool = self._get_pool()
        if pool is None:
            return
        epoch = self.epoch

        def current():
            return self.active and self.epoch == epoch and self._allowed()

        def place():
            if not current():
                return
            if getattr(getattr(self.desktop, 'owner', None), 'wifi_access_allowed', None) is None:
                pool.place_app(self.owner_id, window_key)
            else:
                pool.place_app(self.owner_id, window_key, access_allowed=current)

        await asyncio.wait_for(asyncio.to_thread(place), timeout=self.place_timeout)

    def dispatch_app_open(self, apps, event, channel):
        if not self._allowed():
            return True
        epoch = self.epoch
        forced = {**event, 'trackWindow': True}

        def reply(value):
            async def deliver():
                if (
                    isinstance(value, dict)
                    and value.get('windowKey')
                    and not value.get('error')
                    and self.active
                    and self.epoch == epoch
                    and self._allowed()
                ):
                    try:
                        await self.place_app(value['windowKey'])
                    except Exception:
                        pass
                if (
                    self._allowed()
                    and self.epoch == epoch
                    and channel is not None
                    and getattr(channel, 'readyState', None) == 'open'
                ):
                    try:
                        channel.send(json.dumps(value, ensure_ascii=False, separators=(',', ':')))
                    except Exception:
                        pass

            task = asyncio.create_task(deliver())
            self._aux_tasks.add(task)
            task.add_done_callback(self._aux_tasks.discard)

        return apps.dispatch(forced, self.owner_id, reply)

    def dispatch(self, event, channel):
        verb = event.get('type') if isinstance(event, dict) else None
        if verb not in EXT_VERBS:
            return False
        if not self._allowed():
            return True
        if channel is None or getattr(channel, 'label', None) != 'input' or not getattr(channel, 'ordered', False):
            return True
        req_id = event.get('id')
        if not valid_request_id(req_id):
            return True
        if req_id in self._pending_ids:
            return True
        if len(self._pending_tasks) >= self.max_pending:
            self._reply(channel, req_id, error='扩展屏请求过多，请稍后重试')
            return True

        self._pending_ids.add(req_id)

        async def run():
            try:
                if not self._allowed():
                    return
                if verb == 'extList':
                    await self._handle_list(req_id, channel)
                elif verb == 'extStart':
                    await self._handle_start(req_id, event, channel)
                elif verb == 'extEnd':
                    await self._handle_end(req_id, channel)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                self._reply(channel, req_id, error=_chinese_error(error, '扩展屏操作失败'))
            finally:
                self._pending_ids.discard(req_id)

        task = asyncio.create_task(run())
        self._pending_tasks.add(task)
        task.add_done_callback(self._pending_tasks.discard)
        return True

    async def close(self):
        if self.disposed:
            return
        self.disposed = True
        self.epoch += 1
        self.active = False
        self.switching = False
        self.offline = False

        tasks = list(self._pending_tasks | self._aux_tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

        old_camera, self.camera = self.camera, None
        old_source, self.frame_source = self.frame_source, None
        old_input, self.input = self.input, None
        self.display = None
        self.screen = None
        self.quality = None
        self.capture_rate = 0
        pool = self._get_pool()

        def teardown():
            _close_input(old_input)
            _close_capture(old_source, old_camera)
            if pool is not None:
                self._safe_release(pool)

        try:
            await asyncio.wait_for(self._run_worker(teardown), timeout=self.end_timeout)
        except Exception:
            pass
        finally:
            self._executor.shutdown(wait=False, cancel_futures=True)
