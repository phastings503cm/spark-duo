"""Duo Spark engine: one-click swaps of 2-Spark model recipes (mia-ai.net/models?for=spark:2).

A pair model is a Mia's AI Lab recipe that runs one rank on the head Spark (this box)
and one on the worker Spark, joined over the ConnectX-7 link. The head drives both:
its recipe's ./start.sh starts rank 1 on the worker over ssh and rank 0 here; its
./stop.sh stops both. This module learns to stop, start and verify each such recipe,
keeps the pair's memory headroom in view on both Sparks, and repoints OpenClaw on
both gifts when the active model changes.

Standard library only. Everything runs as root (the web service), the recipes run
as the box's user through setpriv.
"""
from __future__ import annotations

import copy
import json
import os
import re
import shlex
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

_SWAPPER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SWAPPER_DIR not in sys.path:
    sys.path.insert(0, _SWAPPER_DIR)
import config as config_mod  # noqa: E402
from engine import DEMO as _SWAPPER_DEMO, Job, SwapFailed, app_version, http_json, is_root, sh  # noqa: E402

DEMO = os.environ.get("DUO_DEMO", "") == "1" or _SWAPPER_DEMO

ROOT = os.path.dirname(os.path.abspath(__file__))
CATALOG_PATH = os.path.join(ROOT, "catalog.json")
DUO_STATE_DEFAULT = "/var/lib/spark-duo"
DUO_CONF_DEFAULT = "/etc/spark-duo"
PRIVACY_ENV = {"TENSORFOLD_NO_UPDATE_CHECK": "1", "DO_NOT_TRACK": "1", "HF_HUB_DISABLE_TELEMETRY": "1",
               "VLLM_NO_USAGE_STATS": "1", "HF_HUB_DISABLE_XET": "1"}
LIVE_RE = re.compile(r"(is now LIVE|is UP|is ready and serving|is running:)")
SECRETISH = re.compile(r"(?i)\b((?:[a-z0-9_]*api[_-]?key|hf[_-]?token|auth[_-]?token|access[_-]?token|token|password|secret)"
                       r")(\s*(?:[=:]\s*|\s+))([^\s'\"]+)")


class NotInstalled(ValueError):
    pass


def _placeholders(site: dict) -> dict:
    pair = site.get("pair") or {}
    head_link = str(pair.get("head_link_ip") or "10.0.0.1")
    worker_link = str(pair.get("worker_link_ip") or "10.0.0.2")
    worker_user = str(pair.get("worker_user") or site.get("user") or "user")
    vals = {
        "HOME": str(site.get("home") or "/home/user"),
        "WORKER": f"{worker_user}@{worker_link}",
        "WORKER_USER": worker_user,
        "WORKER_LINK_IP": worker_link,
        "HEAD_LINK_IP": head_link,
        "LINK_IFACE": str(pair.get("link_iface") or "enp1s0f0np0"),
        "IB_HCA": str(pair.get("ib_hca") or "rocep1s0f0"),
        "GID_INDEX": str(pair.get("gid_index") or 5),
        "API_PORT": str(pair.get("api_port") or site.get("api_port") or 8888),
        "PUBLIC_HOST": str(site.get("public_host") or "127.0.0.1"),
    }
    return vals


def _deep_merge(base: dict, patch: dict) -> dict:
    """A copy of `base` with `patch` merged into it, recursing into nested dicts."""
    out = copy.deepcopy(base)
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def context_label(tokens) -> str:
    """A context window's short name: 1048576 -> 1M, 524288 -> 512K, 600000 -> 600K."""
    n = int(tokens or 0)
    if n >= 1048576 and n % 1048576 == 0:
        return f"{n // 1048576}M"
    if n >= 1000:
        return f"{round(n / 1000)}K"
    return str(n)


def render_catalog(site: dict, catalog: dict | None = None) -> dict:
    """The pair catalog with {{PLACEHOLDER}} values filled from the site config."""
    if catalog is None:
        with open(CATALOG_PATH, encoding="utf-8") as fh:
            catalog = json.load(fh)
    out = config_mod.render(catalog, _placeholders(site))
    out.pop("_comment", None)
    return out


def openclaw_patch(cfg: dict, m: dict, base_url: str) -> dict:
    """Return a copy of an OpenClaw config (openclaw.json) repointed at pair model `m`.

    Sets the model provider entry (base URL, served id, name, window), the default
    model's primary, compaction / memory-flush models, and adds the reference to
    the model allow-list when one is configured. Everything else (fallbacks, other
    providers, aliases) is kept.
    """
    out = copy.deepcopy(cfg) if isinstance(cfg, dict) else {}
    oc = m.get("openclaw") or {}
    provider = str(oc.get("provider") or "pair")
    sid = str(m["served_id"])
    ref = f"{provider}/{sid}"
    ctx = int(oc.get("context") or m.get("context") or 131072)
    max_tokens = int(oc.get("max_tokens") or 32768)
    vision = bool(m.get("vision"))

    models = out.setdefault("models", {})
    if not isinstance(models, dict):
        models = out["models"] = {}
    provs = models.setdefault("providers", {})
    if not isinstance(provs, dict):
        provs = models["providers"] = {}
    api_key = None
    own = provs.get(provider)
    if isinstance(own, dict) and own.get("apiKey"):
        api_key = own.get("apiKey")
    if not api_key:
        # keep whatever key the pair already uses (a pair provider with a key), else any provider's
        for name, p in provs.items():
            if name in PAIR_PROVIDERS and isinstance(p, dict) and p.get("apiKey"):
                api_key = p.get("apiKey")
                break
    if not api_key:
        for p in provs.values():
            if isinstance(p, dict) and p.get("apiKey"):
                api_key = p.get("apiKey")
                break
    entry = {
        "baseUrl": base_url,
        "apiKey": api_key or "none",
        "api": "openai-completions",
        "models": [{
            "id": sid,
            "name": str(oc.get("name") or m.get("title") or sid),
            "api": "openai-completions",
            "reasoning": True,
            "input": ["text", "image"] if vision else ["text"],
            "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0},
            "contextWindow": ctx,
            "maxTokens": max_tokens,
            "compat": {"supportsUsageInStreaming": True, "supportsTools": True},
        }],
    }
    provs[provider] = entry

    agents = out.setdefault("agents", {})
    if not isinstance(agents, dict):
        agents = out["agents"] = {}
    defaults = agents.setdefault("defaults", {})
    if not isinstance(defaults, dict):
        defaults = agents["defaults"] = {}
    model = defaults.setdefault("model", {})
    if not isinstance(model, dict):
        model = defaults["model"] = {}
    old_ref = str(model.get("primary") or "")
    model["primary"] = ref
    if isinstance(model.get("fallbacks"), list):
        # keep the fallbacks; never let a stale pair ref remain in them
        model["fallbacks"] = [f for f in model["fallbacks"] if not _looks_like_pair_ref(f) or f == ref]
    comp = defaults.setdefault("compaction", {})
    if isinstance(comp, dict):
        if "model" in comp:
            comp["model"] = ref
        mf = comp.get("memoryFlush")
        if isinstance(mf, dict) and "model" in mf:
            mf["model"] = ref
    pol = defaults.get("modelPolicy")
    if isinstance(pol, dict) and isinstance(pol.get("allow"), list):
        allow = [a for a in pol["allow"] if a == ref or not _looks_like_pair_ref(a)]
        if ref not in allow:
            allow.append(ref)
        pol["allow"] = allow
    mm = defaults.get("models")
    if isinstance(mm, dict):
        if old_ref and old_ref != ref and old_ref in mm and old_ref.startswith(provider + "/"):
            mm.pop(old_ref, None)
        mm.setdefault(ref, {"alias": provider})
        # stale pair-model aliases go (aliases of other, non-pair providers stay)
        for k in list(mm):
            if k != ref and _looks_like_pair_ref(k):
                mm.pop(k, None)
    return out


PAIR_PROVIDERS = {"dsv41", "dsv41exl3", "glm53", "glm53tf", "qwen38tf", "qwen38", "dsv4flash", "inkling", "mimo"}


def _looks_like_pair_ref(ref: str) -> bool:
    return isinstance(ref, str) and "/" in ref and ref.split("/", 1)[0] in PAIR_PROVIDERS


