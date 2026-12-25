"""Keeping Spark Duo current.

Once a week — on Sunday, at a minute picked once per box after 03:00 local time — Spark Duo asks
GitHub for its latest release. When there's a newer one it installs it, unless an admin turned that
off on the Settings tab; then it only says an update is available. "Check now" and "Update now" do
the same on demand.

How an update runs:
  1. Download the release's spark-duo-<version>.tar.gz and its SHA256SUMS, check the checksum, and
     unpack it under /var/lib/spark-duo/updates/. The package must be the full source release
     (swapper/duo/app.py, deploy/duo/install.sh, and swapper/VERSION equal to the release's version).
  2. Compile-check the new Python files before anything is replaced.
  3. Hand over to deploy/duo/update.sh *from the new release*, started with systemd-run so it lives
     outside this service (installing restarts it). It copies /opt/spark-duo aside, runs the new
     deploy/duo/install.sh, waits for the page to answer with the new version, and puts the old copy
     back if it doesn't.
  4. The restarted service reads update-result.json and shows how it went.

Models keep serving throughout: only the portal service restarts.
"""
from __future__ import annotations

import hashlib
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from datetime import date, datetime, timedelta
from pathlib import Path

DEFAULT_REPO = "phastings503cm/spark-duo"
SETTINGS = {"check": True, "auto_install": True, "hour": 3}
STALE_AFTER = 1800      # a "running" update that hasn't reported back after 30 min failed
APP_DIR = Path("/opt/spark-duo")
API = "https://api.github.com"
UA = "Spark-Duo-Updater"


class UpdateError(RuntimeError):
    pass


# ── versions ─────────────────────────────────────────────────────────────
def parse_version(v: str | None) -> tuple[int, ...]:
    """The numbers versions are compared by. A release is named by the day it came out, 2026.12.25 -> (2026,
    12, 25), and another release that day adds a fourth number, 2026.12.25.1 -> (2026, 12, 25, 1)."""
    nums = [int(n) for n in re.findall(r"\d+", (v or "").lstrip("vV").split("-")[0].split("+")[0])[:4]]
    nums += [0] * (3 - len(nums))
    if len(nums) == 4 and not nums[3]:
        del nums[3]
    return tuple(nums)


def newer(candidate: str | None, current: str | None) -> bool:
    return bool(candidate) and parse_version(candidate) > parse_version(current)


def release_date(version: str | None) -> str | None:
    """The day a release came out, read from its version: "2026-12-25" for 2026.12.25 and 2026.12.25.1."""
    m = re.fullmatch(r"(\d{4})\.(\d{1,2})\.(\d{1,2})(?:\.\d+)?", (version or "").strip().lstrip("vV"))
    if not m or int(m[1]) < 2000:
        return None
    try:
        return date(int(m[1]), int(m[2]), int(m[3])).isoformat()
    except ValueError:
        return None


def demo_release(current: str | None) -> str:
    """The newer release DEMO mode makes up: the same day's next release for a dated version."""
    nums = parse_version(current) + (0,)
    if release_date(current):
        return f"{nums[0]}.{nums[1]}.{nums[2]}.{nums[3] + 1}"
    return f"{nums[0]}.{nums[1] + 1}.0"


def next_slot(now: datetime, hour: int, minute: int) -> datetime:
    """The next Sunday hour:minute at or after `now`."""
    days = (6 - now.weekday()) % 7
    slot = (now + timedelta(days=days)).replace(hour=hour, minute=minute, second=0, microsecond=0)
    if slot < now:
        slot += timedelta(days=7)
    return slot


def due(now: datetime, hour: int, minute: int, last_auto_check: float | None) -> bool:
    """Sunday, past the box's slot, and not yet checked since that slot."""
    if now.weekday() != 6:
        return False
    slot = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if now < slot:
        return False
    return not last_auto_check or datetime.fromtimestamp(last_auto_check) < slot


# ── HTTP, archives ───────────────────────────────────────────────────────
def _get_json(url: str, timeout: float = 20) -> dict:
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                               "User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise UpdateError("No releases are published yet.") from e
        if e.code in (403, 429):
            raise UpdateError("GitHub refused the request (rate limit or private repository).") from e
        raise UpdateError(f"GitHub answered HTTP {e.code}.") from e
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise UpdateError(f"Couldn't reach GitHub: {e}") from e


