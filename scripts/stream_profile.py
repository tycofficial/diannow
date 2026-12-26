"""Resolution and bitrate budgets for interactive desktop video."""

PROFILES = {
    "480": (854, 480, 1_500_000),
    "576": (1024, 576, 2_100_000),
    "720": (1280, 720, 4_000_000),
    "1080": (1920, 1080, 8_000_000),
    "1440": (2560, 1440, 12_000_000),
    "2160": (3840, 2160, 24_000_000),
}


def monitor_profile(settings):
    """Limit paired monitor sessions without altering other capture clients."""
    settings = settings if isinstance(settings, dict) else {}
    quality = "2160" if settings.get("quality") == "2160" else "1440"
    fps = 60 if settings.get("fps") == 60 else 120
    return {**settings, "quality": quality, "fps": fps, "fixedProfile": True}


def stream_dimensions(source_width, source_height, quality):
    if str(quality).lower() in {"native", "source"}:
        return max(2, int(source_width) // 2 * 2), max(2, int(source_height) // 2 * 2)
    maximum_width, maximum_height, _ = PROFILES.get(str(quality), PROFILES["480"])
    if source_height > source_width:
        maximum_width, maximum_height = maximum_height, maximum_width
    scale = min(1, maximum_width / max(2, source_width), maximum_height / max(2, source_height))
    width = max(2, int(source_width * scale) // 2 * 2)
    height = max(2, int(source_height * scale) // 2 * 2)
    return width, height


def stream_bitrate(width, height, fps):
    pixels = width * height
    budget = next((value[2] for value in PROFILES.values() if pixels <= value[0] * value[1]), 24_000_000)
    return round(budget * max(0.5, min(2, fps / 60)))


def camera_bitrate(width, height, fps, relayed=False):
    """Start from the actual sensor mode. REMB and the voice pacer remain authoritative."""
    pixels = width * height
    # H.264 camera noise and motion cost more than a static desktop. At
    # 1080p30 this starts around 6.2 Mb/s, with no upscaling of the sensor.
    nominal = max(1_200_000, round(pixels * 3 * (max(15, min(60, fps)) / 30) ** .70))
    return min(nominal, 3_200_000) if relayed else nominal
