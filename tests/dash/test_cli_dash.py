import re
from click.testing import CliRunner

from journal import cli, db


def test_dash_command_is_registered():
    assert "dash" in cli.cli.commands


def test_dash_help_documents_the_flags():
    out = CliRunner().invoke(cli.cli, ["dash", "--help"]).output
    assert "--port" in out and "--no-open" in out


def test_dash_prints_only_a_loopback_url(monkeypatch):
    """It must print only 127.0.0.1 URLs — never 0.0.0.0 or a LAN address."""
    class FakeServer:
        server_port = 8765
        def serve_forever(self): raise KeyboardInterrupt
        def server_close(self): pass

    monkeypatch.setattr(cli.dash_server, "make_server", lambda a, p: FakeServer())
    monkeypatch.setattr(cli.dash_server, "free_port", lambda p: p)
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

    def fake_make_server(account, port):
        served["account"] = account
        return FakeServer()

    monkeypatch.setattr(cli.dash_server, "make_server", fake_make_server)
    monkeypatch.setattr(cli.dash_server, "free_port", lambda p: p)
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
