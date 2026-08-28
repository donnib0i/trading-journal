"""The passcode gate that guards LAN mode.

The dashboard binds to loopback by default and that default has not changed.
`j dash --lan` is the deliberate opt-in that puts it on the home network so a
phone can reach it during the session — and the moment it leaves loopback,
"anyone who can open a socket" stops being an acceptable definition of "the
person who owns this account". Everything in this file exists to close that
gap.

The design decisions worth knowing, because each one is load-bearing:

* **The passcode is generated per run and never stored.** There is no
  password file to leak, no hash to crack offline, and no stale credential
  that outlives the session. Stopping the dashboard revokes it. The cost is
  that a phone must be unlocked again after a restart — which is the correct
  trade for a screen showing a live brokerage ledger.

* **The passcode is not the session credential.** Unlocking exchanges it for
  a random session token held in memory. The passcode therefore appears in
  exactly one request; every later request carries a token that means nothing
  anywhere else. The QR code can then encode the passcode in a URL without
  that URL being a permanent key to the account.

* **Attempts are throttled, hard.** An 8-character code from a 32-character
  alphabet is 2^40 possibilities, which is far beyond an online guessing
  attack already — but a lockout costs nothing and turns "far beyond" into
  "not worth starting". The counter is global rather than per-IP on purpose:
  a per-IP counter is trivially defeated by an attacker who can pick source
  addresses, and on a home LAN there is exactly one legitimate user.

* **Comparisons are constant-time.** Both the passcode and the session token
  are compared with `secrets.compare_digest`. Neither is high-value enough to
  make a timing attack likely; using the safe comparison is free.
"""
import secrets
import time
from http.cookies import SimpleCookie

# No 0/O, no 1/I/L — the whole point of this alphabet is that the code can be
# read off a terminal and typed into a phone without a second attempt.
ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
PASSCODE_LEN = 8

COOKIE_NAME = "journal_dash"

# Five wrong codes buys a two-minute silence. Long enough that guessing is
# hopeless, short enough that fat-fingering it on a phone keyboard five times
# does not end the session.
MAX_ATTEMPTS = 5
LOCKOUT_SECONDS = 120


def new_passcode():
    """A fresh passcode. Grouped 4-4 by the caller when displayed, never here —
    the stored value is what the user must type, without the separator."""
    return "".join(secrets.choice(ALPHABET) for _ in range(PASSCODE_LEN))


def normalise(code):
    """What the user typed -> what we compare.

    A passcode is read off a terminal and typed on a phone, so it arrives with
    the display grouping still in it, or lowercased by an autocorrecting
    keyboard, or wrapped in the whitespace a paste picked up. None of those are
    wrong answers and none should burn an attempt.
    """
    if not isinstance(code, str):
        return ""
    return "".join(ch for ch in code.upper() if ch in ALPHABET)


class Gate:
    """Holds the passcode, the live sessions, and the lockout counter.

    One instance per dashboard process. Not thread-safe by construction, but
    the HTTP server it serves is single-threaded (HTTPServer, not
    ThreadingHTTPServer), so every method here runs on the one request thread.
    If this server ever becomes threaded, this class needs a lock — that is
    the only reason it is stated.
    """

    def __init__(self, passcode=None, clock=time.monotonic):
        self.passcode = passcode or new_passcode()
        self._sessions = set()
        self._failures = 0
        self._locked_until = 0.0
        # Injectable so a test can prove the lockout expires without sleeping
        # through it.
        self._clock = clock

    # ── passcode ─────────────────────────────────────────────────────────
    def locked_out(self):
        return self._clock() < self._locked_until

    def lock_remaining(self):
        """Whole seconds left on the lockout — for the message, never a gate."""
        return max(0, int(self._locked_until - self._clock() + 0.999))

    def unlock(self, code):
        """Trade a correct passcode for a new session token.

        Returns the token, or None if the code was wrong or the gate is
        locked out. A correct code always mints a *new* token rather than
        reusing one, so unlocking a second device never hands it the first
        device's session.
        """
        if self.locked_out():
            return None
        if not secrets.compare_digest(normalise(code), self.passcode):
            self._failures += 1
            if self._failures >= MAX_ATTEMPTS:
                self._locked_until = self._clock() + LOCKOUT_SECONDS
                self._failures = 0
            return None
        # A success clears the counter: the legitimate user having mistyped it
        # twice before getting it right must not leave the gate primed to lock
        # on three more typos an hour later.
        self._failures = 0
        token = secrets.token_urlsafe(32)
        self._sessions.add(token)
        return token

    # ── sessions ─────────────────────────────────────────────────────────
    def valid(self, token):
        if not token:
            return False
        # compare_digest against every live token rather than a set lookup:
        # set membership on a str is not constant-time. The set is one or two
        # entries in practice, so the cost is nil.
        return any(secrets.compare_digest(token, s) for s in self._sessions)

    def revoke_all(self):
        """Drop every session. Not wired to a route — it exists so stopping
        and restarting is a complete revocation story, and so a future
        "sign out everywhere" has the primitive it needs."""
        self._sessions.clear()


def session_from_cookie(header):
    """Pull our session token out of a raw Cookie header, or None.

    Anything malformed is None rather than an exception: a browser extension
    or another service on the same host:port can set cookies we never wrote,
    and one unparseable value must not 500 the whole dashboard.
    """
    if not header:
        return None
    try:
        jar = SimpleCookie()
        jar.load(header)
    except Exception:
        return None
    morsel = jar.get(COOKIE_NAME)
    return morsel.value if morsel else None


def cookie_header(token):
    """The Set-Cookie value for a freshly minted session.

    No `Secure` flag, deliberately: this is plain HTTP on a home LAN, and
    marking the cookie Secure would stop the browser sending it at all. That
    is the honest trade of serving a dashboard over http:// — the passcode
    gate and the LAN boundary are the protection here, not transport
    encryption. `HttpOnly` still keeps it away from injected script, and
    `SameSite=Strict` keeps another site from riding the session.
    """
    return (f"{COOKIE_NAME}={token}; Path=/; HttpOnly; SameSite=Strict; "
            f"Max-Age=86400")


def grouped(passcode):
    """XXXX-XXXX, for printing only."""
    half = len(passcode) // 2
    return f"{passcode[:half]}-{passcode[half:]}"
