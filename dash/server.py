"""Localhost-only HTTP server for the dashboard.

Bound to 127.0.0.1 and never 0.0.0.0 — the ledger and a live brokerage session
are on this machine. Localhost is still reachable by JavaScript on any page the
user has open, so every mutating request needs a CSRF token AND a same-origin
Origin header. Without both, a random website could write trades.
"""
import errno
import json
import os
import re
import secrets
import socket
import stat
import sys
import traceback
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

from .. import db
from . import access, settings, store, views

HERE = Path(__file__).parent
STATIC = HERE / "static"
TEMPLATES = HERE / "templates"

CSRF_TOKEN = secrets.token_urlsafe(32)

CONTENT_TYPES = {".css": "text/css", ".js": "application/javascript",
                 ".html": "text/html; charset=utf-8"}

# Only these keys may cross into the browser, and only as scalars. The raw
# sync result carries trade_map and flat — the entire option history — plus
# whatever the login layer attached. A shallow key filter is not enough: a
# nested dict under a permitted key would ride along untouched.
SYNC_KEYS = ("date", "trade_count", "total_pnl", "sessions", "trades",
             "incomplete", "complete")


def _scalar(value):
    """Numbers, strings, booleans and None only — never a container."""
    return value if isinstance(value, (int, float, str, bool, type(None))) else None


def run_day_sync(account, day):
    """Single-day top-up for one account. Split out so tests can substitute it.

    ingest_robinhood_session writes through the process-global active database,
    so the account must be activated first — passing account_number alone only
    chooses which account is fetched from Robinhood, not which one is written.
    """
    from .. import ingest
    db.activate(account)
    return ingest.ingest_robinhood_session(
        day, account_number=account, profile=db.get_account_login(account))


def run_range_sync(account, start, end):
    """Multi-day top-up for one account. Split out so tests can substitute it,
    same as run_day_sync — and for the same reason: it talks to Robinhood."""
    from .. import ingest
    db.activate(account)
    return ingest.ingest_robinhood_range(
        start, end, account_number=account, profile=db.get_account_login(account))


def month_bounds(month):
    """('2026-08') -> ('2026-08-01', '2026-08-31'). Raises on anything else."""
    if not re.fullmatch(r"\d{4}-\d{2}", month or ""):
        raise ValueError("month must be YYYY-MM")
    year, mon = int(month[:4]), int(month[5:7])
    try:
        first = date(year, mon, 1)
    except ValueError:
        raise ValueError("month must be YYYY-MM")
    last = date(year + (mon == 12), mon % 12 + 1, 1) - timedelta(days=1)
    return first.isoformat(), last.isoformat()


def enforce_token_permissions():
    """The Robinhood session pickle must not be group- or world-readable."""
    tdir = Path.home() / ".tokens"
    if not tdir.exists():
        return
    os.chmod(tdir, stat.S_IRWXU)                       # 0700
    for p in tdir.glob("robinhood*.pickle"):
        os.chmod(p, stat.S_IRUSR | stat.S_IWUSR)       # 0600


