#!/usr/bin/env python3
"""Spark Duo — the dual DGX Spark control panel (a fork of Spark Swapper).

HTTPS on :8998 with a self-signed certificate. Multi-user: the first visitor creates
the admin login (one time); admin can add/remove users and reset passwords. Anyone
signed in can see what the two-Spark pair is serving, swap it, stop it, install a
pair recipe from mia-ai.net's two-Spark list, and grab connection details.

Standard library only (stock Ubuntu python3).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import signal
import secrets
import ssl
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
WEB = ROOT / "web"
sys.path.insert(0, str(ROOT))
import pair as duo_engine  # noqa: E402
import duo_updater  # noqa: E402
from pair import DUO_CONF_DEFAULT, DUO_STATE_DEFAULT  # noqa: E402

STATIC_TYPES = {".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml",
                ".png": "image/png", ".ico": "image/x-icon", ".json": "application/json"}

CONF = Path(os.environ.get("DUO_CONF", DUO_CONF_DEFAULT))
STATE = Path(os.environ.get("DUO_STATE", "/var/lib/spark-duo"))
PORT = int(os.environ.get("DUO_PORT", "8998"))
BIND = os.environ.get("DUO_BIND", "0.0.0.0")
DEMO = os.environ.get("DUO_DEMO", "") == "1"
SESSION_DAYS = 30
VERSION = duo_engine.app_version()

CERT = CONF / "tls.crt"
KEY = CONF / "tls.key"
SECRET_FILE = CONF / "secret.key"
AUTH_FILE = CONF / "users.json"

_users: dict[str, dict] | None = None
_users_lock = threading.RLock()
_throttle_lock = threading.Lock()
_throttle: dict[str, tuple[int, float]] = {}
_setup_lock = threading.Lock()


# ─────────────────────────────── auth ─────────────────────────────────

def _secret() -> bytes:
    if not SECRET_FILE.exists():
        SECRET_FILE.write_bytes(secrets.token_bytes(32))
        SECRET_FILE.chmod(0o600)
    return SECRET_FILE.read_bytes()


def _hash(password: str, salt: bytes) -> str:
    try:
        return hashlib.scrypt(password.encode(), salt=salt, n=2 ** 15, r=8, p=1,
                              maxmem=64 * 1024 * 1024, dklen=32).hex()
    except (AttributeError, ValueError):
        return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 200_000, dklen=32).hex()


def _load_users() -> dict:
    global _users
    with _users_lock:
        if _users is not None:
            return _users
        try:
            _users = json.loads(AUTH_FILE.read_text())
        except (OSError, ValueError):
            _users = {}
        return _users


def _save_users():
    tmp = AUTH_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(_users))
    tmp.chmod(0o600)
    tmp.replace(AUTH_FILE)


def any_user() -> bool:
    return bool(_load_users())


def get_user(username: str) -> dict | None:
    return _load_users().get(username)


def add_user(username: str, password: str, role: str = "user"):
    salt = secrets.token_bytes(16)
    with _users_lock:
        _load_users()[username] = {"salt": salt.hex(), "hash": _hash(password, salt),
                                   "role": role, "created": time.time()}
        _save_users()


def remove_user(username: str):
    with _users_lock:
        _load_users().pop(username, None)
        _save_users()


def set_password(username: str, password: str):
    salt = secrets.token_bytes(16)
    with _users_lock:
        u = _load_users().get(username)
        if not u:
            return
        u["salt"] = salt.hex()
        u["hash"] = _hash(password, salt)
        u["epoch"] = u.get("epoch", 1) + 1
        _save_users()


def check_password(username: str, password: str) -> bool:
    u = _load_users().get(username)
    if not u:
        _hash(password, b"0" * 16)
        return False
    return hmac.compare_digest(_hash(password, bytes.fromhex(u["salt"])), u["hash"])


def note_login(username: str):
    with _users_lock:
        u = _load_users().get(username)
        if u:
            u["last_login"] = time.time()
            _save_users()


def list_users() -> list[dict]:
    out = [{"username": n, "role": u.get("role", "user"), "created": u.get("created", 0),
            "last_login": u.get("last_login")} for n, u in _load_users().items()]
    out.sort(key=lambda x: (x["role"] != "admin", x["username"]))
    return out


def make_session(username: str) -> str:
    u = _load_users().get(username) or {}
    exp = int(time.time()) + SESSION_DAYS * 86400
    payload = f"{username}|{u.get('role', 'user')}|{u.get('epoch', 1)}|{exp}"
    sig = hmac.new(_secret(), payload.encode(), hashlib.sha256).hexdigest()
    return base64.urlsafe_b64encode(f"{payload}|{sig}".encode()).decode()


def read_session(cookie: str | None) -> dict | None:
    if not cookie:
        return None
    try:
        raw = base64.urlsafe_b64decode(cookie.encode()).decode()
        username, role, epoch, exp, sig = raw.rsplit("|", 4)
    except (ValueError, UnicodeDecodeError):
        return None
    payload = f"{username}|{role}|{epoch}|{exp}"
    good = hmac.new(_secret(), payload.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, good):
        return None
    if int(exp) < time.time():
        return None
    u = get_user(username)
    if not u:
        return None
    if str(u.get("epoch", 1)) != epoch:
        return None
    return {"username": username, "role": u.get("role", "user")}


def throttle_wait(ip: str) -> int:
    with _throttle_lock:
        n, until = _throttle.get(ip, (0, 0))
        return max(0, int(until - time.time()))


def throttle_fail(ip: str):
    with _throttle_lock:
        n, _ = _throttle.get(ip, (0, 0))
        n += 1
        until = time.time() + min(3600, 30 * 2 ** (n - 5)) if n >= 5 else 0
        _throttle[ip] = (n, until)


def throttle_ok(ip: str):
    with _throttle_lock:
        _throttle.pop(ip, None)


# ─────────────────────────────── http ─────────────────────────────────

class Handler(BaseHTTPRequestHandler):
    server_version = f"SparkDuo/{VERSION}"
    timeout = 30
    sys_version = ""
    eng: duo_engine.PairEngine
    upd: duo_updater.DuoUpdater

    def log_message(self, fmt, *args):
        if not self.path.startswith("/api/status"):
            sys.stderr.write(f"{self.client_address[0]} {fmt % args}\n")

    def _headers(self, code: int, ctype: str, length: int, extra: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Strict-Transport-Security", "max-age=31536000")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
                         "script-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()

    def _json(self, code: int, obj, extra: dict | None = None):
        body = json.dumps(obj).encode()
        self._headers(code, "application/json", len(body), extra)
        self.wfile.write(body)

    def _cookie(self) -> str | None:
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == "duo_session":
                return v
        return None

    def _user(self) -> dict | None:
        s = read_session(self._cookie())
        return {**s, "via": "cookie"} if s else None

    def _length(self) -> int | None:
        raw = (self.headers.get("Content-Length") or "0").strip()
        return int(raw) if raw.isascii() and raw.isdigit() else None

    def _body(self, limit: int = 64 * 1024) -> dict:
        n = self._length()
        if n is None or n > limit:
            return {}
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return {}
        return body if isinstance(body, dict) else {}

    def _same_origin(self) -> bool:
        if self.headers.get("X-Duo") != "1":
            return False
        origin = self.headers.get("Origin")
        if origin and origin.split("://", 1)[-1] != (self.headers.get("Host") or ""):
            return False
        return True

    def _set_session(self, username: str) -> dict:
        tok = make_session(username)
        return {"Set-Cookie": f"duo_session={tok}; Path=/; HttpOnly; Secure; SameSite=Strict; "
                              f"Max-Age={SESSION_DAYS * 86400}"}

    def _logout_cookie(self) -> dict:
        return {"Set-Cookie": "duo_session=; Path=/; HttpOnly; Secure; SameSite=Strict; Max-Age=0"}

    def _job_dict(self, job) -> dict | None:
        if not job:
            return None
        d = job.to_dict()
        return d

    # ── routes ──
    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            return self._static("index.html")
        if path.startswith("/static/"):
            return self._static(path[len("/static/"):])
        if path == "/cert.crt":
            try:
                data = CERT.read_bytes()
            except OSError:
                return self._json(404, {"error": "No certificate yet."})
            self._headers(200, "application/x-pem-file", len(data),
                          {"Content-Disposition": 'attachment; filename="spark-duo.crt"'})
            self.wfile.write(data)
            return
        if path == "/api/session":
            u = self._user()
            return self._json(200, {
                "setup_needed": not any_user(),
                "user": u["username"] if u else None,
                "role": u["role"] if u else None,
                "version": VERSION, "released": duo_updater.release_date(VERSION), "demo": DEMO,
                "hostname": self.eng.head["host"] if not DEMO else "spark-demo",
            })
        user = self._user()
        if not user:
            return self._json(401, {"error": "Please sign in."})
        is_admin = user["role"] == "admin"
        if path == "/api/status":
            st = self.eng.status()
            return self._json(200, {
                **st,
                "job": self._job_dict(self.eng.job),
                "install_job": self._job_dict(self.eng.install_job)
                if self.eng.install_job and (self.eng.install_job.state == "running"
                                             or time.time() - (self.eng.install_job.finished or 0) < 900) else None,
            })
        if path == "/api/updates":
            if not is_admin:
                return self._json(403, {"error": "Admin only."})
            return self._json(200, self.upd.info())
        if path == "/api/hf/token":
            if not is_admin:
                return self._json(403, {"error": "Admin only."})
            tok, source = self.eng.hf_token_source()
            return self._json(200, {"set": bool(tok), "source": source})
        if path == "/api/activity":
            return self._json(200, {"lines": self.eng.activity_tail(200)})
        if path == "/api/connect":
            return self._json(200, self.eng.connect_info(self.headers.get("Host")))
        if path == "/api/connect/test":
            return self._json(200, self._test_api())
        if path == "/api/users":
            if not is_admin:
                return self._json(403, {"error": "Admin only."})
            return self._json(200, {"users": list_users()})
        if path == "/api/catalog":
            return self._json(200, {"models": [
                {"key": k, "title": m["title"], "tagline": m.get("tagline", ""), "engine": m.get("engine", ""),
                 "repo": m.get("repo"), "experimental": bool(m.get("experimental")),
                 "notes": m.get("notes") or [], "prepare_note": m.get("prepare_note"),
                 "context": m.get("context"), "vision": bool(m.get("vision")), "perf": m.get("perf")}
                for k, m in sorted(self.eng.models.items(), key=lambda kv: kv[1].get("order", 9))]})
        return self._json(404, {"error": "not found"})

    def _test_api(self) -> dict:
        served = self.eng.served()
        if not served:
            return {"ok": False, "error": f"Nothing answers on the model API (port {self.eng.api_port})."}
        return {"ok": True, "served": served.get("ids") or served.get("id")}

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        if not self._same_origin():
            return self._json(403, {"error": "Cross-site request refused."})
        ip = self.client_address[0]
        body = self._body()

        if path == "/api/setup":
            with _setup_lock:
                if any_user():
                    return self._json(409, {"error": "The admin login already exists."})
                u = str(body.get("username", "")).strip()
                p = str(body.get("password", ""))
                if not (1 <= len(u) <= 64) or any(c in u for c in "|\n\r"):
                    return self._json(400, {"error": "Choose a username (letters, numbers, up to 64 characters)."})
                if len(p) < 8:
                    return self._json(400, {"error": "Use a password of at least 8 characters."})
                add_user(u, p, role="admin")
            return self._json(200, {"ok": True, "user": u}, self._set_session(u))

        if path == "/api/login":
            wait = throttle_wait(ip)
            if wait:
                return self._json(429, {"error": f"Too many attempts. Try again in {wait}s."})
            u = str(body.get("username", "")).strip()
            p = str(body.get("password", ""))
            if u and check_password(u, p):
                throttle_ok(ip)
                note_login(u)
                return self._json(200, {"ok": True, "user": u, "role": (get_user(u) or {}).get("role", "user")},
                                  self._set_session(u))
            throttle_fail(ip)
            time.sleep(0.6)
            return self._json(401, {"error": "That username and password don't match."})

        if path == "/api/logout":
            return self._json(200, {"ok": True}, self._logout_cookie())

        user = self._user()
        if not user:
            return self._json(401, {"error": "Please sign in."})
        me, role = user["username"], user["role"]
        is_admin = role == "admin"

        if path == "/api/swap":
            target = str(body.get("target", ""))
            try:
                job = self.eng.begin_swap(target)
            except duo_engine.NotInstalled as e:
                return self._json(400, {"error": str(e), "not_installed": True})
            except ValueError:
                return self._json(400, {"error": "Unknown model."})
            except RuntimeError as e:
                return self._json(409, {"error": str(e)})
            return self._json(202, {"ok": True, "job": job.to_dict()})

        if path == "/api/swap/cancel":
            who = f"{me} on the page"
            try:
                job = self.eng.cancel_job(who)
            except ValueError as e:
                return self._json(409, {"error": str(e)})
            return self._json(202, {"ok": True, "job": job.to_dict()})

        if path == "/api/stop":
            try:
                title = self.eng.stop_serving()
            except ValueError as e:
                return self._json(409, {"error": str(e)})
            except RuntimeError as e:
                return self._json(409, {"error": str(e)})
            except duo_engine.SwapFailed as e:
                return self._json(500, {"error": str(e)})
            return self._json(200, {"ok": True, "stopped": title})

        if path == "/api/install":
            key = str(body.get("key", ""))
            switch = body.get("switch")
            if switch is not None and not (isinstance(switch, str) and 0 < len(switch) <= 64):
                return self._json(400, {"error": "switch names one of the card's settings."})
            if not is_admin:
                return self._json(403, {"error": "Admin only."})
            try:
                job = self.eng.begin_install(key, switch)
            except ValueError:
                return self._json(400, {"error": "Unknown model."})
            except RuntimeError as e:
                return self._json(409, {"error": str(e)})
            return self._json(202, {"ok": True, "job": job.to_dict()})

        if path == "/api/settings":
            # A card's context window and switches together: {key, context?: tokens, switches?: {name: bool}}.
            key = str(body.get("key", ""))
            context = body.get("context")
            if context is not None and (isinstance(context, bool) or not isinstance(context, int)):
                return self._json(400, {"error": "context is a number of tokens."})
            switches = body.get("switches")
            if switches is not None and not (isinstance(switches, dict) and len(switches) <= 16
                                             and all(isinstance(k, str) and isinstance(v, bool)
                                                     for k, v in switches.items())):
                return self._json(400, {"error": "switches maps each setting's name to true or false."})
            m = self.eng.models.get(key)
            guarded = [s.get("label", s["name"]) for s in (self.eng.switches_of(m) if m else [])
                       if s.get("admin_only") and (switches or {}).get(s["name"]) is True]
            if guarded and not is_admin:
                # e.g. the abliterated weights: a setting that changes what the model will answer, not how fast
                return self._json(403, {"error": f"Only an admin can turn on {', '.join(guarded)}."})
            try:
                job = self.eng.begin_settings(key, context=context, switches=switches)
            except ValueError as e:
                return self._json(400, {"error": str(e)})
            except RuntimeError as e:
                return self._json(409, {"error": str(e)})
            if job is None:
                eff = self.eng.effective_model(key)
                return self._json(200, {"ok": True, "restarting": False, "context": eff.get("context"),
                                        "switches": eff.get("switches_on") or {}})
            return self._json(202, {"ok": True, "restarting": True, "job": job.to_dict()})

        if path == "/api/updates/check":
            if not is_admin:
                return self._json(403, {"error": "Admin only."})
            return self._json(200, self.upd.check())

        if path == "/api/updates/install":
            if not is_admin:
                return self._json(403, {"error": "Admin only."})
            try:
                self.upd.install()
            except duo_updater.UpdateError as e:
                return self._json(409, {"error": str(e)})
            return self._json(202, {"ok": True})

        if path == "/api/updates/settings":
            if not is_admin:
                return self._json(403, {"error": "Admin only."})
            self.upd.set_settings(check=body.get("check"), auto_install=body.get("auto_install"))
            return self._json(200, self.upd.info())

        if path == "/api/hf/token":
            if not is_admin:
                return self._json(403, {"error": "Admin only."})
            token = body.get("token")
            if token is not None and not isinstance(token, str):
                return self._json(400, {"error": "token is a string."})
            self.eng.set_hf_token((token or "").strip() or None)
            tok, source = self.eng.hf_token_source()
            return self._json(200, {"ok": True, "set": bool(tok), "source": source})

        if path == "/api/password":
            cur = str(body.get("current", ""))
            new = str(body.get("new", ""))
            if not check_password(me, cur):
                return self._json(400, {"error": "Current password is wrong."})
            if len(new) < 8:
                return self._json(400, {"error": "Use a password of at least 8 characters."})
            set_password(me, new)
            return self._json(200, {"ok": True}, self._set_session(me))

        if path == "/api/users/add":
            if not is_admin:
                return self._json(403, {"error": "Admin only."})
            u = str(body.get("username", "")).strip()
            p = str(body.get("password", ""))
            r = str(body.get("role", "user"))
            if not (1 <= len(u) <= 64) or any(c in u for c in "|\n\r"):
                return self._json(400, {"error": "Choose a username (letters, numbers, up to 64 characters)."})
            if len(p) < 8:
                return self._json(400, {"error": "Use a password of at least 8 characters."})
            if r not in ("user", "admin"):
                return self._json(400, {"error": "Role must be user or admin."})
            if get_user(u):
                return self._json(409, {"error": "That username already exists."})
            add_user(u, p, role=r)
            return self._json(200, {"ok": True})

        if path == "/api/users/reset":
            if not is_admin:
                return self._json(403, {"error": "Admin only."})
            u = str(body.get("username", "")).strip()
            p = str(body.get("password", ""))
            if not get_user(u):
                return self._json(404, {"error": "No such user."})
            if len(p) < 8:
                return self._json(400, {"error": "Use a password of at least 8 characters."})
            set_password(u, p)
            return self._json(200, {"ok": True})

        if path == "/api/users/remove":
            if not is_admin:
                return self._json(403, {"error": "Admin only."})
            u = str(body.get("username", "")).strip()
            if u == me:
                return self._json(400, {"error": "You can't remove your own account."})
            if not get_user(u):
                return self._json(404, {"error": "No such user."})
            remove_user(u)
            return self._json(200, {"ok": True})

        return self._json(404, {"error": "not found"})

    def _static(self, name: str):
        f = (WEB / name).resolve()
        if WEB.resolve() not in f.parents or not f.is_file():
            return self._json(404, {"error": "not found"})
        data = f.read_bytes()
        ctype = STATIC_TYPES.get(f.suffix.lower(), "application/octet-stream")
        if ctype.startswith("text/") or ctype.endswith("javascript"):
            ctype += "; charset=utf-8"
        self._headers(200, ctype, len(data))
        self.wfile.write(data)


class TLSServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, (ssl.SSLError, ConnectionError, TimeoutError)):
            return
        super().handle_error(request, client_address)


def _gen_cert():
    import socket
    host = os.uname().nodename if hasattr(os, "uname") else socket.gethostname()
    san = ["DNS:localhost", f"DNS:{host}", "IP:127.0.0.1"]
    try:
        out = subprocess.run(["hostname", "-I"], capture_output=True, text=True, timeout=5)
        for ip in out.stdout.split():
            if ":" not in ip:
                san.append(f"IP:{ip}")
    except (OSError, subprocess.SubprocessError):
        pass
    cmd = ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "3650",
           "-keyout", str(KEY), "-out", str(CERT),
           "-subj", f"/CN=Spark Duo ({host})", "-addext", f"subjectAltName={','.join(san)}"]
    subprocess.run(cmd, check=False, capture_output=True)
    try:
        KEY.chmod(0o600)
    except OSError:
        pass


DEMO_SITE = {"user": "demo", "home": "/home/demo", "public_host": "127.0.0.1",
             "pair": {"head_host": "spark-head", "worker_host": "spark-worker",
                      "head_link_ip": "10.0.0.1", "worker_link_ip": "10.0.0.2",
                      "worker_user": "demo"}}


def _load_site() -> dict:
    try:
        return json.loads((CONF / "duo.json").read_text())
    except OSError as e:
        raise SystemExit(f"Can't read {CONF / 'duo.json'}: {e}")


def _reconcile(eng: duo_engine.PairEngine):
    """Start the last chosen model after a reboot if nothing is serving, and note which one serves."""
    time.sleep(20)
    try:
        st = eng.status(fresh=True)
        saved = eng.load_state()
        if "desired" not in saved and st.get("active"):
            eng.save_state(desired=st["active"])
        desired = eng.load_state().get("desired")
        if not desired or desired not in eng.models:
            return
        if st.get("active") or st.get("loading") or (st.get("api") or {}).get("up"):
            return
        if not eng.install_state(desired).get("installed"):
            return
        eng.activity(f"Nothing was serving at boot; bringing back {eng.models[desired]['title']}.")
        eng.begin_swap(desired)
    except Exception as e:  # noqa: BLE001
        eng.activity(f"Boot reconcile: {e}")


def main():
    CONF.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(CONF, 0o700)
    except OSError:
        pass
    if not (CERT.exists() and KEY.exists()):
        _gen_cert()
    if not DEMO or (CONF / "duo.json").exists():
        site = _load_site()
    else:
        site = DEMO_SITE
    eng = duo_engine.PairEngine(site, state_dir=str(STATE))
    Handler.eng = eng
    updater = duo_updater.DuoUpdater(eng, state_dir=STATE, port=PORT, app_dir=ROOT, demo=DEMO)
    Handler.upd = updater
    if not DEMO:
        threading.Thread(target=_reconcile, args=(eng,), daemon=True).start()
        threading.Thread(target=updater.loop, daemon=True).start()
    eng.status()

    httpd = TLSServer((BIND, PORT), Handler)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(CERT, KEY)
    httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True, do_handshake_on_connect=False)
    print(f"Spark Duo {VERSION} listening on https://{BIND}:{PORT} "
          f"(head {eng.head['host']} + worker {eng.worker['host']}, demo={DEMO})", flush=True)

    def on_sigterm(_signum, _frame):
        raise SystemExit(0)

    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, on_sigterm)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
