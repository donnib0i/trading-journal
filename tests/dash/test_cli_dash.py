from click.testing import CliRunner

from journal import cli


def test_dash_command_is_registered():
    assert "dash" in cli.cli.commands


def test_dash_help_documents_the_flags():
    out = CliRunner().invoke(cli.cli, ["dash", "--help"]).output
    assert "--port" in out and "--no-open" in out


def test_dash_reports_the_bound_url(monkeypatch):
    """It must print a 127.0.0.1 URL — never 0.0.0.0 or a LAN address."""
    class FakeServer:
        server_port = 8765
        def serve_forever(self): raise KeyboardInterrupt
        def server_close(self): pass

    monkeypatch.setattr(cli.dash_server, "make_server", lambda a, p: FakeServer())
    monkeypatch.setattr(cli.dash_server, "free_port", lambda p: p)
    monkeypatch.setattr(cli.webbrowser, "open", lambda url: None)
    out = CliRunner().invoke(cli.cli, ["dash", "--no-open"]).output
    assert "127.0.0.1:8765" in out
    assert "0.0.0.0" not in out
