"""Verify per-connection proxy policy and idle poll pacing without a desktop session."""
from unittest.mock import patch

from signaling_route import idle_poll_delay, signaling_proxy, uses_system_proxy


with patch("signaling_route.socket.create_connection") as connect:
    assert not uses_system_proxy({"proxyMode": "direct"})
    assert signaling_proxy({"proxyMode": "direct"}) is None
    connect.assert_not_called()
    assert uses_system_proxy({})
    assert signaling_proxy({}) == "http://127.0.0.1:7890"
    connect.assert_called_once_with(("127.0.0.1", 7890), timeout=0.2)
    connect.side_effect = OSError()
    assert signaling_proxy({"proxyMode": "auto"}) is None

try:
    uses_system_proxy({"proxyMode": "invalid"})
except ValueError:
    pass
else:
    raise AssertionError("Invalid proxy setting accepted")

assert idle_poll_delay(0) == 0.4
assert abs(idle_poll_delay(0.1) - 0.3) < 1e-8
assert idle_poll_delay(1) == 0
print("Verified direct and automatic signaling routes and idle poll cadence.")
