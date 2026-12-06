"""Capture the installed Windows IME's candidate surface for a focused app."""
import base64
import contextlib
import ctypes as c
from ctypes import wintypes as w
import threading

import cv2
import numpy as np

from window_controls import classname, enumproc, identity, user


def candidate_window(hwnd, expected, box):
    if not box or identity(hwnd) != expected or user.GetAncestor(user.GetForegroundWindow(), 2) != hwnd:
        return None
    left, top, width, height = box
    result = None

    @enumproc
    def check(popup, _):
        nonlocal result
        if not user.IsWindowVisible(popup) or classname(popup) != 'WeType.NativeCandidate.Direct2D.v2':
            return True
        owner = user.GetWindow(popup, 4)
        key = identity(popup)
        if not owner or classname(owner) != 'WeType.NativeCandidate.Decoration.v2' or identity(owner)[0] != key[0]:
            return True
        rect = w.RECT()
        if not user.GetWindowRect(popup, c.byref(rect)):
            return True
        pw, ph = rect.right - rect.left, rect.bottom - rect.top
        if not (20 <= pw <= 3000 and 14 <= ph <= 600):
            return True
        if not (rect.left < left + width and rect.right > left and top - 20 <= rect.top <= top + height + 48):
            return True
        result = popup, key, (rect.left, rect.top, pw, ph)
        return False

    user.EnumWindows(check, 0)
    return result


class CandidateCapture:
    def __init__(self):
        self.target = None
        self.control = None
        self.frame = None
        self.lock = threading.Lock()
        self.last = None

    def close(self):
        self.target = None
        if self.control:
            with contextlib.suppress(Exception):
                self.control.stop()
            self.control = None
        with self.lock:
            self.frame = None
        self.last = None

    def read(self, hwnd, expected, box):
        popup = candidate_window(hwnd, expected, box)
        target = popup[:2] if popup else None
        if target != self.target:
            self.close()
            if target:
                self.start(target)
        if not popup:
            return None, None
        with self.lock:
            pixels = self.frame
        if pixels is None:
            return popup, None
        x, y, width, height = popup[2]
        left, top, app_width, app_height = box
        rect = ((x-left)/app_width, (y-top)/app_height, width/app_width, height/app_height)
        if self.last is not None and rect == self.last[0] and np.array_equal(pixels, self.last[1]):
            return popup, None
        self.last = (rect, pixels)
        ph, pw = pixels.shape[:2]
        scale = min(1, 1024/pw, 220/ph)
        if scale < 1:
            pixels = cv2.resize(pixels, (max(1,round(pw*scale)), max(1,round(ph*scale))), interpolation=cv2.INTER_AREA)
        ok, image = cv2.imencode('.webp', pixels, [cv2.IMWRITE_WEBP_QUALITY, 83])
        if not ok or image.size > 14000:
            return popup, None
        return popup, {'rect': rect, 'image': base64.b64encode(image).decode('ascii')}

    def start(self, target):
        from windows_capture import WindowsCapture
        self.target = target
        capture = WindowsCapture(window_hwnd=target[0], cursor_capture=False, minimum_update_interval=65)

        @capture.event
        def on_frame_arrived(frame, _control):
            if self.target == target:
                with self.lock:
                    self.frame = frame.frame_buffer.copy()

        @capture.event
        def on_closed():
            if self.target == target:
                with self.lock:
                    self.frame = None

        self.control = capture.start_free_threaded()
