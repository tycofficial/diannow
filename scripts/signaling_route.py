"""Proxy selection for a single DIANNOW desktop connection."""
import socket


def uses_system_proxy(config):
    mode = config.get("proxyMode", "auto")
    if mode not in ("auto", "direct"):
        raise ValueError("proxyMode must be auto or direct")
    return mode == "auto"


def signaling_proxy(config):
    if not uses_system_proxy(config):
        return None
    try:
        with socket.create_connection(("127.0.0.1", 7890), timeout=0.2):
            return "http://127.0.0.1:7890"
    except OSError:
        return None


def idle_poll_delay(elapsed):
    """Preserve the 400 ms idle interval on signaling stores that reply immediately."""
    return max(0.0, 0.4 - max(0.0, elapsed))
