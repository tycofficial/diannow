"""Recover visible shadow detail in the active Windows camera stream."""
from contextlib import suppress
import ctypes as c
import time

import cv2
import numpy as np

from audio_routing import call

EXPOSURE = 4
AUTO, MANUAL = 1, 2


class LowLight:
    def __init__(self, control=None):
        self.control = control
        self.sensor_available = bool(control)
        self.original = None
        self.sensor_boost = False
        self.changed = False
        self.next_check = 0
        self.dark_since = None
        self.amount = 0.
        self.output = None
        self.curve = None
        self.levels = np.arange(256, dtype=np.float32)
        if control:
            try:
                flags = [c.c_long() for _ in range(5)]
                pointers = [c.POINTER(c.c_long)]*5
                call(control,3,c.c_long,*pointers)(EXPOSURE,*(c.byref(value) for value in flags))
                minimum, maximum, step, _, supported = (value.value for value in flags)
                self.limit = min(maximum,-3)  # Cap exposure at 125 ms.
                self.step = max(1,step)
                self.limit = minimum + ((self.limit-minimum)//self.step)*self.step
                self.original = self.read()
                if not supported & MANUAL:
                    self.limit = self.original[0]
                if supported & AUTO and not self.original[1] & AUTO:
                    self.set(self.original[0],AUTO)
            except OSError:
                self.sensor_available = False

    def read(self):
        value, mode = c.c_long(), c.c_long()
        pointer = c.POINTER(c.c_long)
        call(self.control,5,c.c_long,pointer,pointer)(EXPOSURE,c.byref(value),c.byref(mode))
        return value.value, mode.value

    def set(self, value, mode):
        call(self.control,4,c.c_long,c.c_long,c.c_long)(EXPOSURE,value,mode)
        self.changed = True

    def restore(self):
        if self.changed and self.original:
            with suppress(OSError):
                self.set(*self.original)

    def adjust_sensor(self, light, now):
        if not self.sensor_available:
            return
        try:
            if light >= 90:
                self.dark_since = None
                if self.sensor_boost:
                    self.set(*self.normal)
                    self.sensor_boost = False
            elif light <= 20:
                if self.dark_since is None:
                    self.dark_since = now
                if now-self.dark_since < .85:
                    return
                value, mode = self.read()
                if value < self.limit:
                    if not self.sensor_boost:
                        self.normal = value, mode
                    self.set(min(self.limit,value+self.step),MANUAL)
                    self.sensor_boost = True
                    self.dark_since = now
            else:
                self.dark_since = None
        except OSError:
            # Unsupported or busy sensor settings still get digital correction.
            self.sensor_available = False

    def enhance(self, pixels, now=None):
        now = time.perf_counter() if now is None else now
        if now >= self.next_check:
            first = self.next_check == 0
            self.next_check = now + .2
            # A robust percentile prevents isolated reflections from disabling
            # shadow correction. Sampling does not change the output geometry.
            sample = np.ascontiguousarray(pixels[::8,::8])
            light = float(np.percentile(cv2.cvtColor(sample,cv2.COLOR_BGR2GRAY),80))
            self.adjust_sensor(light,now)
            desired = max(0., min(1., (98-light)/80))
            self.amount += (desired-self.amount) * (1. if first else .30)
            if self.amount < .025:
                self.curve = None
            else:
                gamma = 1. - self.amount*.60
                mapped = 255*np.power(self.levels/255,gamma)
                # Preserve black and bound gain to avoid amplifying sensor
                # noise into a gray image. Keep white fixed to preserve detail.
                self.curve = np.rint(np.minimum(mapped,self.levels*5)).astype(np.uint8)
        if self.curve is None:
            return pixels
        if self.output is None or self.output.shape != pixels.shape:
            self.output = np.empty_like(pixels)
        return cv2.LUT(pixels,self.curve,dst=self.output)
