"""Two-step, locally enabled shutdown for an authenticated paired device."""
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import time

from access_grants import LABEL

ACTIONS = ('shutdown_prepare', 'shutdown_confirm')
LIFETIME = 60


def _shutdown_windows():
    """Submit a local shutdown. A nonzero /t would implicitly force applications closed."""
    if os.name != 'nt':
        raise OSError('Windows required')
    program = Path(os.environ['SystemRoot']) / 'System32' / 'shutdown.exe'
    if not program.is_absolute():
        raise OSError('invalid system path')
    result = subprocess.run(
        [str(program), '/s', '/t', '0'], shell=False, timeout=8,
        creationflags=subprocess.CREATE_NO_WINDOW, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    return result.returncode == 0


class EmergencyShutdown:
    """The primary host's event loop serializes preparation and consumption."""

    def __init__(self, directory, *, submit=None, clock=time.monotonic, wall=time.time):
        self.path = Path(directory) / 'emergency-shutdown.json'
        self.submit = submit or _shutdown_windows
        self.clock = clock
        self.wall = wall
        self.pending = {}
        self.blocked_until = 0

    @property
    def submitting(self):
        return self.clock() < self.blocked_until

    def enabled(self, device):
        if (not isinstance(device, str) or not device.startswith('d-') or not LABEL.fullmatch(device)
                or (self.submit is _shutdown_windows and os.name != 'nt')):
            return False
        try:
            policy = json.loads(self.path.read_text(encoding='utf8'))
            allowed = (isinstance(policy, dict) and policy.get('version') == 1
                       and policy.get('enabled') is True)
        except (OSError, ValueError):
            allowed = False
        if not allowed:
            self.pending.clear()
        return allowed

    def request(self, action, device, page, epoch, confirmation=None):
        """Called only after host authentication, role and access epoch checks."""
        if not self.enabled(device) or action not in ACTIONS:
            return {'ok': False, 'error': '当前设备无法使用紧急关机。'}
        if not isinstance(page, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', page):
            return {'ok': False, 'error': '请重新打开电源面板。'}
        if self.submitting:
            return {'ok': False, 'error': '已有关闭请求，请先核实电脑状态，切勿重复提交。'}
        now, wall = self.clock(), self.wall()
        self.pending = {key: val for key, val in self.pending.items()
                        if 0 <= now - val[0] < LIFETIME and 0 <= wall - val[1] < LIFETIME}
        if action == 'shutdown_prepare':
            if device not in self.pending and len(self.pending) >= 16:
                return {'ok': False, 'error': '等待确认的请求过多，请稍后再试。'}
            token = secrets.token_urlsafe(24)
            self.pending[device] = (now, wall, page, epoch, token)
            return {'ok': True, 'confirmation': token, 'expiresIn': LIFETIME}

        issued = self.pending.get(device)
        if (not issued or issued[2:4] != (page, epoch) or not isinstance(confirmation, str)
                or not re.fullmatch(r'[A-Za-z0-9_-]{32}', confirmation)
                or not hmac.compare_digest(issued[4], confirmation)):
            return {'ok': False, 'error': '关机确认已失效，请重新确认。'}

        # Consume all outstanding confirmations before touching Windows. Never retry.
        self.pending.clear()
        self.blocked_until = now + LIFETIME
        try:
            if self.submit() is True:
                return {'ok': True}
        except subprocess.TimeoutExpired:
            return {'ok': False, 'uncertain': True, 'error': '关机结果未知，请先核实电脑状态，切勿重复提交。'}
        except (KeyError, OSError, subprocess.SubprocessError):
            pass
        self.blocked_until = 0
        return {'ok': False, 'error': 'Windows 未接受关机请求，请检查电脑状态。'}
