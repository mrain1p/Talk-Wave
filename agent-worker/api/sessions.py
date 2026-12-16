"""Signing in to the panel: a password in, a session out.

The panel used to keep the operator's password in the browser and send it with every
request. It sends a session instead (admin_auth.session_issue), and this is the one route
where the password itself still travels: once, at sign-in.
"""

from __future__ import annotations

from aiohttp import web

import admin_auth
from api import auth
from api.wire import _cors, json_body, refused


async def handle_session(request: web.Request) -> web.Response:
    """POST /auth/session {password} -> {token, expires}.

    The same gate, lockout and break-glass order as every other admin request
    (auth._check_admin_key): a wrong password here is a strike like any other."""
    body = await json_body(request)
    key = str(body.get("password") or "")
    if admin_auth.is_session(key) or not auth._auth_configured():
        return _cors(request, web.json_response(
            {"error": "a password is needed to sign in"}, status=400))
    if not auth._check_admin_key(request, key):
        return refused(request)
    token = admin_auth.session_issue(break_glass=auth.ADMIN_KEY,
                                     by_break_glass=auth._break_glass(key))
    return _cors(request, web.json_response(
        {"token": token, "expires": int(token.split(".")[2])}))
