"""Real-time computational night vision and daytime clarity for the Windows camera stream."""
from contextlib import suppress
import ctypes as c
import time

import cv2
import numpy as np

from audio_routing import call

# IAMCameraControl property IDs
EXPOSURE = 4
# IAMVideoProcAmp property IDs
SHARPNESS = 4
GAMMA = 5
BACKLIGHT = 8

AUTO, MANUAL = 1, 2
MODES = ('auto', 'night', 'off')


def _read_range(iface, prop):
    lptr = c.POINTER(c.c_long)
    vals = [c.c_long() for _ in range(5)]
    call(iface, 3, c.c_long, *([lptr] * 5))(prop, *(c.byref(v) for v in vals))
    return tuple(v.value for v in vals)


def _read_prop(iface, prop):
    lptr = c.POINTER(c.c_long)
    value, flags = c.c_long(), c.c_long()
    call(iface, 5, c.c_long, lptr, lptr)(prop, c.byref(value), c.byref(flags))
    return value.value, flags.value


def _write_prop(iface, prop, value, flags):
    call(iface, 4, c.c_long, c.c_long, c.c_long)(prop, int(value), int(flags))


def _quantize(value, minimum, maximum, step):
    step = max(1, int(step))
    clamped = max(minimum, min(maximum, int(value)))
    return minimum + ((clamped - minimum) // step) * step


class LowLight:
    """Motion-adaptive multi-frame night vision + daytime clarity with safe UVC ISP tuning.

    Never forces UVC exposure into MANUAL mode, because laptop UVC webcams
    (such as SunplusIT) disable hardware Auto-Gain (AGC) and Low-Light
    Compensation the moment manual exposure is set — slashing raw brightness
    and dropping frame rate to 8 fps motion blur. Instead we preserve hardware
    AUTO exposure/AGC, boost pre-MJPEG 10-bit ISP gamma & backlight metering in
    dark rooms, and run fast motion-adaptive temporal accumulation, dual-band
    10-bit shadow tone-mapping, CLAHE local contrast, and noise-gated coring
    sharpening in real time.
    """

    def __init__(self, control=None, proc_amp=None, mode='auto'):
        if isinstance(control, tuple):
            control, extra_amp = control
            if proc_amp is None:
                proc_amp = extra_amp
        self.control = control
        self.proc_amp = proc_amp
        self.mode = mode if mode in MODES else 'auto'
        self._requested_mode = self.mode

        self.exp_original = None
        self.exp_changed = False
        self.amp_meta = {}
        self.amp_original = {}
        self.amp_current = {}
        self.amp_changed = set()
        self.hw_profile = 'off'  # 'off' | 'day' | 'night'
        self._hw_dark_since = None
        self._hw_bright_since = None

        self.darkness = 0.0
        self.black_floor = 0.0
        self.p80_ema = 128.0
        self.spread_ema = 0.0
        self.next_check = 0.0
        self.lut_full = None
        self.lut_shadow = None
        self.clahe_day = cv2.createCLAHE(clipLimit=1.45, tileGridSize=(8, 8))
        self.clahe_night = cv2.createCLAHE(clipLimit=2.7, tileGridSize=(8, 8))
        self.clahe_bw = cv2.createCLAHE(clipLimit=3.1, tileGridSize=(8, 8))

        self._shape = None
        self.acc_y = None
        self.acc_cr_half = None
        self.acc_cb_half = None
        self._y_f = None
        self._diff = None
        self._alpha = None
        self._out_ycrcb = None
        self._out_bgr = None

        self._init_hardware()

    def _init_hardware(self):
        # Keep exposure in AUTO whenever supported so hardware AGC & LLC stay active.
        if self.control:
            with suppress(OSError):
                _, _, _, _, supported = _read_range(self.control, EXPOSURE)
                self.exp_original = _read_prop(self.control, EXPOSURE)
                if supported & AUTO and not (self.exp_original[1] & AUTO):
                    _write_prop(self.control, EXPOSURE, self.exp_original[0], AUTO)
                    self.exp_changed = True
        if self.proc_amp:
            for prop in (SHARPNESS, GAMMA, BACKLIGHT):
                with suppress(OSError):
                    meta = _read_range(self.proc_amp, prop)
                    current = _read_prop(self.proc_amp, prop)
                    self.amp_meta[prop] = meta
                    self.amp_original[prop] = current
                    self.amp_current[prop] = current

    def _set_amp(self, prop, value, flags=MANUAL):
        if not self.proc_amp or prop not in self.amp_meta:
            return
        minimum, maximum, step, _, caps = self.amp_meta[prop]
        if flags == MANUAL and not (caps & MANUAL):
            return
        value = _quantize(value, minimum, maximum, step)
        if self.amp_current.get(prop) == (value, flags):
            return
        try:
            _write_prop(self.proc_amp, prop, value, flags)
            self.amp_current[prop] = (value, flags)
            self.amp_changed.add(prop)
        except OSError:
            self.amp_meta.pop(prop, None)

    def _apply_hw_profile(self, profile):
        if profile == self.hw_profile:
            return
        self.hw_profile = profile
        if not self.proc_amp or not self.amp_meta:
            return
        if profile == 'off':
            for prop in list(self.amp_changed):
                orig = self.amp_original.get(prop)
                if orig:
                    self._set_amp(prop, *orig)
            return
        if profile == 'night':
            # Lift 10-bit ISP gamma & backlight metering BEFORE 8-bit MJPEG compression
            # and keep hardware sharpness restrained so MJPEG noise isn't pre-sharpened.
            if GAMMA in self.amp_meta:
                _, maximum, _, _, _ = self.amp_meta[GAMMA]
                self._set_amp(GAMMA, maximum, MANUAL)
            if BACKLIGHT in self.amp_meta:
                _, maximum, _, _, _ = self.amp_meta[BACKLIGHT]
                self._set_amp(BACKLIGHT, maximum, MANUAL)
            if SHARPNESS in self.amp_meta:
                minimum, _, step, default, _ = self.amp_meta[SHARPNESS]
                self._set_amp(SHARPNESS, max(minimum, default - step), MANUAL)
        else:
            # Daytime: restore native gamma & backlight, apply crisp optical sharpness (+2).
            if GAMMA in self.amp_meta:
                self._set_amp(GAMMA, *self.amp_original[GAMMA])
            if BACKLIGHT in self.amp_meta:
                self._set_amp(BACKLIGHT, *self.amp_original[BACKLIGHT])
            if SHARPNESS in self.amp_meta:
                _, maximum, step, default, _ = self.amp_meta[SHARPNESS]
                boost = min(maximum, default + 2 * max(1, step))
                self._set_amp(SHARPNESS, boost, MANUAL)
        # Re-evaluate tone LUT quickly after an ISP change.
        self.next_check = 0.0

    def _update_hardware(self, p80, now, first):
        if not self.proc_amp or not self.amp_meta:
            return
        if self.mode == 'off':
            self._hw_dark_since = self._hw_bright_since = None
            self._apply_hw_profile('off')
            return
        if self.hw_profile == 'night':
            self._hw_dark_since = None
            # Account for ~30-level raw luma lift from hardware ISP gamma=max.
            if p80 >= 145.0:
                if self._hw_bright_since is None:
                    self._hw_bright_since = now
                if now - self._hw_bright_since >= 0.55:
                    self._apply_hw_profile('day')
                    self._hw_bright_since = None
            else:
                self._hw_bright_since = None
        else:
            self._hw_bright_since = None
            if p80 <= 78.0:
                if self._hw_dark_since is None:
                    self._hw_dark_since = now
                if (first and p80 <= 62.0) or (now - self._hw_dark_since >= 0.35):
                    self._apply_hw_profile('night')
                    self._hw_dark_since = None
            else:
                self._hw_dark_since = None
                if self.hw_profile == 'off':
                    self._apply_hw_profile('day')

    def restore(self):
        if self.exp_changed and self.exp_original and self.control:
            with suppress(OSError):
                _write_prop(self.control, EXPOSURE, *self.exp_original)
        if self.proc_amp:
            for prop in list(self.amp_changed):
                orig = self.amp_original.get(prop)
                if orig:
                    with suppress(OSError):
                        _write_prop(self.proc_amp, prop, *orig)
        self.hw_profile = 'off'

    def set_mode(self, mode):
        if mode in MODES:
            self._requested_mode = mode

    def _sync_mode(self):
        requested = self._requested_mode
        if requested == self.mode:
            return
        self.mode = requested
        self.lut_full = self.lut_shadow = None
        self.next_check = 0.0
        if requested == 'off':
            self.acc_y = self.acc_cr_half = self.acc_cb_half = None
            self._apply_hw_profile('off')

    def _ensure_buffers(self, h, w):
        if self._shape == (h, w):
            return
        self._shape = (h, w)
        self.acc_y = self.acc_cr_half = self.acc_cb_half = None
        self._y_f = np.empty((h, w), dtype=np.float32)
        self._diff = np.empty((h, w), dtype=np.float32)
        self._alpha = np.empty((h, w), dtype=np.float32)
        self._out_ycrcb = np.empty((h, w, 3), dtype=np.uint8)
        self._out_bgr = np.empty((h, w, 3), dtype=np.uint8)

    def _eval_curve(self, x, dark, bw_mode):
        if dark < 0.20 and not bw_mode:
            # Daytime glare dehaze: gently pull down veiling black floor, keep 0->0 and 255->255.
            veil = min(max(0.0, self.black_floor - 5.0) * 0.62, 22.0)
            if veil > 1.0:
                scale = 255.0 / max(200.0, 255.0 - veil)
                mapped = np.clip((x - veil) * scale, 0.0, 255.0)
                knee = veil * 1.5
                at_knee = max(0.0, (knee - veil) * scale)
                mapped = np.where(x < knee, x * (at_knee / max(1e-3, knee)), mapped)
                return np.rint(np.clip(mapped, 0.0, 255.0)).astype(np.uint8)
            return np.rint(np.clip(x, 0.0, 255.0)).astype(np.uint8)
        # Night dark-current veil removal (bounded by scene dynamic range so dim rooms never crush).
        dynamic_range = max(0.0, self.p80_ema - self.black_floor)
        veil = min(max(0.0, self.black_floor - 2.0) * 0.45, dynamic_range * 0.35, 14.0)
        xw = np.maximum(0.0, x - veil)
        if veil > 0.5:
            knee = veil * 1.4
            xw = np.where(x < knee, x * (0.4 / 1.4), xw)
        yn = xw * (1.0 / 255.0)
        eff_p80 = max(6.0, self.p80_ema - veil)
        target_p80 = 175.0 if bw_mode else 160.0
        max_gain = 7.2 if bw_mode else 5.5
        gain = float(np.clip(target_p80 / eff_p80, 1.0, max_gain))
        lift = max(dark, 0.50 if bw_mode else 0.0)
        gamma = 1.0 - lift * (0.46 if bw_mode else 0.40)
        lifted = (gain * yn) / (1.0 + (gain - 1.0) * np.power(np.maximum(yn, 1e-6), 0.92))
        g_mapped = np.power(np.maximum(yn, 0.0), gamma)
        curve = (0.65 * lifted + 0.35 * g_mapped) * 255.0
        curve = np.minimum(curve, x * (7.5 if bw_mode else 6.0))
        return np.rint(np.clip(curve, 0.0, 255.0)).astype(np.uint8)

    def _build_luts(self, bw_mode):
        full = self._eval_curve(np.arange(256, dtype=np.float32), self.darkness, bw_mode)
        full[0], full[255] = 0, 255
        # Sub-LSB shadow band: covers [0.00 .. 63.50] in 0.25-LSB steps (indices 0..254).
        shadow = self._eval_curve(np.arange(256, dtype=np.float32) * 0.25, self.darkness, bw_mode)
        shadow[0], shadow[255] = 0, 255
        full[:64] = 255
        self.lut_full = full
        self.lut_shadow = shadow

    def enhance(self, pixels, now=None):
        self._sync_mode()
        if self.mode == 'off':
            return pixels
        now = time.perf_counter() if now is None else now
        h, w = pixels.shape[:2]
        self._ensure_buffers(h, w)
        bw_mode = (self.mode == 'night')

        if bw_mode:
            y_u8 = cv2.cvtColor(pixels, cv2.COLOR_BGR2GRAY)
            cr_u8 = cb_u8 = None
        else:
            ycrcb = cv2.cvtColor(pixels, cv2.COLOR_BGR2YCrCb)
            y_u8 = ycrcb[:, :, 0]
            cr_u8 = ycrcb[:, :, 1]
            cb_u8 = ycrcb[:, :, 2]

        if now >= self.next_check or self.lut_full is None:
            first = self.acc_y is None and self.next_check == 0.0
            self.next_check = now + 0.18
            step_y = max(1, min(8, h // 8))
            step_x = max(1, min(8, w // 8))
            y_sub = y_u8[::step_y, ::step_x]
            p2, p80, p95 = (float(v) for v in np.percentile(y_sub, [2, 80, 95]))
            spread = p95 - p2
            self._update_hardware(p80, now, first)
            hw_lifted = self.hw_profile == 'night' and GAMMA in self.amp_changed
            ref_hi = 115.0 if hw_lifted else 98.0
            ref_lo = 24.0 if hw_lifted else 16.0
            target_dark = float(np.clip((ref_hi - p80) / (ref_hi - ref_lo), 0.0, 1.0))
            if first:
                self.darkness = target_dark
                self.black_floor = p2
                self.p80_ema = p80
                self.spread_ema = spread
            else:
                self.darkness += (target_dark - self.darkness) * 0.30
                self.black_floor += (p2 - self.black_floor) * 0.22
                self.p80_ema += (p80 - self.p80_ema) * 0.30
                self.spread_ema += (spread - self.spread_ema) * 0.35
            self._build_luts(bw_mode)

        dark = self.darkness
        # Bright flat/synthetic frames without contrast or haze pass straight through.
        if not bw_mode and dark < 0.025 and self.spread_ema < 4.0:
            self.acc_y = self.acc_cr_half = self.acc_cb_half = None
            return pixels

        # 1. Motion-adaptive multi-frame temporal accumulation (float32 OpenCV SIMD).
        np.copyto(self._y_f, y_u8, casting='unsafe')
        if self.acc_y is None:
            self.acc_y = self._y_f.copy()
            if not bw_mode and dark > 0.12:
                hw, hh = max(2, w // 2), max(2, h // 2)
                self.acc_cr_half = cv2.resize(cr_u8, (hw, hh), interpolation=cv2.INTER_AREA).astype(np.float32)
                self.acc_cb_half = cv2.resize(cb_u8, (hw, hh), interpolation=cv2.INTER_AREA).astype(np.float32)
        else:
            sw, sh = max(2, w // 4), max(2, h // 4)
            cur_s = cv2.resize(self._y_f, (sw, sh), interpolation=cv2.INTER_AREA)
            acc_s = cv2.resize(self.acc_y, (sw, sh), interpolation=cv2.INTER_AREA)
            # Instant snap on sudden room/screen-fill-light illumination jump.
            if abs(float(np.mean(cur_s)) - float(np.mean(acc_s))) > 18.0:
                np.copyto(self.acc_y, self._y_f)
                self.acc_cr_half = self.acc_cb_half = None
                self.next_check = 0.0
            else:
                diff_s = cv2.blur(cv2.absdiff(cur_s, acc_s), (3, 3))
                alpha_static = 0.11 if (bw_mode or dark > 0.35) else (0.50 - 0.35 * dark)
                mot_thr = 1.6 + 0.015 * self.p80_ema
                mot_span = 4.5 + 0.04 * self.p80_ema
                alpha_s = np.clip(
                    alpha_static + (diff_s - mot_thr) * ((1.0 - alpha_static) / mot_span),
                    alpha_static, 1.0,
                )
                cv2.resize(alpha_s, (w, h), dst=self._alpha, interpolation=cv2.INTER_LINEAR)
                cv2.subtract(self._y_f, self.acc_y, dst=self._diff)
                cv2.multiply(self._diff, self._alpha, dst=self._diff)
                cv2.add(self.acc_y, self._diff, dst=self.acc_y)

                if not bw_mode and dark > 0.12:
                    hw, hh = max(2, w // 2), max(2, h // 2)
                    cr_h = cv2.resize(cr_u8, (hw, hh), interpolation=cv2.INTER_AREA).astype(np.float32)
                    cb_h = cv2.resize(cb_u8, (hw, hh), interpolation=cv2.INTER_AREA).astype(np.float32)
                    if self.acc_cr_half is None or self.acc_cr_half.shape != cr_h.shape:
                        self.acc_cr_half, self.acc_cb_half = cr_h, cb_h
                    else:
                        c_alpha = cv2.resize(
                            np.maximum(alpha_s * 0.72, alpha_static * 0.72),
                            (hw, hh), interpolation=cv2.INTER_LINEAR,
                        )
                        cv2.subtract(cr_h, self.acc_cr_half, dst=cr_h)
                        cv2.multiply(cr_h, c_alpha, dst=cr_h)
                        cv2.add(self.acc_cr_half, cr_h, dst=self.acc_cr_half)
                        cv2.subtract(cb_h, self.acc_cb_half, dst=cb_h)
                        cv2.multiply(cb_h, c_alpha, dst=cb_h)
                        cv2.add(self.acc_cb_half, cb_h, dst=self.acc_cb_half)

        # 2. Dual-band 10-bit shadow tone-mapping directly from float32 acc_y.
        hi_u8 = cv2.convertScaleAbs(self.acc_y, alpha=1.0)
        lo_u8 = cv2.convertScaleAbs(self.acc_y, alpha=4.0)
        y_lifted = cv2.min(cv2.LUT(hi_u8, self.lut_full), cv2.LUT(lo_u8, self.lut_shadow))

        # 3. Local contrast enhancement (CLAHE on real camera dimensions).
        if min(h, w) >= 64:
            if bw_mode:
                y_clahe = self.clahe_bw.apply(y_lifted)
                y_local = cv2.addWeighted(y_lifted, 0.32, y_clahe, 0.68, 0)
            elif dark > 0.15:
                y_clahe = self.clahe_night.apply(y_lifted)
                w_c = 0.28 + 0.36 * dark
                y_local = cv2.addWeighted(y_lifted, 1.0 - w_c, y_clahe, w_c, 0)
            else:
                y_clahe = self.clahe_day.apply(y_lifted)
                y_local = cv2.addWeighted(y_lifted, 0.65, y_clahe, 0.35, 0)
        else:
            y_local = y_lifted

        # 4. Pure uint8 AVX2 noise-gated coring unsharp mask + flat-area micro-smoothing.
        blur = cv2.GaussianBlur(y_local, (5, 5), 1.2)
        pos = cv2.subtract(y_local, blur)
        neg = cv2.subtract(blur, y_local)
        thr = int(round(3 + 5 * dark)) if not bw_mode else int(round(4 + 5 * dark))
        if (dark > 0.25 or bw_mode) and min(h, w) >= 64:
            flat_mask = cv2.compare(cv2.max(pos, neg), thr, cv2.CMP_LE)
            smooth_mix = cv2.addWeighted(y_local, 0.42, blur, 0.58, 0)
            cv2.copyTo(smooth_mix, flat_mask, y_local)
        pos_c = cv2.subtract(pos, thr)
        neg_c = cv2.subtract(neg, thr)
        sharp_gain = 0.85 if bw_mode else (0.72 - 0.12 * dark)
        y_out = cv2.addWeighted(y_local, 1.0, pos_c, sharp_gain, 0.0)
        y_out = cv2.addWeighted(y_out, 1.0, neg_c, -sharp_gain, 0.0)

        if bw_mode:
            cv2.cvtColor(y_out, cv2.COLOR_GRAY2BGR, dst=self._out_bgr)
            return self._out_bgr

        # 5. Quarter-res chroma denoising in low light; clean natural color in daylight.
        if dark > 0.12 and self.acc_cr_half is not None:
            cw, ch = max(2, w // 4), max(2, h // 4)
            cr_s = cv2.GaussianBlur(
                cv2.resize(self.acc_cr_half, (cw, ch), interpolation=cv2.INTER_AREA), (5, 5), 0)
            cb_s = cv2.GaussianBlur(
                cv2.resize(self.acc_cb_half, (cw, ch), interpolation=cv2.INTER_AREA), (5, 5), 0)
            sat = 1.0 - 0.38 * dark
            cr_u = cv2.convertScaleAbs(cr_s, alpha=sat, beta=128.0 * (1.0 - sat))
            cb_u = cv2.convertScaleAbs(cb_s, alpha=sat, beta=128.0 * (1.0 - sat))
            cr_out = cv2.resize(cr_u, (w, h), interpolation=cv2.INTER_LINEAR)
            cb_out = cv2.resize(cb_u, (w, h), interpolation=cv2.INTER_LINEAR)
        elif dark > 0.12:
            sat = 1.0 - 0.38 * dark
            cr_out = cv2.convertScaleAbs(cr_u8, alpha=sat, beta=128.0 * (1.0 - sat))
            cb_out = cv2.convertScaleAbs(cb_u8, alpha=sat, beta=128.0 * (1.0 - sat))
        else:
            sat = 1.06
            cr_out = cv2.convertScaleAbs(cr_u8, alpha=sat, beta=128.0 * (1.0 - sat))
            cb_out = cv2.convertScaleAbs(cb_u8, alpha=sat, beta=128.0 * (1.0 - sat))

        cv2.merge((y_out, cr_out, cb_out), dst=self._out_ycrcb)
        cv2.cvtColor(self._out_ycrcb, cv2.COLOR_YCrCb2BGR, dst=self._out_bgr)
        return self._out_bgr
