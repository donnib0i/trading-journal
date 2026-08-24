"""Suite-wide guards.

Nothing here may touch the network. Two ways it used to happen:

  * `j preflight` and `j review` call the Anthropic API when
    ANTHROPIC_API_KEY is set, so a developer with the key exported turned a
    30-second suite into minutes of billed, non-deterministic API calls.
  * `j accounts` logs in to Robinhood. A test that invoked it just to
    exercise the CLI group hung on the broker instead of failing.

Both were silent about why the suite got slow. A blocked socket fails
immediately and says which test did it.
"""
import socket

import pytest

_real_connect = socket.socket.connect
_real_connect_ex = socket.socket.connect_ex


def _is_local(address):
    try:
        host = address[0]
    except (TypeError, IndexError):
        return False
    return host in ("127.0.0.1", "::1", "localhost", "0.0.0.0")


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "network: this test must be allowed to dial a non-loopback address")


@pytest.fixture(autouse=True)
def no_network(monkeypatch, request):
    """Loopback stays open — the dashboard tests serve real HTTP on it.

    @pytest.mark.network exempts a test that needs a real off-box address:
    proving the server is NOT reachable on the LAN means trying it.
    """
    if request.node.get_closest_marker("network"):
        return
    def guard(self, address, *args, **kwargs):
        if not _is_local(address):
            raise AssertionError(
                f"test tried to reach {address!r}; the suite must not use the "
                f"network — stub the broker or AI call instead")
        return _real_connect(self, address, *args, **kwargs)

    def guard_ex(self, address, *args, **kwargs):
        if not _is_local(address):
            raise AssertionError(f"test tried to reach {address!r}")
        return _real_connect_ex(self, address, *args, **kwargs)

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(socket.socket, "connect", guard)
    monkeypatch.setattr(socket.socket, "connect_ex", guard_ex)
