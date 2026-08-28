import re
from click.testing import CliRunner

from journal import cli, db


def test_dash_command_is_registered():
    assert "dash" in cli.cli.commands


def test_dash_help_documents_the_flags():
    out = CliRunner().invoke(cli.cli, ["dash", "--help"]).output
    assert "--port" in out and "--no-open" in out and "--lan" in out


def test_dash_prints_only_a_loopback_url(monkeypatch):
    """Without --lan it must print only 127.0.0.1 URLs — never 0.0.0.0 or a
    LAN address. This is the guard on the default posture: LAN mode exists
    now, and the plain `j dash` must still be unreachable from the network."""
    class FakeServer:
        server_port = 8765
        def serve_forever(self): raise KeyboardInterrupt
        def server_close(self): pass

    monkeypatch.setattr(cli.dash_server, "make_server",
                        lambda a, p, **kw: FakeServer())
    monkeypatch.setattr(cli.dash_server, "free_port", lambda p, host=None: p)
    monkeypatch.setattr(cli.webbrowser, "open", lambda url: None)
    monkeypatch.setattr(cli.dash_server, "enforce_token_permissions", lambda: None)
    out = CliRunner().invoke(cli.cli, ["dash", "--no-open"]).output
    urls = re.findall(r'https?://[^\s]+', out)
    assert urls, "no URL printed"
    for u in urls:
        assert u.startswith("http://127.0.0.1:"), f"non-loopback URL printed: {u}"


def test_dash_serves_the_account_from_the_flag(tmp_path, monkeypatch):
    """-A must win over any stale active_account meta value."""
    monkeypatch.setattr(db, "_db_dir", lambda: tmp_path)
    monkeypatch.setattr(db, "_registry_path", lambda: tmp_path / "accounts.json")
    db.register_account("111111111", "alpha")
    db.register_account("222222222", "beta")
    db.activate("222222222")
    db.set_active_account("222222222")      # the stale value that caused the bug

    served = {}

    class FakeServer:
        server_port = 8765
        def serve_forever(self): raise KeyboardInterrupt
        def server_close(self): pass

    def fake_make_server(account, port, **kw):
        served["account"] = account
        served.update(kw)
        return FakeServer()

    monkeypatch.setattr(cli.dash_server, "make_server", fake_make_server)
    monkeypatch.setattr(cli.dash_server, "free_port", lambda p, host=None: p)
    monkeypatch.setattr(cli.dash_server, "enforce_token_permissions", lambda: None)
    CliRunner().invoke(cli.cli, ["-A", "alpha", "dash", "--no-open"])
    assert served["account"] == "111111111"