class PairEngine:
    def __init__(self, site: dict, state_dir: str = DUO_STATE_DEFAULT, catalog_path: str = CATALOG_PATH):
        self.site = site
        self.state_dir = state_dir
        os.makedirs(state_dir, exist_ok=True)
        self.version = app_version()
        with open(catalog_path, encoding="utf-8") as fh:
            self._raw_catalog = json.load(fh)
        rendered = config_mod.render(self._raw_catalog, _placeholders(site))
        over = site.get("models") or {}
        models = {}
        for key, m in rendered.get("models", {}).items():
            merged = {**m, **(over.get(key) or {})}
            merged["key"] = key
            models[key] = merged
        self.models = models
        pair = site.get("pair") or {}
        self.head = {
            "host": str(pair.get("head_host") or "spark-head"),
            "addr": str(site.get("public_host") or "127.0.0.1"),
            "link_ip": str(pair.get("head_link_ip") or "10.0.0.1"),
            "iface": str(pair.get("link_iface") or "enp1s0f0np0"),
            "hca": str(pair.get("ib_hca") or "rocep1s0f0"),
        }
        self.worker = {
            "host": str(pair.get("worker_host") or "spark-worker"),
            "addr": str(pair.get("worker_addr") or ""),
            "link_ip": str(pair.get("worker_link_ip") or "10.0.0.2"),
            "user": str(pair.get("worker_user") or site.get("user") or "user"),
            "ssh": f"{pair.get('worker_user') or site.get('user') or 'user'}@{pair.get('worker_link_ip') or '10.0.0.2'}",
        }
        self.api_port = int(pair.get("api_port") or site.get("api_port") or 8888)
        self.user = str(site.get("user") or "user")
        self.home = str(site.get("home") or f"/home/{self.user}")
        self.ssh_key = str(site.get("ssh_key") or f"{self.home}/.ssh/id_ed25519")
        oc = site.get("openclaw") or {}
        self.openclaw = {
            "bin": str(oc.get("bin") or f"{self.home}/.npm-global/bin/openclaw"),
            "unit": str(oc.get("unit") or "openclaw-native.service"),
            "gateway_port": int(oc.get("gateway_port") or 18800),
            "head_base": f"http://127.0.0.1:{self.api_port}/v1",
            "worker_base": str(pair.get("worker_openclaw_base") or f"http://{self.head['link_ip']}:{self.api_port}/v1"),
        }
        self.job: Job | None = None
        self.install_job: Job | None = None
        self._jobs_lock = threading.Lock()
        self._status_cache: tuple[float, dict] | None = None
        self._active: str | None = None
        # single-flight for jobs
        self._swap_lock = threading.Lock()
        self._install_lock = threading.Lock()
        self._activity: list[tuple[float, str]] = []
        self._log_lock = threading.Lock()

    # ── persistence ──────────────────────────────────────────────────────
    @property
    def state_file(self) -> str:
        return os.path.join(self.state_dir, "state.json")

    def load_state(self) -> dict:
        try:
            with open(self.state_file, encoding="utf-8") as fh:
                d = json.load(fh)
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def save_state(self, **kv):
        st = self.load_state()
        st.update(kv)
        tmp = self.state_file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(st, fh, indent=2)
        os.replace(tmp, self.state_file)

    def update_state(self, key: str, fn):
        """Read-modify-write one top-level key of state.json."""
        st = self.load_state()
        st[key] = fn(st.get(key))
        tmp = self.state_file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(st, fh, indent=2)
        os.replace(tmp, self.state_file)
        self._status_cache = None

    def activity(self, msg: str):
        with self._log_lock:
            self._activity.append((time.time(), msg))
            self._activity = self._activity[-400:]

    def activity_tail(self, n: int = 80) -> list[dict]:
        with self._log_lock:
            return [{"t": t, "m": m} for t, m in self._activity[-n:]]

    # ── running commands as the box user / on the worker ─────────────────
    def _uid_gid(self) -> tuple[int, int] | None:
        try:
            import pwd
            pw = pwd.getpwnam(self.user)
            return pw.pw_uid, pw.pw_gid
        except KeyError:
            return None

    def user_env(self, extra: dict | None = None) -> dict:
        env = {
            "HOME": self.home, "USER": self.user, "LOGNAME": self.user, "LANG": "C.UTF-8",
            "PATH": f"{self.home}/bin:{self.home}/.hf-cli/venv/bin:{self.home}/.local/bin:"
                    f"{self.home}/.npm-global/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        }
        for k, v in (extra or {}).items():
            env[str(k)] = str(v)
        return env

    def as_user(self, cmd: list[str], extra_env: dict | None = None) -> tuple[list[str], dict]:
        env = self.user_env(extra_env)
        if is_root() and self.user != "root":
            ids = self._uid_gid()
            if ids:
                return (["setpriv", f"--reuid={ids[0]}", f"--regid={ids[1]}", "--init-groups", "--", *cmd], env)
            return (["runuser", "-u", self.user, "--", *cmd], env)
        return (list(cmd), env)

    def ssh_argv(self, remote_cmd: str) -> list[str]:
        ssh = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "-o", "StrictHostKeyChecking=accept-new",
               "-i", self.ssh_key, self.worker["ssh"], remote_cmd]
        return ssh

    def worker_ssh(self, remote_cmd: str, timeout: float = 30):
        argv, env = self.as_user(self.ssh_argv(remote_cmd))
        return sh(argv, timeout=timeout, env=env)

    def worker_py(self, code: str, timeout: float = 20):
        return self.worker_ssh("python3 - " + shlex.quote(code), timeout=timeout)

    # ── observation ──────────────────────────────────────────────────────
    def served(self) -> dict | None:
        if DEMO:
            return {"id": self.models.get(self._active, {}).get("served_id")} if self._active else None
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{self.api_port}/v1/models")
            with urllib.request.urlopen(req, timeout=3) as r:
                d = json.loads(r.read().decode() or "{}")
        except (urllib.error.URLError, OSError, ValueError, TimeoutError):
            return None
        data = d.get("data") if isinstance(d, dict) else None
        if not data:
            return None
        ids = [str(x.get("id")) for x in data if isinstance(x, dict) and x.get("id")]
        return {"id": ids[0] if ids else None, "ids": ids}

    @staticmethod
    def serves(m: dict, served: dict | None) -> bool:
        if not served or not served.get("id"):
            return False
        ids = served.get("ids") or [served["id"]]
        if m["served_id"] in ids:
            return True
        return any(str(match) in str(i) for match in (m.get("served_match") or []) for i in ids)

    def head_containers(self) -> set[str]:
        if DEMO:
            return set(self.models.get(self._active, {}).get("containers") or []) if self._active else set()
        rc, out = sh(["docker", "ps", "--format", "{{.Names}}"], timeout=15)
        return set(out.split()) if rc == 0 else set()

    def worker_containers(self) -> set[str] | None:
        if DEMO:
            return set(self.models.get(self._active, {}).get("containers") or []) if self._active else set()
        rc, out = self.worker_ssh("docker ps --format '{{.Names}}'", timeout=15)
        if rc != 0:
            return None
        return set(out.split())

    @staticmethod
    def mem_available() -> float:
        try:
            with open("/proc/meminfo", encoding="utf-8") as fh:
                for line in fh:
                    if line.startswith("MemAvailable:"):
                        return round(int(line.split()[1]) / 1048576.0, 1)
        except OSError:
            pass
        return 0.0

    def worker_mem_available(self) -> float | None:
        rc, out = self.worker_ssh("awk '/^MemAvailable:/ {printf \"%.1f\", $2/1048576}' /proc/meminfo", timeout=10)
        if rc != 0:
            return None
        try:
            return float(out.strip().splitlines()[-1])
        except (ValueError, IndexError):
            return None

    def openclaw_cfg(self, where: str) -> dict:
        if where == "head":
            try:
                with open(os.path.join(self.home, ".openclaw", "openclaw.json"), encoding="utf-8") as fh:
                    return json.load(fh)
            except (OSError, ValueError):
                return {}
        rc, out = self.worker_ssh(f"cat {self.home}/.openclaw/openclaw.json", timeout=15)
        if rc != 0:
            return {}
        try:
            return json.loads(out)
        except ValueError:
            return {}

    @staticmethod
    def primary_of(cfg: dict) -> str | None:
        try:
            return cfg["agents"]["defaults"]["model"]["primary"]
        except (KeyError, TypeError):
            return None

    def model_running(self, key: str, head_c: set[str], worker_c: set[str] | None) -> bool:
        cs = self.models[key].get("containers") or []
        if any(c in head_c for c in cs):
            return True
        return bool(worker_c) and any(c in worker_c for c in cs)

    def _missing_ready(self, entries) -> list[str]:
        missing = []
        for c in entries or []:
            c = config_mod.render(c, _placeholders(self.site))
            if "file" in c and not os.path.isfile(c["file"]):
                missing.append(c["file"])
            elif "dir" in c and not os.path.isdir(c["dir"]):
                missing.append(c["dir"])
        return missing

    def install_state(self, key: str, fresh: bool = False) -> dict:
        m = self.models[key]
        if DEMO:
            ok = key in ("deepseek1214", "glm53tf")
            return {"installed": ok, "detail": "" if ok else "not installed"}
        missing = self._missing_ready(m.get("ready"))
        return {"installed": not missing, "detail": "; ".join(missing)}

    # ── per-model options: context window and on/off switches ────────────
    def contexts_of(self, m: dict) -> list[dict]:
        """The context windows a card offers (its catalog "contexts", placeholders filled)."""
        return [config_mod.render(c, _placeholders(self.site)) for c in (m.get("contexts") or [])
                if isinstance(c, dict) and "tokens" in c]

    def switches_of(self, m: dict) -> list[dict]:
        """The on/off settings a card offers (its catalog "switches", placeholders filled)."""
        return [config_mod.render(s, _placeholders(self.site)) for s in (m.get("switches") or [])
                if isinstance(s, dict) and s.get("name")]

    def saved_context(self, key: str):
        d = self.load_state().get("contexts")
        v = d.get(key) if isinstance(d, dict) else None
        return v if isinstance(v, int) and not isinstance(v, bool) else None

    def saved_switches(self, key: str) -> dict:
        d = self.load_state().get("switches")
        v = d.get(key) if isinstance(d, dict) else None
        return {k: bool(x) for k, x in v.items() if isinstance(x, bool)} if isinstance(v, dict) else {}

    def effective_model(self, key: str, context=None, switches: dict | None = None,
                        force_switch: str | None = None) -> dict:
        """Card `key` with the saved options (or the given test choices) applied: the context window's env
        settings and the on/off switches' env settings and card fields (served id, OpenClaw name, …)."""
        base = copy.deepcopy(self.models[key])
        saved_ctx = self.saved_context(key)
        want_ctx = context if context is not None else saved_ctx
        contexts = self.contexts_of(base)
        profile = None
        if contexts:
            profile = next((c for c in contexts if c.get("tokens") == want_ctx), None) \
                or next((c for c in contexts if c.get("tokens") == base.get("context")), contexts[0])
            base["context"] = profile["tokens"]
            env = dict(base.get("env") or {})
            env.update({str(k): str(v) for k, v in (profile.get("env") or {}).items()})
            base["env"] = env
            if isinstance(base.get("env_literal"), dict):
                for k in (profile.get("env") or {}):
                    base["env_literal"].pop(k, None)
        sws = self.switches_of(base)
        if sws:
            saved = self.saved_switches(key)
            on = {}
            for s in sws:
                n = s["name"]
                if switches is not None and isinstance(switches.get(n), bool):
                    v = switches[n]
                elif n == force_switch:
                    v = True
                elif isinstance(saved.get(n), bool):
                    v = saved[n]
                else:
                    v = bool(s.get("default"))
                on[n] = v
                env = dict(base.get("env") or {})
                env.update({str(k): str(v2) for k, v2 in (s.get("on" if v else "off") or {}).items()})
                base["env"] = env
                if isinstance(base.get("env_literal"), dict):
                    for k in (s.get("on" if v else "off") or {}):
                        base["env_literal"].pop(k, None)
                fields = s.get("on_fields" if v else "off_fields") or {}
                if fields:
                    base = _deep_merge(base, fields)
            base["switches_on"] = on
        return base

    def option_env(self, key: str, context=None, switches: dict | None = None,
                   force_switch: str | None = None) -> dict[str, str]:
        """Only the env settings the chosen options add (for the recipe's process environment)."""
        base = self.models[key]
        env = {}
        contexts = self.contexts_of(base)
        saved_ctx = self.saved_context(key)
        want_ctx = context if context is not None else saved_ctx
        if contexts:
            profile = next((c for c in contexts if c.get("tokens") == want_ctx), None) \
                or next((c for c in contexts if c.get("tokens") == base.get("context")), contexts[0])
            env.update({str(k): str(v) for k, v in (profile.get("env") or {}).items()})
        sws = self.switches_of(base)
        if sws:
            eff = self.effective_model(key, context=context, switches=switches, force_switch=force_switch)
            on = eff.get("switches_on") or {}
            for s in sws:
                if on.get(s["name"]):
                    env.update({str(k): str(v) for k, v in (s.get("on") or {}).items()})
        return env

    def switch_missing(self, s: dict) -> list[str]:
        """Files an on/off switch still needs before it can be turned on (its "ready" entries)."""
        if DEMO:
            return []
        return self._missing_ready(s.get("ready"))

    def switch_available(self, s: dict) -> tuple[bool, str]:
        """Whether switch `s` can be turned on now, and why not when it can't."""
        missing = self.switch_missing(s)
        if missing:
            return False, f"{s.get('label', s['name'])} isn't downloaded yet ({missing[0]}). Install it from Options\u2026 first."
        if s.get("needs_hf_token") and not self.hf_token():
            return False, (f"{s.get('label', s['name'])} needs a Hugging Face token: accept its terms and save a read "
                           "token on the Settings tab first.")
        return True, ""

    def switch_summary(self, m: dict, on_map: dict) -> list[dict]:
        out = []
        for s in self.switches_of(m):
            n = s["name"]
            on = bool(on_map.get(n))
            missing = self.switch_missing(s)
            available = not missing and not (s.get("needs_hf_token") and not self.hf_token())
            why = ""
            if missing:
                why = "Not downloaded yet — install it here first."
            elif s.get("needs_hf_token") and not self.hf_token():
                why = "Needs a Hugging Face token — save one on the Settings tab first."
            out.append({
                "name": n, "label": s.get("label", n), "off_label": s.get("off_label") or f"{s.get('label', n)}: off",
                "default": bool(s.get("default")), "on": on, "detail": s.get("detail", ""),
                "warn": s.get("warn", ""), "experimental": bool(s.get("experimental")),
                "admin_only": bool(s.get("admin_only")), "needs_hf_token": bool(s.get("needs_hf_token")),
                "gated_repo": s.get("gated_repo"), "installed": not missing, "available": available, "why": why,
            })
        return out

    def _describe_settings(self, m: dict, old_eff: dict, new_eff: dict, changed_sw: dict) -> str:
        parts = []
        if new_eff.get("context") != old_eff.get("context"):
            parts.append(f"context {context_label(new_eff.get('context'))}")
        for n, v in changed_sw.items():
            s = next((x for x in self.switches_of(m) if x["name"] == n), None)
            label = (s.get("label") if s else n) or n
            if not v:
                label = (s.get("off_label") if s else None) or f"{label}: off"
            parts.append(label)
        return ", ".join(parts) or "settings"

    def begin_settings(self, key: str, context=None, switches: dict | None = None) -> Job | None:
        """Change a card's context window and/or on/off switches. The choice is saved; when that model is the
        one serving, it restarts with it as a job (the old settings come back if the new ones won't start).
        Returns None when there is nothing to restart: the model isn't serving (the choice applies the next
        time it's switched to) or already serves those settings."""
        m = self.models.get(key)
        if not m:
            raise ValueError("Unknown model.")
        contexts = self.contexts_of(m)
        offered = {s["name"]: s for s in self.switches_of(m)}
        if context is not None:
            if not contexts:
                raise ValueError(f"{m['title']}'s context window can't be changed here.")
            if not any(c.get("tokens") == context for c in contexts):
                labels = " or ".join(c.get("label") or context_label(c["tokens"]) for c in contexts)
                raise ValueError(f"{m['title']} can be served at {labels} only.")
        switches = dict(switches or {})
        for name, on in switches.items():
            if name not in offered:
                raise ValueError(f"{m['title']} has no setting called {name!r}." if offered
                                 else f"{m['title']} has no settings to change here.")
            if not isinstance(on, bool):
                raise ValueError(f"Say true or false for {name}.")
        if context is None and not switches:
            raise ValueError("Nothing to change.")
        old_eff = self.effective_model(key)
        old_on = dict(old_eff.get("switches_on") or {})
        changed = {n: v for n, v in switches.items() if bool(old_on.get(n)) != v}
        new_on = {**old_on, **switches}
        for n, v in changed.items():
            if v:
                ok, why = self.switch_available(offered[n])
                if not ok:
                    raise ValueError(f"{m['title']}: {why}")
        new_ctx = context if context is not None else old_eff.get("context")
        moved_ctx = context is not None and context != old_eff.get("context")
        new_eff = self.effective_model(key, context=new_ctx, switches=new_on)
        if not moved_ctx and not changed:
            return None
        if self.job and self.job.state == "running":
            raise RuntimeError("A swap is already in progress.")
        st = self.status(fresh=True)
        serving = key in (st.get("active"), st.get("loading"))
        old_saved_ctx = self.saved_context(key)
        old_saved_sw = self.saved_switches(key)
        if serving and not self._swap_lock.acquire(blocking=False):
            raise RuntimeError("A swap is already in progress.")
        try:
            if context is not None:
                self.update_state("contexts", lambda d: {**(d if isinstance(d, dict) else {}), key: int(new_ctx)})
            self.update_state("switches", lambda d: {**(d if isinstance(d, dict) else {}), key: new_on})
            what = self._describe_settings(m, old_eff, new_eff, changed)
            if not serving:
                if moved_ctx or changed:
                    self.activity(f"{m['title']}: {what} \u2014 it applies the next time it's switched to")
                return None
            steps = ["prepare", "stop", "memory", "start", "verify", "openclaw", "rollback"]
            labels = {"prepare": "Getting ready", "stop": "Stopping the current model on both Sparks",
                      "memory": "Waiting for memory on both Sparks", "start": "Reloading with the new options",
                      "verify": "Checking it answers", "openclaw": "Pointing OpenClaw (both Sparks) at it",
                      "rollback": "Restoring the previous options"}
            job = Job(key, key, steps)
            for s in job.steps:
                s["label"] = labels.get(s["key"], s["label"])
            job.kind = "settings"
            job.force_restart = True
            job.change = what
            job.prev_choices = {"context": old_saved_ctx, "switches": old_saved_sw}
            self.job = job
            threading.Thread(target=self._run_swap, args=(job,), daemon=True).start()
            return job
        except Exception:
            if serving:
                self._swap_lock.release()
            raise

    def hf_token_source(self) -> tuple[str | None, str | None]:
        """The Hugging Face token gated weights use: the one saved here, else the service's HF_TOKEN, else the
        box user's own `hf auth login` token file."""
        try:
            with open(os.path.join(self.state_dir, "hf_token"), encoding="utf-8") as fh:
                tok = fh.read().strip()
        except OSError:
            tok = ""
        if tok:
            return tok, "settings"
        if os.environ.get("HF_TOKEN"):
            return os.environ["HF_TOKEN"].strip(), "environment"
        try:
            with open(os.path.join(self.home, ".cache", "huggingface", "token"), encoding="utf-8") as fh:
                tok = fh.read().strip()
        except OSError:
            tok = ""
        if tok:
            return tok, "hf-cli"
        return None, None

    def hf_token(self) -> str | None:
        return self.hf_token_source()[0]

    def set_hf_token(self, token: str | None):
        path = os.path.join(self.state_dir, "hf_token")
        if token:
            tmp = path + ".tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(token.strip() + "\n")
            os.replace(tmp, path)
        else:
            try:
                os.unlink(path)
            except OSError:
                pass

    def status(self, fresh: bool = False) -> dict:
        now = time.time()
        if not fresh and self._status_cache and now - self._status_cache[0] < 2.5:
            return self._status_cache[1]
        st0 = self.load_state()
        measured = st0.get("measured") or {}
        if DEMO:
            head_c = self.head_containers()
            worker_c = self.worker_containers()
            served = self.served()
            worker_ok = True
            head_mem = 6.0 if self._active else 116.0
            worker_mem = 6.0 if self._active else 116.0
            head_oc = self.openclaw_cfg("head") if False else {}
            worker_oc = head_oc
        else:
            head_c = self.head_containers()
            worker_c = self.worker_containers()
            served = self.served()
            worker_ok = worker_c is not None
            worker_c = worker_c or set()
            head_mem = self.mem_available()
            worker_mem = self.worker_mem_available() if worker_ok else None
            head_oc = self.openclaw_cfg("head")
            worker_oc = self.openclaw_cfg("worker") if worker_ok else {}
        active = None
        models = {}
        effs = {}
        for key, m in self.models.items():
            eff = self.effective_model(key)
            effs[key] = eff
            healthy = self.serves(eff, served)
            running = self.model_running(key, head_c, worker_c) or healthy
            if healthy:
                active = key
            inst = self.install_state(key)
            meas = measured.get(key) if isinstance(measured, dict) else None
            contexts = self.contexts_of(m)
            sws = self.switches_of(m)
            on_map = eff.get("switches_on") or {}
            models[key] = {
                "key": key, "title": m["title"], "tagline": m.get("tagline", ""),
                "engine": m.get("engine", ""), "repo": m.get("repo"),
                "context": eff.get("context"), "vision": bool(m.get("vision")),
                "experimental": bool(m.get("experimental")), "notes": m.get("notes") or [],
                "served_id": eff["served_id"], "containers": m.get("containers") or [],
                "order": m.get("order", 9), "perf": m.get("perf"),
                "installed": inst["installed"], "install_detail": inst["detail"],
                "running": running, "healthy": healthy,
                "measured": meas, "eta": m.get("start_timeout_s"),
                "prepare_note": m.get("prepare_note"),
                "openclaw_provider": (eff.get("openclaw") or {}).get("provider"),
                "contexts": [{"tokens": c["tokens"], "label": c.get("label") or context_label(c["tokens"]),
                              "detail": c.get("detail", "")} for c in contexts] or None,
                "switches": self.switch_summary(m, on_map) if sws else None,
                "switches_on": on_map or None,
            }
            self._active = active
        loading = [k for k, v in models.items() if v["running"] and not v["healthy"]]
        ref_by_key = {k: f"{(effs[k].get('openclaw') or {}).get('provider')}/{effs[k]['served_id']}" for k in effs}
        out = {
            "active": active,
            "loading": loading[0] if loading and not active else None,
            "desired": st0.get("desired"),
            "last_swap": st0.get("last_swap"),
            "models": models,
            "api": {"up": served is not None, "served_id": served.get("id") if served else None},
            "nodes": {
                "head": {"host": self.head["host"], "addr": self.head["addr"], "link_ip": self.head["link_ip"],
                         "ok": True, "mem_available_gib": head_mem,
                         "containers": sorted(c for c in head_c if c in self._pair_containers()),
                         "openclaw_primary": self.primary_of(head_oc),
                         "openclaw_ok": self.primary_of(head_oc) is not None},
                "worker": {"host": self.worker["host"], "addr": self.worker["addr"], "link_ip": self.worker["link_ip"],
                           "ok": worker_ok, "mem_available_gib": worker_mem,
                           "containers": sorted(c for c in worker_c if c in self._pair_containers()),
                           "openclaw_primary": self.primary_of(worker_oc) if worker_ok else None,
                           "openclaw_ok": self.primary_of(worker_oc) is not None if worker_ok else False},
            },
            "openclaw_refs": ref_by_key,
            "openclaw_primary": self.primary_of(head_oc),
            "openclaw_worker_primary": self.primary_of(worker_oc) if worker_ok else None,
            "busy": bool(self.job and self.job.state == "running"),
            "install_busy": bool(self.install_job and self.install_job.state == "running"),
            "version": self.version,
            "hostname": socket.gethostname(),
            "demo": DEMO,
        }
        self._status_cache = (now, out)
        return out

    def _pair_containers(self) -> set[str]:
        out = set()
        for m in self.models.values():
            out.update(m.get("containers") or [])
        return out

    def public_host(self, request_host: str | None = None) -> str:
        if request_host:
            h = request_host.strip()
            if h.startswith("["):
                h = h[1:h.index("]")] if "]" in h else h
            elif h.count(":") == 1:
                h = h.split(":", 1)[0]
            if h and h not in ("localhost", "127.0.0.1", "::1"):
                return h
        return str(self.site.get("public_host") or self.head["addr"] or "127.0.0.1")

    def connect_info(self, request_host: str | None = None) -> dict:
        h = self.public_host(request_host)
        st = self.status()
        active = st["models"].get(st["active"] or "") or {}
        return {
            "base_url": f"http://{h}:{self.api_port}/v1",
            "base_url_link": f"http://{self.head['link_ip']}:{self.api_port}/v1",
            "worker_base_url": f"http://{self.head['link_ip']}:{self.api_port}/v1",
            "model": active.get("served_id"),
            "title": active.get("title"),
            "context": active.get("context"),
            "api_key": "none (keyless on the LAN; keep port 8888 on your local network)",
            "chat_url": f"http://{h}:{self.api_port}/v1/chat/completions",
            "openclaw_head": {
                "config": f"{self.home}/.openclaw/openclaw.json",
                "primary": st["openclaw_primary"],
                "provider": active.get("openclaw_provider"),
                "base_url": self.openclaw["head_base"],
            },
            "openclaw_worker": {
                "config": f"{self.home}/.openclaw/openclaw.json",
                "primary": st["openclaw_worker_primary"],
                "provider": active.get("openclaw_provider"),
                "base_url": self.openclaw["worker_base"],
            },
            "sparks": [
                {"role": "head", **st["nodes"]["head"]},
                {"role": "worker", **st["nodes"]["worker"]},
            ],
        }

    # ── recipe configuration on disk ─────────────────────────────────────
    def write_model_config(self, key: str, job: Job | None = None) -> list[str]:
        """Write the recipe's own site files (scripts/local.sh, .env, …) from the catalog.

        Existing values the admin may have customised are only overwritten for the keys
        the catalog manages; local.sh is written whole when missing, else its managed
        keys are replaced in place.
        """
        m = self.effective_model(key)
        wrote = []
        vals = _placeholders(self.site)
        for rel, text in (m.get("config_files") or {}).items():
            path = os.path.join(m["dir"], rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            rendered = config_mod.render(text, vals)
            if os.path.isfile(path):
                with open(path, encoding="utf-8") as fh:
                    old = fh.read()
                merged = self._merge_shell_keys(old, rendered)
                if merged != old:
                    self._write_owned(path, merged)
                    wrote.append(rel)
            else:
                self._write_owned(path, rendered)
                wrote.append(rel)
        env_file = m.get("env_file")
        if env_file:
            path = os.path.join(m["dir"], env_file)
            sample = os.path.join(m["dir"], m.get("env_sample") or "")
            base = ""
            if os.path.isfile(path):
                with open(path, encoding="utf-8") as fh:
                    base = fh.read()
            elif m.get("env_sample") and os.path.isfile(sample):
                with open(sample, encoding="utf-8") as fh:
                    base = fh.read()
            want = {k: config_mod.render(str(v), vals) for k, v in (m.get("env") or {}).items()}
            for k, v in (m.get("env_literal") or {}).items():
                want[k] = config_mod.render(str(v), vals)
            if want:
                merged = self._merge_env(base, want)
                if base != merged or not os.path.isfile(path):
                    os.makedirs(os.path.dirname(path), exist_ok=True)
                    self._write_owned(path, merged)
                    wrote.append(env_file)
        if job is not None and wrote:
            job.say("Wrote recipe settings: " + ", ".join(wrote))
        return wrote

    @staticmethod
    def _merge_shell_keys(old: str, want_text: str) -> str:
        """Keep `old`, replacing each `KEY=...` line that `want_text` sets."""
        want = {}
        for line in want_text.splitlines():
            mm = re.match(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=(.*)$", line)
            if mm:
                want[mm.group(1)] = mm.group(2)
        out, seen = [], set()
        for line in old.splitlines():
            mm = re.match(r"^(\s*(?:export\s+)?)([A-Za-z_][A-Za-z0-9_]*)=(.*)$", line)
            if mm and mm.group(2) in want:
                out.append(f"{mm.group(2)}={want[mm.group(2)]}")
                seen.add(mm.group(2))
            else:
                out.append(line)
        for k, v in want.items():
            if k not in seen:
                out.append(f"{k}={v}")
        return "\n".join(out) + "\n"

    @staticmethod
    def _merge_env(old: str, want: dict) -> str:
        out, seen = [], set()
        for line in old.splitlines():
            mm = re.match(r"^(\s*(?:export\s+)?)([A-Za-z_][A-Za-z0-9_]*)=(.*)$", line)
            if mm and mm.group(2) in want:
                out.append(f"{mm.group(2)}={want[mm.group(2)]}")
                seen.add(mm.group(2))
            else:
                out.append(line)
        if out and out[-1].strip():
            out.append("")
        for k, v in want.items():
            if k not in seen:
                out.append(f"{k}={v}")
        return "\n".join(out) + "\n"

    def _write_owned(self, path: str, text: str):
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(text)
        if os.geteuid() == 0:
            ids = self._uid_gid()
            if ids:
                try:
                    os.chown(tmp, ids[0], ids[1])
                except OSError:
                    pass
        os.replace(tmp, path)

    def ensure_exports(self, job: Job | None = None) -> list[str]:
        """Export the head's weight directories read-only to the worker over NFS (kernel nfsd)."""
        m_paths = []
        for m in self.models.values():
            for p in m.get("export_paths") or []:
                p = config_mod.render(p, _placeholders(self.site))
                if p not in m_paths:
                    m_paths.append(p)
        added = []
        exports_file = "/etc/exports"
        try:
            with open(exports_file, encoding="utf-8") as fh:
                text = fh.read()
        except OSError:
            text = ""
        want_client = self.worker["link_ip"]
        lines = text.rstrip("\n").splitlines() if text.strip() else []
        changed = False
        for path in m_paths:
            have = any(ln.strip().startswith(path + " ") and want_client in ln for ln in lines)
            exists = os.path.isdir(path) or os.path.isfile(path)
            if not have and exists:
                lines.append(f"{path} {want_client}(ro,no_subtree_check)")
                added.append(path)
                changed = True
        if changed:
            tmp = exports_file + ".duo.tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write("\n".join(lines) + "\n")
            os.replace(tmp, exports_file)
            rc, out = sh(["exportfs", "-ra"], timeout=30)
            if job is not None:
                job.say(("Exported " + ", ".join(added) + f" to {want_client} (ro) via NFS"
                         if rc == 0 else f"exportfs -ra failed: {out}"))
        return added

    # ── stopping ─────────────────────────────────────────────────────────
    def _stop_cmd(self, m: dict) -> list[str]:
        return list(m.get("stop_cmd") or ["bash", "./stop.sh"])

    def stop_model(self, key: str, job: Job):
        m = self.models[key]
        d = m["dir"]
        if os.path.isdir(d) and os.path.isfile(os.path.join(d, "stop.sh")):
            cmd = self._stop_cmd(m)
            argv, env = self.as_user(cmd, {"PORT": self.api_port})
            job.say(f"Running {m['title']}'s stop script in {d}")
            rc, out = sh(argv, timeout=600, env=env, cwd=d)
            if out:
                job.say(out)
            if rc != 0:
                job.say(f"(stop script exited {rc}; removing its containers directly)")
        # direct container stop on both Sparks as a backstop
        cs = m.get("containers") or []
        if cs:
            sh(["docker", "update", "--restart", "no", *cs], timeout=30)
        for c in cs:
            if c in self.head_containers():
                rc, out = sh(["docker", "stop", "-t", "60", c], timeout=120)
                job.say(f"docker stop {c}: {out or rc}")
            if c in (self.worker_containers() or set()):
                rc, out = self.worker_ssh(f"docker update --restart no {shlex.quote(c)}; docker stop -t 60 {shlex.quote(c)}",
                                          timeout=120)
                job.say(f"worker docker stop {c}: {out or rc}")
        # wait until gone
        for _ in range(120):
            hc = self.head_containers()
            wc = self.worker_containers() or set()
            if not any(c in hc or c in wc for c in cs):
                job.say(f"{m['title']} is stopped on both Sparks.")
                return
            time.sleep(1)
        raise SwapFailed(f"{m['title']} would not stop on both Sparks.")

    # ── memory ───────────────────────────────────────────────────────────
    def wait_memory(self, key: str, job: Job):
        need = float(self.models[key].get("min_free_gib") or 100)
        deadline = time.time() + 240
        last = {}
        while True:
            job_cancelled(job)
            h = self.mem_available()
            w = self.worker_mem_available()
            if w is None:
                raise SwapFailed("worker Spark is not reachable over ssh to check its memory.")
            if h >= need and w >= need:
                job.say(f"Memory available: head {h:.0f} GiB, worker {w:.0f} GiB (need ~{need:.0f} each).")
                return
            sig = (round(h), round(w))
            if sig != last:
                job.say(f"Waiting for memory on both Sparks: head {h:.0f} GiB, worker {w:.0f} GiB (need ~{need:.0f} each)")
                last = sig
            if time.time() > deadline:
                job.say(f"Still only head {h:.0f} / worker {w:.0f} GiB free after 4 minutes; trying anyway.")
                return
            time.sleep(3)

    # ── starting ─────────────────────────────────────────────────────────
    def start_model(self, key: str, job: Job):
        m = self.effective_model(key)
        d = m["dir"]
        if not os.path.isdir(d) or not os.path.isfile(os.path.join(d, "start.sh")):
            raise SwapFailed(f"{m['title']} isn't installed (no recipe at {d}). Press Install first.")
        self.write_model_config(key, job)
        self.ensure_exports(job)
        cmd = list(m.get("start_cmd") or ["bash", "./start.sh"])
        env_extra = {
            "PORT": self.api_port,
            "WORKER": f"{self.worker['user']}@{self.worker['link_ip']}",
            "FABRIC_PEER": self.worker["link_ip"],
            "WAIT_TIMEOUT": str(min(int(m.get("start_timeout_s") or 3600), 3300)),
            **self.option_env(key),
            **PRIVACY_ENV,
        }
        tok = self.hf_token()
        if tok:
            env_extra["HF_TOKEN"] = tok
        argv, penv = self.as_user(cmd, env_extra)
        logfile = os.path.join(self.state_dir, f"start-{key}-{job.id}.log")
        job.say(f"{' '.join(cmd)} in {d}  (PORT={self.api_port}, worker {self.worker['ssh']})")
        with open(logfile, "w", encoding="utf-8") as fh:
            proc = subprocess.Popen(argv, cwd=d, env=penv, stdout=fh, stderr=subprocess.STDOUT,
                                    stdin=subprocess.DEVNULL, start_new_session=True)
        timeout = float(m.get("start_timeout_s") or 3600)
        self._wait_ready(key, job, timeout, proc, logfile)

    def _wait_ready(self, key: str, job: Job, timeout: float, proc, logfile: str):
        m = self.effective_model(key)
        t0 = time.time()
        pos = 0
        last_beat = t0
        while True:
            if job.cancel_by and job.state == "running":
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                except OSError:
                    pass
                raise SwapFailed(f"Cancelled by {job.cancel_by}.")
            try:
                with open(logfile, encoding="utf-8", errors="replace") as fh:
                    fh.seek(pos)
                    chunk = fh.read()
                    pos = fh.tell()
            except OSError:
                chunk = ""
            if chunk:
                job.say(self._scrub(chunk))
            served = self.served()
            if self.serves(m, served):
                job.say(f"{m['title']} is serving on the pair: {served.get('id')} after {int(time.time() - t0)}s.")
                if proc.poll() is None:
                    try:
                        proc.wait(timeout=25)
                    except subprocess.TimeoutExpired:
                        pass
                # flush whatever the launcher printed after the server answered
                try:
                    with open(logfile, encoding="utf-8", errors="replace") as fh:
                        fh.seek(pos)
                        tail = fh.read()
                    if tail:
                        job.say(self._scrub(tail))
                except OSError:
                    pass
                return
            rc = proc.poll()
            if rc is not None and rc != 0:
                # grab the tail for the message
                raise SwapFailed(f"{m['title']}'s start script exited with code {rc}. See the log above.")
            if rc == 0 and not self.serves(m, self.served()) and time.time() - t0 > 45:
                raise SwapFailed(f"{m['title']}'s start script finished but the API on :{self.api_port} does not serve {m['served_id']}.")
            if time.time() - t0 > timeout:
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                except OSError:
                    pass
                raise SwapFailed(f"{m['title']} did not become ready within {int(timeout / 60)} minutes.")
            if time.time() - last_beat >= 30:
                last_beat = time.time()
                job.say(f"…still loading ({int(time.time() - t0)}s; head {self.mem_available():.0f} GiB free)")
            time.sleep(3)

    @staticmethod
    def _scrub(text: str) -> str:
        """Hide secrets a recipe prints: `KEY=value`, `KEY: value`, `--api-key value`."""
        return SECRETISH.sub(lambda mm: mm.group(1) + mm.group(2) + "•••", text or "")

    # ── verify ───────────────────────────────────────────────────────────
    def verify(self, key: str, job: Job):
        m = self.effective_model(key)
        s = self.served()
        if not self.serves(m, s):
            raise SwapFailed(f"The API on :{self.api_port} answers {s.get('id') if s else 'nothing'}, not {m['served_id']}.")
        job.say(f"API http://127.0.0.1:{self.api_port}/v1 → {s.get('id')} ✓")
        body = {"model": m["served_id"], "max_tokens": 32, "temperature": 0,
                "messages": [{"role": "user", "content": "Reply with OK."}],
                "chat_template_kwargs": {"enable_thinking": False}}
        url = f"http://127.0.0.1:{self.api_port}/v1/chat/completions"
        t0 = time.time()
        r = http_json(url, None, timeout=180, body=body)
        if not (r and r.get("choices")):
            # some engines refuse chat_template_kwargs; retry without
            r = http_json(url, None, timeout=180, body={k: v for k, v in body.items() if k != "chat_template_kwargs"})
        if not (r and r.get("choices")):
            raise SwapFailed("The pair is up but did not answer a test prompt.")
        msg = r["choices"][0].get("message") or {}
        txt = (msg.get("content") or msg.get("reasoning_content") or "").strip()
        usage = r.get("usage") or {}
        tok = usage.get("completion_tokens")
        dt = max(0.001, time.time() - t0)
        job.say(f"Test reply: {txt[:80]!r} ({tok or '?'} tokens in {dt:.1f}s)")
        mrec = {"ok": True, "at": time.time(), "ttft_or_total_s": round(dt, 2), "tokens": tok, "reply": txt[:80]}
        st = self.load_state()
        meas = dict(st.get("measured") or {})
        meas[key] = mrec
        self.save_state(measured=meas)

    # ── OpenClaw on both Sparks ──────────────────────────────────────────
    def openclaw_point_to(self, key: str, job: Job):
        m = self.effective_model(key)
        ref = f"{(m.get('openclaw') or {}).get('provider')}/{m['served_id']}"
        # head
        job.say(f"OpenClaw (head): → {ref}")
        self._openclaw_patch_box("head", m, self.openclaw["head_base"], job)
        # worker
        if self.worker_containers() is None:
            raise SwapFailed("worker Spark is not reachable over ssh; OpenClaw on the worker wasn't repointed.")
        job.say(f"OpenClaw (worker): → {ref} via {self.openclaw['worker_base']}")
        self._openclaw_patch_box("worker", m, self.openclaw["worker_base"], job)
        # read back
        got_h = self.primary_of(self.openclaw_cfg("head"))
        got_w = self.primary_of(self.openclaw_cfg("worker"))
        if got_h != ref or got_w != ref:
            raise SwapFailed(f"OpenClaw read-back shows head={got_h!r}, worker={got_w!r}; expected {ref!r}.")

    def _openclaw_patch_box(self, where: str, m: dict, base_url: str, job: Job):
        cfg = self.openclaw_cfg(where)
        if not cfg:
            raise SwapFailed(f"OpenClaw config on the {where} Spark can't be read.")
        new = openclaw_patch(cfg, m, base_url)
        path = f"{self.home}/.openclaw/openclaw.json"
        payload = json.dumps(new, indent=2) + "\n"
        backup = f"{path}.bak-duo-{int(time.time())}"
        if where == "head":
            if os.geteuid() == 0:
                ids = self._uid_gid()
                if ids:
                    try:
                        os.chown(backup, ids[0], ids[1])
                    except OSError:
                        pass
            try:
                os.replace(path, backup)
            except OSError:
                pass
            self._write_owned(path, payload)
            rc, out = sh(["systemctl", "restart", "--no-block", self.openclaw["unit"]], timeout=30)
            job.say(out or ("OpenClaw gateway restarted." if rc == 0 else f"restart rc={rc}"))
            self._wait_gateway_head(job)
            self._validate_head_openclaw(job)
        else:
            script = (
                "import json,os,sys,time\n"
                f"p={path!r}\n"
                f"cfg=json.loads({json.dumps(json.dumps(new))})\n"
                f"bak=p+'.bak-duo-'+str(int(time.time()))\n"
                "try:\n os.replace(p,bak)\nexcept OSError:\n pass\n"
                "tmp=p+'.tmp'\nopen(tmp,'w').write(json.dumps(cfg,indent=2)+'\\n')\nos.replace(tmp,p)\n"
                "print('patched')\n"
            )
            rc, out = self.worker_ssh("python3 -c " + shlex.quote(script), timeout=30)
            if rc != 0 or "patched" not in out:
                raise SwapFailed(f"Couldn't write OpenClaw config on the worker: {out[-300:]}")
            rc, out = self.worker_ssh(
                f"PATH={self.home}/.local/bin:{self.home}/.npm-global/bin:/usr/local/bin:/usr/bin:/bin "
                f"{self.openclaw['bin']} config validate 2>&1; "
                f"sudo -n systemctl restart --no-block {self.openclaw['unit']} 2>&1 || "
                f"systemctl --user restart --no-block {self.openclaw['unit']} 2>&1",
                timeout=90)
            job.say(out)
            if "valid" not in out.lower() and rc != 0:
                job.say("(worker OpenClaw config validate printed no confirmation; continuing)")
            self._wait_gateway_worker(job)

    def _wait_gateway_head(self, job: Job):
        port = self.openclaw["gateway_port"]
        for _ in range(60):
            with socket.socket() as s:
                s.settimeout(0.5)
                if s.connect_ex(("127.0.0.1", port)) == 0:
                    job.say(f"OpenClaw gateway listens on :{port} (head).")
                    return
            time.sleep(1)
        job.say(f"OpenClaw gateway did not come back on :{port} within 60s (head).")

    def _wait_gateway_worker(self, job: Job):
        port = self.openclaw["gateway_port"]
        for _ in range(60):
            rc, out = self.worker_ssh(f"curl -s -o /dev/null -w '%{{http_code}}' --max-time 2 http://127.0.0.1:{port}/", timeout=10)
            if rc == 0 and "200" in out:
                job.say(f"OpenClaw gateway answers on :{port} (worker).")
                return
            time.sleep(1)
        job.say(f"OpenClaw gateway on the worker did not answer on :{port} within 60s.")

    def _validate_head_openclaw(self, job: Job):
        argv, env = self.as_user([self.openclaw["bin"], "config", "validate"])
        rc, out = sh(argv, timeout=30, env=env)
        job.say(out or f"OpenClaw config validate rc={rc}")

    # ── the swap ─────────────────────────────────────────────────────────
    def _check_switches(self, key: str):
        """Raise NotInstalled when a switch chosen on card `key` can't be served (weights missing, no HF token)."""
        m = self.models[key]
        eff = self.effective_model(key)
        on = eff.get("switches_on") or {}
        for s in self.switches_of(m):
            if on.get(s["name"]):
                ok, why = self.switch_available(s)
                if not ok:
                    raise NotInstalled(f"{m['title']}: {why}")

    def begin_swap(self, target: str) -> Job:
        if target not in self.models:
            raise ValueError("unknown model")
        inst = self.install_state(target, fresh=True)
        if not inst["installed"]:
            raise NotInstalled(f"{self.models[target]['title']} isn't installed yet ({inst['detail']}). Install it first.")
        self._check_switches(target)
        if not self._swap_lock.acquire(blocking=False):
            raise RuntimeError("A swap is already in progress.")
        try:
            st = self.status(fresh=True)
            source = st["active"] or st["loading"]
            steps = ["prepare", "stop", "memory", "start", "verify", "openclaw"]
            labels = {"prepare": "Getting ready", "stop": "Stopping the current model on both Sparks",
                      "memory": "Waiting for memory on both Sparks", "start": "Loading the new model on both Sparks",
                      "verify": "Checking it answers", "openclaw": "Pointing OpenClaw (both Sparks) at it",
                      "rollback": "Restoring the previous model"}
            job = Job(target, source, steps)
            for s in job.steps:
                s["label"] = labels.get(s["key"], s["label"])
            self.job = job
            threading.Thread(target=self._run_swap, args=(job,), daemon=True).start()
            return job
        except Exception:
            self._swap_lock.release()
            raise

    def cancel_job(self, by: str) -> Job:
        job = self.job
        if not job or job.state != "running":
            raise ValueError("Nothing is switching right now.")
        if not job.cancel_by:
            job.cancel_by = by
            job.say(f"Cancel asked for by {by}: stopping at the next safe point and bringing back what was serving…")
        return job

    def _run_swap(self, job: Job):
        target, source = job.target, job.source
        force = bool(getattr(job, "force_restart", False))
        cur = None
        try:
            cur = "prepare"; job.step(cur, "running")
            self.preflight(target, job)
            already = (not force) and self.status(fresh=True)["active"] == target
            job.step(cur, "done")

            cur = "stop"; job.step(cur, "running")
            running = []
            st = self.status(fresh=True)
            for k, v in st["models"].items():
                if k != target and v["running"]:
                    running.append(k)
            if not already and (st["models"].get(target, {}).get("running")):
                running.append(target)            # half-loaded target: start clean
            if force:
                job.say(f"Reloading {self.models[target]['title']} with: {getattr(job, 'change', 'new options')}")
            if not running:
                job.say("Nothing else is running on the pair.")
            for k in running:
                self.stop_model(k, job)
            job.step(cur, "done" if running else "skipped")

            if already:
                job.say(f"{self.models[target]['title']} is already serving — skipping the load.")
                job.step("memory", "skipped"); job.step("start", "skipped")
            else:
                cur = "memory"; job.step(cur, "running")
                self.wait_memory(target, job)
                job.step(cur, "done")
                cur = "start"; job.step(cur, "running")
                job_cancelled(job)
                self.start_model(target, job)
                job.step(cur, "done")

            cur = "verify"; job.step(cur, "running")
            self.verify(target, job)
            job.step(cur, "done")

            oc_note = None
            cur = "openclaw"; job.step(cur, "running")
            try:
                self.openclaw_point_to(target, job)
                job.step(cur, "done")
                oc_note = "Existing OpenClaw chats may still remember the old model — start a new chat if one errors."
            except SwapFailed as e:
                job.say(f"⚠ {e}")
                job.step(cur, "failed", str(e))
                oc_note = f"The model is serving, but OpenClaw wasn't fully repointed: {e}"

            self.save_state(desired=target, last_swap={"to": target, "from": source, "at": time.time(), "ok": True})
            if force:
                self.activity(f"Changed {self.models[target]['title']}'s options: {getattr(job, 'change', 'new settings')}")
            else:
                self.activity(f"Switched the pair to {self.models[target]['title']}" + (
                    f" (from {self.models[source]['title']})" if source in self.models else ""))
            job.state = "done"
            job.note = oc_note
        except Exception as e:  # noqa: BLE001
            msg = str(e) if isinstance(e, SwapFailed) else f"{type(e).__name__}: {e}"
            job.say(f"✗ {msg}")
            if cur:
                job.step(cur, "failed", msg)
            job.error = msg
            job.state = "failed"
            self.save_state(last_swap={"to": target, "from": source, "at": time.time(), "ok": False, "error": msg})
            title = self.models[target]["title"]
            self.activity(f"{'Changing options of' if force else 'Switching the pair to'} {title} failed: {msg}")
            if force:
                if cur in ("memory", "start", "verify"):
                    self._rollback_settings(job, target)
                else:
                    self._restore_choices(target, getattr(job, "prev_choices", {}) or {})
            elif source and source != target and cur in ("memory", "start", "verify"):
                self._rollback(job, source)
        finally:
            job.finished = time.time()
            self._status_cache = None
            self._swap_lock.release()
            job.say("— swap finished —")

    def _restore_choices(self, key: str, prev: dict):
        ctx_prev = prev.get("context")
        sw_prev = prev.get("switches") or {}

        def putc(d):
            d = dict(d) if isinstance(d, dict) else {}
            if ctx_prev is None:
                d.pop(key, None)
            else:
                d[key] = ctx_prev
            return d

        def puts(d):
            d = dict(d) if isinstance(d, dict) else {}
            if sw_prev:
                d[key] = sw_prev
            else:
                d.pop(key, None)
            return d

        self.update_state("contexts", putc)
        self.update_state("switches", puts)

    def _rollback_settings(self, job: Job, key: str):
        job.step("rollback", "running")
        job.say(f"Restoring {self.models[key]['title']}'s previous options…")
        try:
            self._restore_choices(key, getattr(job, "prev_choices", {}) or {})
            for k, v in self.status(fresh=True)["models"].items():
                if v["running"]:
                    self.stop_model(k, job)
            self.wait_memory(key, job)
            self.start_model(key, job)
            self.verify(key, job)
            try:
                self.openclaw_point_to(key, job)
            except SwapFailed as e:
                job.say(f"⚠ {e}")
            job.step("rollback", "done")
            job.note = f"{self.models[key]['title']} is serving again with its previous options."
            self.save_state(desired=key)
            self.activity(f"Restored {self.models[key]['title']}'s previous options")
        except Exception as e:  # noqa: BLE001
            job.step("rollback", "failed", str(e))
            job.say(f"✗ Rollback failed too: {e}")

    def _rollback(self, job: Job, source: str):
        job.step("rollback", "running")
        job.say(f"Bringing {self.models[source]['title']} back so the pair is not left without a model…")
        try:
            for k, v in self.status(fresh=True)["models"].items():
                if k != source and v["running"]:
                    self.stop_model(k, job)
            self.wait_memory(source, job)
            self.start_model(source, job)
            self.verify(source, job)
            try:
                self.openclaw_point_to(source, job)
            except SwapFailed as e:
                job.say(f"⚠ {e}")
            job.step("rollback", "done")
            job.note = f"{self.models[source]['title']} was restored and is serving again."
            self.save_state(desired=source)
        except Exception as e:  # noqa: BLE001
            job.step("rollback", "failed", str(e))
            job.say(f"✗ Rollback failed too: {e}")

    def preflight(self, key: str, job: Job):
        m = self.models[key]
        if not os.path.isdir(m["dir"]) or not os.path.isfile(os.path.join(m["dir"], "start.sh")):
            raise SwapFailed(f"{m['title']} isn't installed (no recipe at {m['dir']}). Press Install first.")
        eff = self.effective_model(key)
        on = eff.get("switches_on") or {}
        for s in self.switches_of(m):
            if on.get(s["name"]):
                ok, why = self.switch_available(s)
                if not ok:
                    raise SwapFailed(f"{m['title']}: {why}")
        if self.worker_containers() is None:
            raise SwapFailed(f"Worker Spark {self.worker['host']} ({self.worker['ssh']}) is not reachable over ssh.")
        h = self.mem_available()
        job.say(f"Pair: head {self.head['host']} ({self.head['link_ip']}) + worker {self.worker['host']} "
                f"({self.worker['link_ip']}); head memory {h:.0f} GiB available now.")

    def stop_serving(self) -> str:
        if not self._swap_lock.acquire(blocking=False):
            raise RuntimeError("A swap is in progress: cancel it, or wait for it to finish.")
        try:
            st = self.status(fresh=True)
            key = st["active"] or st["loading"]
            if not key:
                raise ValueError("No model is running.")
            title = self.models[key]["title"]
            job = Job("stop", key, ["stop"])
            self.stop_model(key, job)
            self.save_state(desired=None)
            self._status_cache = None
            self.activity(f"Stopped {title}; it stays stopped until a model is switched to.")
            return title
        finally:
            self._swap_lock.release()

    # ── install / prepare ────────────────────────────────────────────────
    def begin_install(self, key: str, switch: str | None = None) -> Job:
        if key not in self.models:
            raise ValueError("unknown model")
        if switch:
            sw = next((s for s in self.switches_of(self.models[key]) if s["name"] == switch), None)
            if not sw:
                raise ValueError(f"{self.models[key]['title']} has no setting called {switch!r}.")
            if sw.get("needs_hf_token") and not self.hf_token():
                raise RuntimeError(f"{sw.get('label', switch)} needs a Hugging Face token: accept its terms and "
                                   "save a read token on the Settings tab first.")
        if not self._install_lock.acquire(blocking=False):
            raise RuntimeError("An install is already in progress.")
        try:
            job = Job(f"install:{key}" + (f":{switch}" if switch else ""), None, ["requires", "fetch", "check"])
            job.switch = switch
            self.install_job = job
            threading.Thread(target=self._run_install, args=(job, key), daemon=True).start()
            return job
        except Exception:
            self._install_lock.release()
            raise

    def _run_install(self, job: Job, key: str):
        m = self.models[key]
        switch = getattr(job, "switch", None)
        sw = next((s for s in self.switches_of(m) if s["name"] == switch), None) if switch else None
        cur = "requires"
        try:
            job.step(cur, "running")
            d = m["dir"]
            if not os.path.isdir(d) or not os.path.isdir(os.path.join(d, ".git")):
                if os.path.isdir(d) and os.listdir(d):
                    raise SwapFailed(f"{d} exists and isn't a git checkout; move it aside and try again.")
                os.makedirs(os.path.dirname(d), exist_ok=True)
                job.say(f"Cloning {m['url']} → {d}")
                argv, env = self.as_user(["git", "clone", "--depth", "1", m["url"], d])
                rc, out = self._stream(job, argv, env=env, timeout=900)
                if rc != 0:
                    raise SwapFailed("git clone failed.")
            else:
                job.say(f"Recipe already cloned at {d}.")
            job.step(cur, "done")
            cur = "fetch"
            job.step(cur, "running")
            self.write_model_config(key, job)
            self.ensure_exports(job)
            prep = (sw or {}).get("prepare") or m.get("prepare")
            if prep:
                env_extra = {
                    "PORT": self.api_port,
                    "WORKER": f"{self.worker['user']}@{self.worker['link_ip']}",
                    "FABRIC_PEER": self.worker["link_ip"],
                    **self.option_env(key, force_switch=switch),
                    **PRIVACY_ENV,
                }
                tok = self.hf_token()
                if tok:
                    env_extra["HF_TOKEN"] = tok
                argv, env = self.as_user(list(prep), env_extra)
                job.say(f"$ {' '.join(prep)}   (in {d}, as {self.user})")
                note = (sw or {}).get("prepare_note") or m.get("prepare_note")
                if note:
                    job.say(note)
                rc, _ = self._stream(job, argv, cwd=d, env=env, timeout=6 * 3600)
                if rc != 0:
                    raise SwapFailed(f"{' '.join(prep[:2])} failed (exit {rc}). The log above says why.")
            job.step(cur, "done")
            cur = "check"
            job.step(cur, "running")
            if sw is not None:
                missing = self.switch_missing(sw)
                if missing:
                    raise SwapFailed(f"Still not ready after prepare: {missing[0]}")
            else:
                inst = self.install_state(key, fresh=True)
                if not inst["installed"]:
                    raise SwapFailed(f"Still not ready after prepare: {inst['detail']}")
            job.step(cur, "done")
            self.activity(f"Installed {m['title']}" + (f" · {sw.get('label', switch)}" if sw else "") + " on the pair")
            job.state = "done"
        except Exception as e:  # noqa: BLE001
            msg = str(e) if isinstance(e, SwapFailed) else f"{type(e).__name__}: {e}"
            job.say(f"✗ {msg}")
            job.step(cur, "failed", msg)
            job.error = msg
            job.state = "failed"
        finally:
            job.finished = time.time()
            self._status_cache = None
            self._install_lock.release()

    def _stream(self, job: Job, argv: list[str], cwd: str | None = None, env: dict | None = None,
                timeout: float = 3600):
        """Run argv, streaming its output to the job log (throttled). Returns (rc, tail)."""
        proc = subprocess.Popen(argv, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace", bufsize=1,
                                start_new_session=True)
        t0 = time.time()
        last = t0
        tail: list[str] = []
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                line = self._scrub(line.rstrip("\n"))
                tail.append(line)
                tail = tail[-80:]
                now = time.time()
                if now - last >= 2 or "\r" not in line:
                    if now - last >= 1.0 or "LIVE" in line or "ERROR" in line or "✗" in line:
                        job.say(line)
                        last = now
                if now - t0 > timeout:
                    os.killpg(proc.pid, signal.SIGTERM)
                    job.say(f"…timed out after {int(timeout)}s")
                    break
            proc.wait(timeout=15)
        except Exception:  # noqa: BLE001
            try:
                proc.kill()
            except OSError:
                pass
        return proc.returncode if proc.returncode is not None else 1, "\n".join(tail)


def job_cancelled(job: Job):
    if job is not None and job.cancel_by and job.state == "running":
        raise SwapFailed(f"Cancelled by {job.cancel_by}.")
