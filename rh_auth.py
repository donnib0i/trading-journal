"""Robinhood login that surfaces errors instead of swallowing them.

robin_stocks.robinhood.authentication.login() reports every failure as
KeyError: 'access_token' — it reaches an unguarded pickle.dump whenever the
token response contains neither 'verification_workflow' nor 'access_token',
which discards the actual message from Robinhood. That makes a wrong password,
a rate limit, and an unhandled challenge shape indistinguishable.

This module runs the same OAuth flow but raises RHLoginError carrying the HTTP
status and raw body, and reuses robin_stocks' device-approval handler so the
session it writes is byte-compatible with the rest of the library.
"""

import os
import pickle

import robin_stocks.robinhood.authentication as auth
from robin_stocks.robinhood.globals import SESSION
from robin_stocks.robinhood.helper import set_login_state, update_session
from robin_stocks.robinhood.urls import login_url

CLIENT_ID = "c82SH0WZOsabOXGP2sxqcj34FxkvfnWRZBKlBjFS"
TOKEN_DIR = os.path.join(os.path.expanduser("~"), ".tokens")


def pickle_suffix(profile=None) -> str:
    """
    robin_stocks builds its session path as robinhood{pickle_name}.pickle, so a
    profile becomes a suffix. Keeping the same convention means sessions written
    here stay readable by the library's own login().
    """
    if not profile:
        return ""
    slug = "".join(c if c.isalnum() else "-" for c in str(profile).lower())
    slug = "-".join(filter(None, slug.split("-")))
    return f"-{slug}" if slug else ""


def pickle_path(profile=None) -> str:
    """Session file for one Robinhood login. Distinct profiles never collide."""
    return os.path.join(TOKEN_DIR, f"robinhood{pickle_suffix(profile)}.pickle")


PICKLE_PATH = pickle_path()  # primary login, unchanged on disk


class RHLoginError(Exception):
    """Login failed, with the raw Robinhood response attached."""

    def __init__(self, message, status=None, body=None):
        super().__init__(message)
        self.status = status
        self.body = body


def _post_token(payload):
    res = SESSION.post(login_url(), data=payload, timeout=16)
    try:
        return res.status_code, res.json()
    except ValueError:
        raise RHLoginError(
            f"Robinhood returned non-JSON (HTTP {res.status_code})",
            status=res.status_code,
            body=res.text[:500],
        )


def _describe(status, data):
    detail = data.get("detail") or data.get("error_description") or data.get("error")
    if detail:
        return f"HTTP {status}: {detail}"
    return f"HTTP {status}: {data}"


def login(username, password, mfa_code=None, expires_in=86400, store_session=True,
          echo=print, profile=None):
    """Authenticate and persist a session. Raises RHLoginError on failure.

    Handles the device-approval (`verification_workflow`) and `mfa_required`
    responses, retrying the token request with the SAME device_token — reusing
    it is what makes the retry succeed after approval.
    """
    device_token = auth.generate_device_token()
    payload = {
        "client_id": CLIENT_ID,
        "expires_in": expires_in,
        "grant_type": "password",
        "password": password,
        "scope": "internal",
        "username": username,
        "device_token": device_token,
        "try_passkeys": False,
        "token_request_path": "/login",
        "create_read_only_secondary_token": True,
    }
    if mfa_code:
        payload["mfa_code"] = mfa_code

    status, data = _post_token(payload)

    if "verification_workflow" in data:
        echo("Device approval required — approve the prompt in your Robinhood app.")
        workflow_id = data["verification_workflow"]["id"]
        try:
            auth._validate_sherrif_id(device_token, workflow_id)
        except Exception as e:
            raise RHLoginError(f"Device approval did not complete: {e}")
        echo("Approved. Requesting token...")
        status, data = _post_token(payload)

    if data.get("mfa_required") and "access_token" not in data:
        if not mfa_code:
            raise RHLoginError(
                f"Account requires an MFA code ({data.get('mfa_type')}). "
                "Re-run and supply the code from your authenticator app.",
                status=status, body=data,
            )
        raise RHLoginError("MFA code rejected.", status=status, body=data)

    if "access_token" not in data:
        raise RHLoginError(_describe(status, data), status=status, body=data)

    token_type = data.get("token_type", "Bearer")
    update_session("Authorization", f"{token_type} {data['access_token']}")
    set_login_state(True)

    if store_session:
        target = pickle_path(profile)
        token_dir = os.path.dirname(target)
        os.makedirs(token_dir, mode=0o700, exist_ok=True)
        os.chmod(token_dir, 0o700)  # tighten if it predates this code
        session = {
            "token_type": token_type,
            "access_token": data["access_token"],
            "refresh_token": data.get("refresh_token"),
            "device_token": device_token,
        }
        # Serialize before opening, so a failure can't leave a truncated pickle
        # behind — that is what produced the 0-byte file robin_stocks then
        # reported as a confusing "issue loading pickle file".
        blob = pickle.dumps(session)
        # 0600 explicitly: this holds a live access + refresh token, and the
        # default umask would leave it world-readable.
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(blob)
        os.chmod(target, 0o600)  # O_CREAT mode is ignored if it existed

    return data