def test_current_account_follows_the_active_database(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_db_dir", lambda: tmp_path)
    monkeypatch.setattr(db, "_registry_path", lambda: tmp_path / "accounts.json")
    db.register_account("111111111", "alpha")
    db.register_account("222222222", "beta")
    db.activate("111111111")
    assert db.current_account() == "111111111"
    db.activate("222222222")
    assert db.current_account() == "222222222"


def test_default_dash_binds_loopback_and_sets_no_gate(monkeypatch):
    """The two arguments that decide whether the ledger is exposed."""
    captured = {}

    class FakeServer:
        server_port = 8765
        def serve_forever(self): raise KeyboardInterrupt
        def server_close(self): pass

    def fake_make_server(account, port, **kw):
        captured.update(kw)
        return FakeServer()

    monkeypatch.setattr(cli.dash_server, "make_server", fake_make_server)
    monkeypatch.setattr(cli.dash_server, "free_port", lambda p, host=None: p)
    monkeypatch.setattr(cli.dash_server, "enforce_token_permissions", lambda: None)
    CliRunner().invoke(cli.cli, ["dash", "--no-open"])
    assert captured["host"] == "127.0.0.1"
    assert captured["gate"] is None


def test_lan_mode_binds_all_interfaces_behind_a_gate(monkeypatch):
    """--lan is the only path that may open the port up, and it may never do
    so without a passcode gate attached."""
    captured = {}

    class FakeServer:
        server_port = 8765
        def serve_forever(self): raise KeyboardInterrupt
        def server_close(self): pass

    def fake_make_server(account, port, **kw):
        captured.update(kw)
        return FakeServer()

    monkeypatch.setattr(cli.dash_server, "make_server", fake_make_server)
    monkeypatch.setattr(cli.dash_server, "free_port", lambda p, host=None: p)
    monkeypatch.setattr(cli.dash_server, "enforce_token_permissions", lambda: None)
    monkeypatch.setattr(cli.dash_server, "lan_address", lambda: "192.168.1.50")
    # Without this the CLI spawns a thread that really dials 192.168.1.50 to
    # check the firewall, which the suite's network guard then blocks — and
    # the resulting warning prints over every later test's output.
    monkeypatch.setattr(cli.dash_server, "lan_reachable", lambda *a, **k: True)
    out = CliRunner().invoke(cli.cli, ["dash", "--lan", "--no-open"]).output

    assert captured["host"] == "0.0.0.0"
    assert captured["gate"] is not None
    assert captured["origins"] == ("192.168.1.50",)
    # The phone URL and a passcode both have to reach the terminal, or the
    # mode is unusable.
    assert "192.168.1.50:8765" in out
    assert re.search(r"Passcode:\s+[2-9A-HJ-NP-Z]{4}-[2-9A-HJ-NP-Z]{4}", out)


def test_lan_mode_refuses_to_start_with_no_network(monkeypatch):
    """Better a clear refusal than a dashboard bound to nothing reachable."""
    monkeypatch.setattr(cli.dash_server, "free_port", lambda p, host=None: p)
    monkeypatch.setattr(cli.dash_server, "enforce_token_permissions", lambda: None)
    monkeypatch.setattr(cli.dash_server, "lan_address", lambda: None)
    called = []
    monkeypatch.setattr(cli.dash_server, "make_server",
                        lambda *a, **k: called.append(1))
    result = CliRunner().invoke(cli.cli, ["dash", "--lan", "--no-open"])
    assert result.exit_code != 0
    assert "No network address" in result.output
    assert not called, "server must not be created when there is no LAN address"


def test_lan_mode_warns_when_the_port_is_bound_but_unreachable(monkeypatch):
    """Bound is not reachable. A firewall that eats connections is silent on
    this side, so the only thing standing between it and an afternoon of
    debugging a phone is this message."""
    class FakeServer:
        server_port = 8765
        def serve_forever(self): raise KeyboardInterrupt
        def server_close(self): pass

    monkeypatch.setattr(cli.dash_server, "make_server",
                        lambda a, p, **kw: FakeServer())
    monkeypatch.setattr(cli.dash_server, "free_port", lambda p, host=None: p)
    monkeypatch.setattr(cli.dash_server, "enforce_token_permissions", lambda: None)
    monkeypatch.setattr(cli.dash_server, "lan_address", lambda: "192.168.1.50")
    monkeypatch.setattr(cli.dash_server, "lan_reachable", lambda *a, **k: False)
    # The warning runs on a daemon thread; call it directly so the assertion
    # is not racing serve_forever.
    out = CliRunner().invoke(cli.cli, ["dash", "--lan", "--no-open"]).output
    cli._warn_if_unreachable("192.168.1.50", 8765)
    assert "192.168.1.50" in out


def test_unreachable_warning_names_the_firewall_fix(monkeypatch, capsys):
    monkeypatch.setattr(cli.dash_server, "lan_reachable", lambda *a, **k: False)
    cli._warn_if_unreachable("192.168.1.50", 8765)
    out = capsys.readouterr().out
    assert "socketfilterfw" in out
    assert "nothing can connect" in out


def test_no_warning_when_the_port_is_reachable(monkeypatch, capsys):
    monkeypatch.setattr(cli.dash_server, "lan_reachable", lambda *a, **k: True)
    cli._warn_if_unreachable("192.168.1.50", 8765)
    assert capsys.readouterr().out == ""