def _download(url: str, dest: Path, *, size: int | None = None, sha256: str | None = None,
              say=None, label: str = "") -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    h = hashlib.sha256()
    got = 0
    last = 0.0
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=60) as r, open(part, "wb") as fh:
            total = size or int(r.headers.get("Content-Length") or 0) or None
            while True:
                chunk = r.read(1 << 20)
                if not chunk:
                    break
                fh.write(chunk)
                h.update(chunk)
                got += len(chunk)
                now = time.time()
                if say and now - last >= 5:
                    last = now
                    pct = f" ({got * 100 // total}%)" if total else ""
                    say(f"Downloading {label}: {got / 1048576:.0f} MiB{pct}")
    except (urllib.error.URLError, OSError) as e:
        part.unlink(missing_ok=True)
        raise UpdateError(f"Download failed: {e}") from e
    if size and got != size:
        part.unlink(missing_ok=True)
        raise UpdateError(f"The download is {got} bytes, not the {size} the release lists.")
    if sha256 and h.hexdigest().lower() != sha256.lower():
        part.unlink(missing_ok=True)
        raise UpdateError("The download's SHA-256 doesn't match the release's SHA256SUMS.")
    if say:
        say(f"{label}: {got / 1048576:.0f} MiB, checksum OK." if sha256 else f"{label}: {got / 1048576:.0f} MiB.")
    os.replace(part, dest)
    return dest


def safe_extract(archive: Path, dest: Path):
    """Unpack a .tar.gz, refusing absolute paths, '..' and links that leave `dest`."""
    dest.mkdir(parents=True, exist_ok=True)
    root = dest.resolve()
    with tarfile.open(archive, "r:gz") as tf:
        for m in tf.getmembers():
            name = m.name
            target = (dest / name).resolve()
            if target != root and root not in target.parents:
                raise UpdateError(f"The archive has an entry outside the package: {name!r}")
            if m.issym() or m.islnk() or m.ischr() or m.isblk() or m.isfifo():
                continue
            if m.isdir():
                target.mkdir(parents=True, exist_ok=True)
            elif m.isfile():
                target.parent.mkdir(parents=True, exist_ok=True)
                src = tf.extractfile(m)
                if src is None:
                    continue
                with open(target, "wb") as out:
                    shutil.copyfileobj(src, out)
                try:
                    os.chmod(target, m.mode & 0o777)
                except OSError:
                    pass


