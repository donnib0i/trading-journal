"""Which account you last worked on is a fact about the whole journal, not a
fact stored inside one account's database.

The old code wrote it with set_meta() *after* activate(), so it landed in the
freshly-opened account's own file while the next process looked for it in the
default one — `j -A longterm` never stuck, and the next bare `j stats` quietly
reported a different account's numbers.
"""
import pytest

from journal import db


@pytest.fixture
def two_accounts(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_db_dir", lambda: tmp_path)
    monkeypatch.setattr(db, "_registry_path", lambda: tmp_path / "accounts.json")
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "journal.db")
    db.register_account("111111111", "alpha")
    db.register_account("222222222", "beta")
    return tmp_path


def test_last_account_survives_switching_databases(two_accounts):
    db.set_last_account("222222222")
    db.activate("222222222")                 # DB_PATH now points elsewhere
    assert db.get_last_account() == "222222222"


def test_last_account_survives_a_fresh_process(two_accounts, monkeypatch):
    db.activate("222222222")
    db.set_last_account("222222222")
    monkeypatch.setattr(db, "DB_PATH", two_accounts / "journal.db")   # new process
    assert db.get_last_account() == "222222222"


def test_last_account_defaults_to_none(two_accounts):
    assert db.get_last_account() is None


def test_last_account_ignores_an_unregistered_value(two_accounts):
    db.set_last_account("999999999")
    assert db.get_last_account() is None, "a removed account must not be reopened"


def test_cli_group_reopens_the_last_account(two_accounts):
    from click.testing import CliRunner
    from journal import cli as cli_mod

    db.set_last_account("222222222")
    CliRunner().invoke(cli_mod.cli, ["patterns"])
    assert db.DB_PATH.name == db.db_path_for("222222222").name


def test_cli_account_flag_records_the_choice(two_accounts):
    from click.testing import CliRunner
    from journal import cli as cli_mod

    CliRunner().invoke(cli_mod.cli, ["-A", "beta", "patterns"])
    assert db.get_last_account() == "222222222"


def test_dashboard_switch_persists_for_the_cli(two_accounts, monkeypatch):
    """Switching account in the dashboard must be what the next `j` opens —
    two tools disagreeing about which account you are looking at is the
    expensive kind of wrong."""
    import json, threading, urllib.request
    from journal.dash import server

    monkeypatch.setattr(server, "enforce_token_permissions", lambda: None)
    httpd = server.make_server("111111111", server.free_port(8899))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_port}"
    try:
        req = urllib.request.Request(
            base + "/api/account", data=json.dumps({"account": "222222222"}).encode(),
            headers={"Content-Type": "application/json",
                     "X-CSRF-Token": server.CSRF_TOKEN, "Origin": base},
            method="POST")
        urllib.request.urlopen(req, timeout=5).read()
    finally:
        httpd.shutdown()
    assert db.get_last_account() == "222222222"