def lan_address():
    """This machine's address on the home network, or None.

    Uses a UDP socket to a public address to discover which local interface
    the routing table would use. Nothing is sent — a connect() on UDP only
    fixes the local endpoint — so this does not touch the network and works
    with no route to the internet at all. It beats gethostbyname(hostname),
    which on macOS routinely answers 127.0.0.1 or a stale .local address.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))       # TEST-NET-1, guaranteed unrouted
            addr = s.getsockname()[0]
        except OSError:
            return None
    return None if addr.startswith("127.") else addr


def lan_reachable(ip, port, timeout=3.0):
    """Can something actually connect to us on the LAN address?

    Binding to 0.0.0.0 successfully does not mean the port is reachable. On
    macOS the application firewall blocks inbound connections to binaries it
    does not recognise — and it does so *after* accept(), so the socket is
    bound, the connection appears to open, and the request then dies with an
    empty reply. The failure is completely silent on the serving side and
    looks, from the phone, exactly like a wrong IP address.

    Probing our own LAN address is the only honest check: it traverses the
    same firewall path an actual phone would. Parsing `socketfilterfw
    --getappblocked` was tried first and is not reliable — it answers
    "permitted" for binaries the firewall goes on to block.
    """
    import http.client
    try:
        conn = http.client.HTTPConnection(ip, port, timeout=timeout)
        conn.request("GET", "/static/dash.css")
        ok = conn.getresponse().status == 200
        conn.close()
        return ok
    except Exception:
        return False


def firewall_hint():
    """The command that unblocks this interpreter, for the message."""
    return (f"sudo /usr/libexec/ApplicationFirewall/socketfilterfw "
            f"--add {sys.executable} --unblockapp {sys.executable}")


def free_port(start: int, host: str = "127.0.0.1") -> int:
    for port in range(start, start + 50):
        with socket.socket() as s:
            # SO_REUSEADDR, because HTTPServer sets it too. Without it a
            # socket still in TIME_WAIT from the previous run reads as busy
            # and the dashboard silently moves to the next port — the URL
            # you had open stops working after every restart.
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind((host, port))
                return port
            except OSError:
                continue
    raise RuntimeError("no free port in range")


def _panel_style(view, account):
    """Visibility and order as CSS, so the browser applies layout before first
    paint. Applying it from JS after load flashes hidden panels into view."""
    rules = []
    for i, p in enumerate(views.layout(view, account)):
        if not p["visible"]:
            rules.append(f'#{p["panel"]}{{display:none}}')
        rules.append(f'#{p["panel"]}{{order:{i}}}')
    return "<style>" + "".join(rules) + "</style>"


def _render(name, ctx):
    """Minimal templating: replace {{key}} with the JSON-encoded value.

    Page data is delivered as one JSON blob inside a <script type=
    "application/json"> tag, never interpolated into HTML attributes or
    markup. That blob still sits inside an HTML document, though, so any
    "<" in a string value could influence how the HTML tokenizer parses the
    rest of the page (e.g. "</script>" closes the tag early; "<!--<script"
    puts the tokenizer into script-data-double-escaped state where the
    element's own closing tag no longer applies). Escaping every "<" to
    "\\u003c" prevents any value from being able to do that, and is lossless
    through JSON.parse since "<" has no special meaning in JSON. U+2028/U+2029
    are escaped too because they are valid JSON string characters but invalid
    in a raw JS string literal in some engines — not required inside a
    <script type="application/json"> block, but cheap insurance if this
    templating is ever reused for an inline <script> of executable JS.
    """
    html = (TEMPLATES / name).read_text()
    blob = (json.dumps(ctx, default=str, ensure_ascii=False)
            .replace("<", "\\u003c")
            .replace(" ", "\\u2028")
            .replace(" ", "\\u2029"))
    # view/panel ids come from views.PANELS, a fixed code constant — no
    # user data reaches this string, so there is nothing to escape here.
    view = name.rsplit(".", 1)[0]
    panel_style = _panel_style(view, ctx.get("account")) if view in views.PANELS else ""
    # {{DATA}} must be substituted before {{CSRF}} (and {{PANEL_STYLE}}, for
    # the same reason). If a stored value ever contained the literal text
    # "{{CSRF}}", substituting CSRF first would plant the real token inside
    # the JSON blob, then get serialized right back out to any viewer who
    # can read that value — a live exfiltration path. Doing DATA first means
    # later replacements only ever touch the placeholders written into the
    # template file, not user/broker data.
    return html.replace("{{DATA}}", blob) \
               .replace("{{PANEL_STYLE}}", panel_style) \
               .replace("{{CSRF}}", CSRF_TOKEN)


class Handler(BaseHTTPRequestHandler):
    account = None
    server_version = "journal-dash"
    # None in loopback mode: nothing to guard, because nothing off this
    # machine can open the socket in the first place. Set to an access.Gate
    # by make_server(lan=True), which is the only way the port ever leaves
    # 127.0.0.1.
    gate = None
    # Origins a mutating request may claim. Loopback keeps the pair it always
    # had; LAN mode adds the bound address, because the phone's Origin header
    # is the LAN IP and a same-origin check that rejects it rejects every
    # write from the device the mode exists to serve.
    origins = ()

    # ── plumbing ─────────────────────────────────────────────────────────
    def log_message(self, fmt, *args):
        """Method, path and status only — never tokens, never account numbers.

        BaseHTTPRequestHandler calls this from more than one place with
        different argument shapes:
          - log_request(): log_message('"%s" %s %s', requestline, code, size)
            -> args[1] is the numeric status code.
          - log_error() on a socket timeout before the request line was even
            parsed: log_error("Request timed out: %r", exc) -> only one arg,
            and self.command/self.path may not exist yet on this connection.
        Guard both: never index into args blindly, never assume self.path
        or self.command are set.
        """
        status = args[1] if len(args) > 1 else "-"
        method = getattr(self, "command", "-") or "-"
        path = (getattr(self, "path", "-") or "-").split("?")[0]
        print(f"{method} {path} {status}", file=sys.stderr)

    def _send(self, code, body: bytes, ctype="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code, obj):
        self._send(code, json.dumps(obj, default=str, ensure_ascii=False).encode())

    def _error(self, code, message):
        self._json(code, {"error": message})

    def _server_error(self, exc):
        """A 500 must never leak a traceback, a filesystem path, or account
        data into the browser. Log the real detail server-side (stderr, not
        the access log) and hand the client a fixed, generic message."""
        traceback.print_exc(file=sys.stderr)
        return self._error(500, "internal error")

    def _same_origin(self):
        origin = self.headers.get("Origin")
        if not origin:
            return False
        port = self.server.server_port
        allowed = {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}
        allowed.update(f"http://{h}:{port}" for h in self.origins)
        return origin in allowed

    def _authorised(self):
        return (self.headers.get("X-CSRF-Token") == CSRF_TOKEN
                and self._same_origin())

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > 64_000:
            raise ValueError("payload too large")
        return json.loads(self.rfile.read(length) or b"{}")

    def _day_param(self):
        """?day=YYYY-MM-DD, or None. Rejects anything that is not an ISO date."""
        raw = (parse_qs(urlparse(self.path).query, keep_blank_values=True)
               .get("day") or [None])[0]
        if raw is None:
            return None
        try:
            return date.fromisoformat(raw).isoformat()
        except ValueError:
            raise ValueError("day must be YYYY-MM-DD")

    def _month_param(self):
        """?month=YYYY-MM, or None. Validation lives in views.calendar."""
        return (parse_qs(urlparse(self.path).query, keep_blank_values=True)
                .get("month") or [None])[0]

    # ── the LAN gate ─────────────────────────────────────────────────────
    def _unlocked(self):
        """True when this request may see account data.

        No gate means loopback mode, where the socket itself is the boundary
        and every request is by definition local.
        """
        if self.gate is None:
            return True
        return self.gate.valid(access.session_from_cookie(
            self.headers.get("Cookie")))

    def _unlock_page(self, message="", code=200, token=None):
        html = (TEMPLATES / "unlock.html").read_text()
        # The message is server-authored text from the small fixed set below,
        # never anything the client sent — but escape it anyway so that stays
        # true if someone later passes an exception string through here.
        safe = (message.replace("&", "&amp;").replace("<", "&lt;")
                       .replace(">", "&gt;"))
        body = html.replace("{{MESSAGE}}", safe).encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        if token:
            self.send_header("Set-Cookie", access.cookie_header(token))
        self.end_headers()
        self.wfile.write(body)

    def _redirect(self, to, token=None):
        self.send_response(303)
        self.send_header("Location", to)
        self.send_header("Content-Length", "0")
        if token:
            self.send_header("Set-Cookie", access.cookie_header(token))
        self.end_headers()

    def _try_unlock(self, code):
        """Shared by the QR link (GET) and the typed form (POST)."""
        if self.gate.locked_out():
            return self._unlock_page(
                f"Too many wrong codes. Try again in "
                f"{self.gate.lock_remaining()}s.", code=429)
        token = self.gate.unlock(code)
        if not token:
            return self._unlock_page("That code is not right.", code=401)
        # 303 to a clean URL: if the passcode arrived in a query string from
        # the QR code, this is what gets it out of the address bar before the
        # phone offers to bookmark or share it.
        return self._redirect("/", token=token)

    # ── GET ──────────────────────────────────────────────────────────────
    def do_GET(self):
        path = self.path.split("?")[0]
        try:
            if path == "/favicon.ico":
                # No icon file exists and none should be fetched externally —
                # 204 just tells the browser to stop asking.
                self.send_response(204)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if path.startswith("/static/"):
                # Stylesheet and script stay open: the unlock page needs them
                # to render, and neither carries account data.
                return self._serve_static(path)
            if self.gate is not None:
                if path == "/unlock":
                    # ?c=... is how the QR code delivers the passcode. A bare
                    # /unlock is the typed-entry form.
                    supplied = (parse_qs(urlparse(self.path).query)
                                .get("c") or [None])[0]
                    if supplied is None:
                        return self._unlock_page()
                    return self._try_unlock(supplied)
                if not self._unlocked():
                    return self._unlock_page(code=401)
            if path in ("/live", "/review"):
                try:
                    day = self._day_param()
                except ValueError as exc:
                    return self._error(400, str(exc))
            if path == "/":
                ctx = views.preflight(self.account)
                page = "preflight.html"
            elif path == "/live":
                ctx = views.live(self.account, day)
                ctx["state"] = vars(ctx["state"])
                page = "live.html"
            elif path == "/review":
                ctx = views.review(self.account, day)
                page = "review.html"
            elif path == "/calendar":
                try:
                    ctx = views.calendar(self.account, self._month_param())
                except ValueError as exc:
                    return self._error(400, str(exc))
                page = "calendar.html"
            elif path == "/intro":
                ctx = {"header": views.header(self.account),
                       "values": settings.all_values(self.account)}
                page = "intro.html"
            elif path == "/settings":
                ctx = {"header": views.header(self.account),
                       "values": settings.all_values(self.account),
                       "overrides": settings.overrides(self.account),
                       "defaults": settings.DEFAULTS,
                       "layouts": {v: views.layout(v, self.account)
                                   for v in views.PANELS}}
                page = "settings.html"
            else:
                return self._error(404, "not found")
            ctx["header"] = ctx.get("header") or views.header(self.account)
            return self._send(200, _render(page, ctx).encode(),
                              "text/html; charset=utf-8")
        except Exception as exc:                      # never leak a traceback
            return self._server_error(exc)

    def _serve_static(self, path):
        name = path[len("/static/"):]
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
            return self._error(403, "forbidden")
        target = (STATIC / name).resolve()
        if not str(target).startswith(str(STATIC.resolve())) or not target.exists():
            return self._error(404, "not found")
        ctype = CONTENT_TYPES.get(target.suffix, "application/octet-stream")
        return self._send(200, target.read_bytes(), ctype)

    # ── POST ─────────────────────────────────────────────────────────────
    def do_POST(self):
        if self.gate is not None:
            if self.path.split("?")[0] == "/unlock":
                # The one POST that runs before a session exists, so it
                # cannot carry a CSRF token — there was nobody to issue one
                # to. It is safe without one: the only thing it accepts is
                # the passcode itself, wrong guesses are throttled, and the
                # session cookie it sets is SameSite=Strict, so a hostile
                # page that somehow guessed the code still could not use the
                # session it created.
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                    if length > 4096:
                        raise ValueError("too long")
                    form = parse_qs(self.rfile.read(length).decode("utf-8",
                                                                  "replace"))
                except Exception:
                    return self._unlock_page("Could not read that.", code=400)
                return self._try_unlock((form.get("code") or [""])[0])
            if not self._unlocked():
                return self._error(401, "locked")
        if not self._authorised():
            return self._error(403, "forbidden")
        path = self.path.split("?")[0]
        try:
            body = self._body()
            if not isinstance(body, dict):
                raise ValueError("request body must be a JSON object")
        except Exception:
            return self._error(400, "malformed request body")

        day = body.get("day") or date.today().isoformat()
        try:
            if path == "/api/trade":
                store.add_manual_trade(day, body.get("symbol"), body.get("side"),
                                       body.get("pnl"), account=self.account)
            elif re.fullmatch(r"/api/trade/\d+", path):
                store.edit_trade(int(path.rsplit("/", 1)[1]), body.get("symbol"),
                                 body.get("side"), body.get("pnl"),
                                 account=self.account)
            elif re.fullmatch(r"/api/trade/\d+/note", path):
                # Answers with {state, trades} like every other trade write,
                # so the caller re-renders from one response.
                store.set_trade_note(int(path.split("/")[3]),
                                     body.get("note"), account=self.account)
            elif path == "/api/reflection":
                text = store.set_reflection(day, body.get("text"),
                                            account=self.account)
                return self._json(200, {"text": text})
            elif re.fullmatch(r"/api/trade/\d+/delete", path):
                store.delete_trade(int(path.split("/")[3]), account=self.account)
            elif path == "/api/override":
                reason = body.get("reason")
                if not isinstance(reason, str) or not reason.strip():
                    return self._error(400, "an override needs a reason — it goes in your review")
                state = store.live_state(day, self.account)
                store.record_override(day, reason, state.total_pnl, account=self.account)
            elif path == "/api/settings":
                for key, value in body.get("values", {}).items():
                    settings.set_value(key, value, self.account)
                return self._json(200, {"values": settings.all_values(self.account)})
            elif path == "/api/layout":
                self._save_layout(body)
                return self._json(200, {"ok": True})
            elif path == "/api/account":
                target = body.get("account")
                if not isinstance(target, str) or not target or target not in db.load_registry():
                    return self._error(400, "unknown account")
                Handler.account = target
                db.activate(target)
                db.ensure_schema(target)
                # Switching here also switches what a later `j stats` opens:
                # last_account lives beside the registry, not inside an account
                # database, so the choice survives the process. Without this the
                # dashboard and the CLI silently disagreed about which account
                # you were looking at.
                db.set_last_account(target)
                db.set_active_account(target)
                return self._json(200, views.header(target))
            elif path == "/api/sync-month":
                account = self.account or db.current_account()
                if not account:
                    return self._error(400, "no account selected")
                month = body.get("month")
                start, end = month_bounds(month)          # ValueError -> 400
                result = run_range_sync(account, start, end)
                if "error" in result:
                    return self._error(502, result["error"])
                return self._json(200, {"month": month, "synced": result,
                                        "last_sync": store.mark_synced(account)})
            elif path == "/api/auto-sync":
                enabled = bool(body.get("enabled"))
                account = self.account or db.current_account()
                if not account:
                    return self._error(400, "no account selected")
                return self._json(200,
                                  {"auto_sync": store.set_auto_sync(enabled, account)})
            elif path == "/api/sync":
                account = self.account or db.current_account()
                if not account:
                    return self._error(400, "no account selected")
                before = len(store.day_trades(day, account))
                result = run_day_sync(account, day)
                if "error" in result:
                    return self._error(502, result["error"])
                if "message" in result:
                    return self._json(200, {"message": result["message"]})
                synced = {k: _scalar(result[k]) for k in SYNC_KEYS if k in result}
                synced["replaced_manual"] = before
                return self._json(200, {
                    "synced": synced,
                    "state": vars(store.live_state(day, account)),
                    "trades": store.day_trades(day, account),
                })
            else:
                return self._error(404, "not found")
        except store.SyncedTradeError as exc:
            return self._error(409, str(exc))
        except (ValueError, KeyError) as exc:
            return self._error(400, str(exc))
        except Exception as exc:
            return self._server_error(exc)

        state = store.live_state(day, self.account)
        return self._json(200, {"state": vars(state),
                                "trades": store.day_trades(day, self.account)})

    def _save_layout(self, body):
        # The view is a primary-key column, not free text: an unknown one
        # writes rows no screen ever reads and layout() silently drops.
        if body.get("view") not in views.PANELS:
            raise ValueError("unknown view")
        with db.connect(self.account) as conn:
            for i, panel in enumerate(body.get("panels", [])):
                conn.execute(
                    "INSERT INTO dash_layout (view, panel, visible, sort_order) "
                    "VALUES (?,?,?,?) ON CONFLICT(view, panel) DO UPDATE SET "
                    "visible=excluded.visible, sort_order=excluded.sort_order",
                    (body["view"], panel["panel"], int(panel["visible"]), i),
                )


class _Server(HTTPServer):
    """HTTPServer that does not treat a dropped client as a crash.

    A connection that dies before or during the request line is normal and
    routine: a phone that walks out of wifi range, a browser that opens a
    speculative socket and abandons it, or — the case that made this
    necessary — the macOS firewall accepting a connection and then severing
    it, which surfaces as ENOTCONN on the first read. The stock handler
    prints a full traceback for each one. That buries the actionable
    firewall message in noise and reads, to anyone running this, like the
    dashboard is broken.

    Only connection-level errors are swallowed. A genuine bug in a handler
    still raises, and the existing per-request try/except in do_GET/do_POST
    still logs it and answers 500.
    """

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionError, TimeoutError)):
            return
        if isinstance(exc, OSError) and exc.errno in (
                errno.ENOTCONN, errno.EPIPE, errno.ECONNRESET, errno.ESHUTDOWN):
            return
        super().handle_error(request, client_address)


def make_server(account, port, host="127.0.0.1", gate=None, origins=()):
    """Loopback and unguarded unless the caller asks for otherwise.

    The default is the whole security posture of this dashboard, so it is the
    signature's default too: a caller that says nothing gets 127.0.0.1 with no
    passcode, exactly as before LAN mode existed. `j dash --lan` is the only
    thing in the tree that passes anything else.
    """
    enforce_token_permissions()
    Handler.gate = gate
    Handler.origins = tuple(origins)
    Handler.account = account
    # Once, at startup: an account whose database predates a table (notes,
    # reflections) would otherwise 500 on the first read of that table.
    if account:
        db.ensure_schema(account)
    return _Server((host, port), Handler)
