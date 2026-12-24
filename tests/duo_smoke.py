"""Demo-mode smoke test for the Spark Duo portal: starts swapper/duo/app.py with DUO_DEMO=1 in a
temp config dir, then drives its HTTPS API end to end (no Docker, no ssh, no Sparks needed).

    python tests/duo_smoke.py
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def req(base: str, ctx, path: str, body=None, cookie: str | None = None):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(base + path, data=data, method="POST" if body is not None else "GET")
    r.add_header("X-Duo", "1")
    if body is not None:
        r.add_header("Content-Type", "application/json")
    if cookie:
        r.add_header("Cookie", cookie)
    try:
        with urllib.request.urlopen(r, context=ctx, timeout=15) as resp:
            raw = resp.read()
            ctype = resp.headers.get("Content-Type", "")
            return resp.status, (json.loads(raw) if "json" in ctype else raw), resp.headers.get("Set-Cookie")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}"), None


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="duo-smoke-"))
    port = free_port()
    env = {**os.environ, "DUO_DEMO": "1", "DUO_PORT": str(port), "DUO_BIND": "127.0.0.1",
           "DUO_CONF": str(tmp / "conf"), "DUO_STATE": str(tmp / "state")}
    proc = subprocess.Popen([sys.executable, str(ROOT / "swapper/duo/app.py")], env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    base = f"https://127.0.0.1:{port}"
    ctx = ssl._create_unverified_context()
    try:
        for _ in range(80):
            if proc.poll() is not None:
                print(proc.stdout.read())
                raise SystemExit(f"portal exited early ({proc.returncode})")
            try:
                code, d, _ = req(base, ctx, "/api/session")
                if code == 200:
                    break
            except (urllib.error.URLError, OSError):
                pass
            time.sleep(0.15)
        else:
            raise SystemExit("portal did not answer")

        assert d["setup_needed"] is True and d["demo"] is True, d

        code, d, ck = req(base, ctx, "/api/setup", {"username": "admin", "password": "demo-pass-123"})
        assert code == 200 and ck, (code, d)
        cookie = ck.split(";")[0]

        code, d, _ = req(base, ctx, "/api/session", cookie=cookie)
        assert code == 200 and d["user"] == "admin" and d["role"] == "admin", d

        code, d, _ = req(base, ctx, "/api/status", cookie=cookie)
        assert code == 200 and len(d["models"]) >= 8, d
        assert {"deepseek1214", "glm53", "glm53tf", "qwen38tf", "qwen38vllm", "dsv4flash", "dsv41exl3",
                "inkling", "mimo"} <= set(d["models"]), sorted(d["models"])
        assert d["nodes"]["head"]["ok"] and d["nodes"]["worker"]["ok"], d["nodes"]

        code, d, _ = req(base, ctx, "/api/connect", cookie=cookie)
        assert code == 200 and d["base_url"].endswith(":8888/v1"), d

        # an uninstalled card is refused cleanly, an installed one starts a job
        code, d, _ = req(base, ctx, "/api/swap", {"target": "qwen38tf"}, cookie=cookie)
        assert code == 400 and d.get("not_installed"), (code, d)
        code, d, _ = req(base, ctx, "/api/swap", {"target": "deepseek1214"}, cookie=cookie)
        assert code == 202 and d.get("job"), (code, d)
        time.sleep(0.5)

        # static assets
        for p in ("/", "/static/app.js", "/static/duo.css", "/static/app.css"):
            code, body, _ = req(base, ctx, p, cookie=cookie)
            assert code == 200 and body, (p, code)
        code, d, _ = req(base, ctx, "/api/logout", {}, cookie=cookie)
        assert code == 200

        print("duo smoke OK: setup, login, status, connect, swap job, static assets")
        return 0
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