class DuoUpdater:
    def __init__(self, engine, state_dir: str | Path = "/var/lib/spark-duo", port: int = 8998,
                 app_dir: str | Path = APP_DIR, repo: str | None = None, demo: bool = False):
        self.engine = engine
        self.state_dir = Path(state_dir)
        self.port = int(port)
        self.app_dir = Path(app_dir)
        self.repo = repo or os.environ.get("DUO_UPDATE_REPO") or (engine.site or {}).get("update_repo") \
            or DEFAULT_REPO
        self.demo = demo
        self.busy = False
        self._lock = threading.Lock()
        self.log: deque[tuple[float, str]] = deque(maxlen=400)

    @property
    def result_file(self) -> Path:
        return self.state_dir / "update-result.json"

    @property
    def log_file(self) -> Path:
        return self.state_dir / "update.log"

    def say(self, msg: str):
        for line in (msg or "").rstrip().splitlines():
            self.log.append((time.time(), line))
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            with open(self.log_file, "a", encoding="utf-8") as fh:
                for line in (msg or "").rstrip().splitlines():
                    fh.write(f"{datetime.now().isoformat(timespec='seconds')} {line}\n")
        except OSError:
            pass

    @property
    def current(self) -> str:
        return str(getattr(self.engine, "version", "0.0.0"))

    # ── settings ──
    def _state(self) -> dict:
        d = self.engine.load_state().get("updates")
        return d if isinstance(d, dict) else {}

    def settings(self) -> dict:
        st = self._state()
        out = {k: st.get(k, v) for k, v in SETTINGS.items()}
        if "minute" not in st:
            minute = random.randrange(60)
            self.engine.update_state("updates", lambda cur: {**(cur or {}), "minute": minute})
            st["minute"] = minute
        out["minute"] = st["minute"]
        return out

    def set_settings(self, check: bool | None = None, auto_install: bool | None = None):
        def put(cur):
            cur = dict(cur or {})
            if check is not None:
                cur["check"] = bool(check)
            if auto_install is not None:
                cur["auto_install"] = bool(auto_install)
            return cur
        self.engine.update_state("updates", put)

    @property
    def released(self) -> str | None:
        return release_date(self.current)

    def package_name(self, ver: str) -> str:
        return f"spark-duo-{ver}.tar.gz"

    def can_install(self) -> tuple[bool, str]:
        if self.demo:
            return True, ""
        root = Path(__file__).resolve().parent
        # in the installed app the module sits in /opt/spark-duo; in a source checkout it sits under swapper/duo
        app_root = root if (root / "app.py").is_file() else root.parent
        try:
            if Path(self.app_dir).resolve() != app_root.resolve():
                return False, f"This copy runs from {app_root}, not the installed service in {self.app_dir}."
        except OSError:
            pass
        if not hasattr(os, "geteuid") or os.geteuid() != 0:
            return False, "Updating needs the service to run as root."
        if not shutil.which("systemd-run"):
            return False, "systemd-run isn't available."
        return True, ""

    def read_result(self) -> dict | None:
        try:
            r = json.loads(self.result_file.read_text())
        except (OSError, ValueError):
            return None
        if r.get("state") == "running" and time.time() - (r.get("started") or 0) > STALE_AFTER:
            r = {**r, "state": "failed", "message": f"The installer didn't report back. See {self.log_file}."}
        return r

    def info(self) -> dict:
        st = self._state()
        s = self.settings()
        ok, why = self.can_install()
        nxt = next_slot(datetime.now(), s["hour"], s["minute"])
        try:
            log_tail = self.log_file.read_text(errors="replace").splitlines()[-120:]
        except OSError:
            log_tail = []
        return {
            "current": self.current,
            "released": self.released,
            "repo": self.repo,
            "latest": st.get("latest"),
            "latest_url": st.get("latest_url"),
            "notes": st.get("notes"),
            "published": st.get("published"),
            "available": newer(st.get("latest"), self.current),
            "last_check": st.get("last_check"),
            "last_error": st.get("last_error"),
            "check": s["check"],
            "auto_install": s["auto_install"],
            "next_check": nxt.timestamp() if s["check"] else None,
            "can_install": ok,
            "why_not": why,
            "busy": self.busy,
            "log": [{"t": t, "m": m} for t, m in list(self.log)[-200:]],
            "last_result": self.read_result(),
            "last_log": log_tail,
        }

    # ── the weekly schedule ──
    def loop(self):
        time.sleep(90)
        while True:
            try:
                self.tick(datetime.now())
            except Exception as e:  # noqa: BLE001 — the loop must survive anything
                self.say(f"Update check failed: {e}")
            time.sleep(300)

    def tick(self, now: datetime):
        s = self.settings()
        st = self._state()
        if not s["check"] or time.time() < (st.get("retry_after") or 0):
            return
        if not due(now, s["hour"], s["minute"], st.get("last_auto_check")):
            return
        info = self.check(auto=True)
        if info.get("available") and s["auto_install"]:
            ok, why = self.can_install()
            if not ok:
                self.say(f"Version {info['latest']} is out, but it can't be installed automatically: {why}")
                return
            if self._busy_elsewhere():
                self.say("An update is waiting for the current swap or install to finish.")
                self.engine.update_state("updates", lambda cur: {**(cur or {}), "last_auto_check": None})
                return
            try:
                self.install()
            except UpdateError as e:
                self.say(f"Automatic update didn't start: {e}")

    def _busy_elsewhere(self) -> bool:
        jobs = [getattr(self.engine, "job", None), getattr(self.engine, "install_job", None)]
        return any(j is not None and getattr(j, "state", None) == "running" for j in jobs)

    # ── checking ──
    def check(self, auto: bool = False) -> dict:
        now = time.time()
        if self.demo:
            latest = demo_release(self.current)
            self.engine.update_state("updates", lambda c: {**(c or {}), "latest": latest,
                                                           "latest_url": f"https://github.com/{self.repo}/releases",
                                                           "notes": "Demo: no real release was fetched.",
                                                           "published": datetime.now().isoformat(),
                                                           "last_check": now, "last_error": None,
                                                           **({"last_auto_check": now} if auto else {})})
            return self.info()
        self.say(f"Asking GitHub for the latest release of {self.repo}…")
        try:
            rel = _get_json(f"{API}/repos/{self.repo}/releases/latest")
        except UpdateError as e:
            msg = str(e)
            self.engine.update_state("updates", lambda c: {**(c or {}), "last_check": now, "last_error": msg,
                                                           "retry_after": now + 3600})
            self.say(msg)
            return self.info()
        tag = rel.get("tag_name") or ""
        ver = tag.lstrip("vV")
        assets = {a.get("name"): a for a in rel.get("assets") or [] if isinstance(a, dict)}
        tarball = assets.get(self.package_name(ver))
        sums = assets.get("SHA256SUMS")

        def put(c):
            c = dict(c or {})
            c.update({"latest": ver, "latest_tag": tag, "latest_url": rel.get("html_url"),
                      "notes": (rel.get("body") or "")[:6000], "published": rel.get("published_at"),
                      "last_check": now, "last_error": None, "retry_after": None,
                      "asset": {"url": tarball["browser_download_url"], "size": tarball.get("size"),
                                "sums": sums["browser_download_url"] if sums else None} if tarball else None})
            if auto:
                c["last_auto_check"] = now
            return c
        self.engine.update_state("updates", put)
        if newer(ver, self.current):
            self.say(f"Version {ver} is available (this is {self.current}).")
        else:
            self.say(f"Up to date ({self.current}; the latest release is {ver or 'unknown'}).")
        return self.info()

    # ── installing ──
    def install(self):
        with self._lock:
            if self.busy:
                raise UpdateError("An update is already running.")
            ok, why = self.can_install()
            if not ok:
                raise UpdateError(why)
            if self._busy_elsewhere():
                raise UpdateError("Wait for the current swap or install to finish, then try again.")
            st = self._state()
            if not newer(st.get("latest"), self.current):
                raise UpdateError("Spark Duo is already up to date.")
            if not self.demo and not st.get("asset"):
                raise UpdateError(f"Release {st.get('latest')} has no installable package "
                                  f"({self.package_name(st.get('latest') or '?')}).")
            self.busy = True
        threading.Thread(target=self._install, args=(st,), daemon=True).start()

    def _install(self, st: dict):
        ver = st["latest"]
        try:
            if self.demo:
                for line in (f"Downloading {self.package_name(ver)}…", "Checksum OK.",
                             "Demo mode: nothing is installed."):
                    self.say(line)
                    time.sleep(1)
                return
            asset = st["asset"]
            name = self.package_name(ver)
            sha = None
            if asset.get("sums"):
                req = urllib.request.Request(asset["sums"], headers={"User-Agent": UA})
                with urllib.request.urlopen(req, timeout=30) as r:
                    for line in r.read().decode(errors="replace").splitlines():
                        parts = line.split()
                        if len(parts) == 2 and parts[1].lstrip("*") == name:
                            sha = parts[0]
            if not sha:
                raise UpdateError("The release publishes no checksum for its package, so it won't be installed.")
            downloads = self.state_dir / "downloads"
            archive = _download(asset["url"], downloads / name, size=asset.get("size"), sha256=sha,
                                say=self.say, label=name)
            updates = self.state_dir / "updates"
            staging = updates / f"{ver}-{int(time.time())}"
            if updates.exists():
                for old in sorted(updates.glob("*"), key=lambda q: q.stat().st_mtime)[:-2]:
                    shutil.rmtree(old, ignore_errors=True)
            safe_extract(archive, staging)
            roots = [p for p in staging.iterdir() if p.is_dir()]
            new_root = roots[0] if len(roots) == 1 else staging
            if not (new_root / "swapper" / "duo" / "app.py").is_file() \
                    or not (new_root / "deploy" / "duo" / "install.sh").is_file() \
                    or not (new_root / "deploy" / "duo" / "update.sh").is_file():
                raise UpdateError("The package doesn't look like a Spark Duo release.")
            shipped = (new_root / "swapper" / "VERSION").read_text().strip() \
                if (new_root / "swapper" / "VERSION").exists() else ""
            if shipped != ver:
                raise UpdateError(f"The package says it is version {shipped or '?'}, not {ver}.")
            py = sorted(str(p) for p in (new_root / "swapper").glob("*.py")) \
                + sorted(str(p) for p in (new_root / "swapper" / "duo").glob("*.py"))
            rc = subprocess.run([sys.executable, "-m", "py_compile", *py], capture_output=True, text=True)
            if rc.returncode != 0:
                raise UpdateError(f"The new version doesn't compile: {rc.stderr[-300:]}")
            self.state_dir.mkdir(parents=True, exist_ok=True)
            self.result_file.write_text(json.dumps({"state": "running", "from": self.current, "to": ver,
                                                    "started": time.time()}))
            self.say("Handing over to the installer. The page restarts in a moment; models keep serving.")
            unit = f"spark-duo-update-{int(time.time())}"
            env_args = [f"--setenv=DUO_STATE={self.state_dir}", f"--setenv=DUO_PORT={self.port}"]
            argv = ["systemd-run", f"--unit={unit}", "--collect", "--quiet",
                    "--description", f"Spark Duo update to {ver}", *env_args,
                    "/bin/bash", str(new_root / "deploy" / "duo" / "update.sh"), str(new_root)]
            try:
                p = subprocess.run(argv, capture_output=True, text=True, timeout=30)
                rc2, out = p.returncode, (p.stdout + p.stderr).strip()
            except (OSError, subprocess.SubprocessError) as e:
                rc2, out = 1, str(e)
            if rc2 != 0:
                raise UpdateError(f"Couldn't start the installer: {out[-300:]}")
            archive.unlink(missing_ok=True)
        except Exception as e:  # noqa: BLE001
            self.say(f"✗ Update failed: {e}")
            try:
                self.result_file.write_text(json.dumps({"state": "failed", "from": self.current, "to": ver,
                                                        "finished": time.time(), "message": str(e)}))
            except OSError:
                pass
        finally:
            self.busy = False
