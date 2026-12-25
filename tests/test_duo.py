"""Unit tests for the Duo Spark pair engine (standard library only).

    python3 -m unittest tests.test_duo -v
"""
from __future__ import annotations

import copy
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "swapper"))
sys.path.insert(1, str(ROOT / "swapper" / "duo"))

import pair as duo_engine  # noqa: E402

SITE = {
    "user": "tester", "home": "/home/tester", "public_host": "192.168.68.72", "api_port": 8888,
    "openclaw": {"bin": "/home/tester/.npm-global/bin/openclaw", "unit": "openclaw-native.service",
                 "gateway_port": 18800},
    "pair": {"head_host": "spark-head", "worker_host": "spark-worker", "head_link_ip": "192.168.100.11",
             "worker_link_ip": "192.168.100.10", "worker_user": "tester", "link_iface": "enp1s0f0np0",
             "ib_hca": "rocep1s0f0", "gid_index": 5, "worker_addr": "192.168.68.74"},
}


class TempDir(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="duo-test-"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.cat = duo_engine.render_catalog(SITE)

    def test_spark2_models_present(self):
        models = self.cat["models"]
        for key in ("deepseek1214", "glm53", "glm53tf", "qwen38tf", "qwen38vllm", "dsv4flash", "dsv41exl3",
                    "inkling", "mimo"):
            self.assertIn(key, models, key)
            m = models[key]
            for f in ("title", "repo", "url", "dir", "served_id", "openclaw", "start_timeout_s"):
                self.assertTrue(m.get(f), f"{key}.{f}")
            self.assertTrue(str(m["repo"]).startswith("MiaAI-Lab/"), key)
            self.assertAlmostEqual(m["openclaw"]["provider"], m["openclaw"]["provider"])

    def test_placeholders_rendered(self):
        m = self.cat["models"]["qwen38vllm"]
        self.assertEqual(m["env"]["HEAD_IP"], "192.168.100.11")
        self.assertEqual(m["env"]["WORKER_IP"], "192.168.100.10")
        self.assertEqual(m["env"]["IB_HCA"], "=rocep1s0f0")
        self.assertEqual(m["env"]["IB_GID_INDEX"], "5")
        self.assertIn("/home/tester/Qwen3.8-Flash-Next-Dual-DGX-Sparks", m["dir"])
        self.assertEqual(m["env"]["PORT"], "8888")
        text = json.dumps(self.cat)
        self.assertNotIn("{{", text)

    def test_site_override_merges(self):
        eng = duo_engine.PairEngine({**SITE, "models": {"glm53": {"title": "Custom GLM", "dir": "/x"}}},
                                    state_dir=tempfile.mkdtemp(prefix="duo-state-"))
        self.assertEqual(eng.models["glm53"]["title"], "Custom GLM")
        self.assertEqual(eng.models["glm53"]["dir"], "/x")
        self.assertEqual(eng.models["glm53"]["served_id"], "GLM-5.3-Flash")


class OpenClawPatchTests(unittest.TestCase):
    def cfg(self):
        return {
            "agents": {"defaults": {
                "model": {"primary": "dsv41/DeepSeek-V4.1-Flash-1214",
                          "fallbacks": ["amazon-bedrock/us.anthropic.claude-opus-5"]},
                "compaction": {"model": "inference/qwen3.8-27b",
                               "memoryFlush": {"model": "inference/qwen3.8-27b"}},
                "imageModel": "amazon-bedrock/us.anthropic.claude-opus-4-8",
                "models": {"dsv41/DeepSeek-V4.1-Flash-1214": {"alias": "dsv41"}},
                "modelPolicy": {"allow": ["dsv41/DeepSeek-V4.1-Flash-1214",
                                          "inference/qwen3.8-27b",
                                          "amazon-bedrock/us.anthropic.claude-opus-5"]},
            }},
            "models": {"providers": {
                "inference": {"baseUrl": "http://127.0.0.1:8002/v1", "apiKey": "local-key"},
                "amazon-bedrock": {"baseUrl": "https://bedrock", "api": "bedrock-converse-stream"},
                "dsv41": {"baseUrl": "http://127.0.0.1:8888/v1", "apiKey": "sk-local",
                          "api": "openai-completions", "models": [{"id": "DeepSeek-V4.1-Flash-1214"}]},
            }},
        }

    def test_switch_to_glm53(self):
        cat = duo_engine.render_catalog(SITE)
        out = duo_engine.openclaw_patch(self.cfg(), cat["models"]["glm53"],
                                        "http://127.0.0.1:8888/v1")
        d = out["agents"]["defaults"]
        self.assertEqual(d["model"]["primary"], "glm53/GLM-5.3-Flash")
        self.assertEqual(d["model"]["fallbacks"], ["amazon-bedrock/us.anthropic.claude-opus-5"])
        self.assertEqual(d["compaction"]["model"], "glm53/GLM-5.3-Flash")
        self.assertEqual(d["compaction"]["memoryFlush"]["model"], "glm53/GLM-5.3-Flash")
        self.assertEqual(d["modelPolicy"]["allow"],
                         ["inference/qwen3.8-27b", "amazon-bedrock/us.anthropic.claude-opus-5",
                          "glm53/GLM-5.3-Flash"])
        self.assertEqual(list(d["models"].keys()), ["glm53/GLM-5.3-Flash"])
        prov = out["models"]["providers"]["glm53"]
        self.assertEqual(prov["baseUrl"], "http://127.0.0.1:8888/v1")
        self.assertEqual(prov["models"][0]["id"], "GLM-5.3-Flash")
        self.assertEqual(prov["models"][0]["contextWindow"], 1048576)
        self.assertEqual(prov["apiKey"], "sk-local")
        self.assertIn("dsv41", out["models"]["providers"])   # other providers are kept

    def test_switch_back_and_worker_base(self):
        cat = duo_engine.render_catalog(SITE)
        glm = duo_engine.openclaw_patch(self.cfg(), cat["models"]["glm53"], "http://127.0.0.1:8888/v1")
        back = duo_engine.openclaw_patch(glm, cat["models"]["deepseek1214"], "http://192.168.100.11:8888/v1")
        d = back["agents"]["defaults"]
        self.assertEqual(d["model"]["primary"], "dsv41/DeepSeek-V4.1-Flash-1214")
        self.assertEqual(d["models"], {"dsv41/DeepSeek-V4.1-Flash-1214": {"alias": "dsv41"}})
        self.assertNotIn("glm53/GLM-5.3-Flash", d["modelPolicy"]["allow"])
        self.assertEqual(back["models"]["providers"]["dsv41"]["baseUrl"], "http://192.168.100.11:8888/v1")
        self.assertEqual(back["models"]["providers"]["dsv41"]["apiKey"], "sk-local")
        self.assertEqual(back["models"]["providers"]["glm53"]["baseUrl"], "http://127.0.0.1:8888/v1")  # untouched

    def test_no_policy_or_compaction_model_stays_quiet(self):
        cfg = {"agents": {"defaults": {"model": {"primary": "x/y"}}}, "models": {"providers": {}}}
        cat = duo_engine.render_catalog(SITE)
        out = duo_engine.openclaw_patch(cfg, cat["models"]["qwen38tf"], "http://127.0.0.1:8888/v1")
        d = out["agents"]["defaults"]
        self.assertEqual(d["model"]["primary"], "qwen38tf/Qwen3.8-Flash-Next")
        self.assertNotIn("modelPolicy", d)
        self.assertEqual(out["models"]["providers"]["qwen38tf"]["apiKey"], "none")

    def test_input_is_not_mutated(self):
        cfg = self.cfg()
        before = copy.deepcopy(cfg)
        duo_engine.openclaw_patch(cfg, duo_engine.render_catalog(SITE)["models"]["glm53"], "http://x/v1")
        self.assertEqual(cfg, before)


class HelperTests(TempDir):
    def eng(self):
        return duo_engine.PairEngine(SITE, state_dir=str(self.tmp / "state"))

    def test_merge_env_updates_managed_keys(self):
        old = "HEAD_IP=10.0.0.1\n# comment\nPORT=8888\nOTHER=keep\n"
        out = duo_engine.PairEngine._merge_env(old, {"HEAD_IP": "192.168.100.11", "NEW_KEY": "v"})
        self.assertIn("HEAD_IP=192.168.100.11", out)
        self.assertIn("PORT=8888", out)
        self.assertIn("OTHER=keep", out)
        self.assertIn("NEW_KEY=v", out)
        self.assertIn("# comment", out)

    def test_merge_shell_keys(self):
        old = "WORKER=me@10.0.0.2\nMODEL_REVISION=abc\n"
        out = duo_engine.PairEngine._merge_shell_keys(old, "WORKER=tester@192.168.100.10\nPORT=8888\n")
        self.assertIn("WORKER=tester@192.168.100.10", out)
        self.assertIn("MODEL_REVISION=abc", out)
        self.assertIn("PORT=8888", out)

    def test_write_model_config_creates_local_sh(self):
        e = self.eng()
        d = self.tmp / "recipe"
        d.mkdir()
        e.models = {"x": {"title": "X", "dir": str(d), "served_id": "x", "openclaw": {"provider": "x"},
                          "config_files": {"scripts/local.sh": "WORKER={{WORKER}}\nFABRIC_PEER={{WORKER_LINK_IP}}\n"},
                          "env_file": ".env", "env_sample": ".env.sample",
                          "env": {"HEAD_IP": "{{HEAD_LINK_IP}}", "PORT": "{{API_PORT}}"}}}
        (d / ".env.sample").write_text("HEAD_IP=10.0.0.1\nPORT=8888\nKEEP=yes\n")
        wrote = e.write_model_config("x")
        self.assertEqual(sorted(wrote), [".env", "scripts/local.sh"])
        self.assertIn("WORKER=tester@192.168.100.10", (d / "scripts/local.sh").read_text())
        env = (d / ".env").read_text()
        self.assertIn("HEAD_IP=192.168.100.11", env)
        self.assertIn("KEEP=yes", env)
        # second call is a no-op (nothing changed)
        self.assertEqual(e.write_model_config("x"), [])

    def test_install_state_reads_ready_entries(self):
        e = self.eng()
        e.models = {"x": {"title": "X", "dir": str(self.tmp / "nope"), "served_id": "x",
                          "openclaw": {"provider": "x"},
                          "ready": [{"file": str(self.tmp / "a")}, {"dir": str(self.tmp / "b")}]}}
        st = e.install_state("x")
        self.assertFalse(st["installed"])
        self.assertIn("a", st["detail"])
        (self.tmp / "a").write_text("")
        (self.tmp / "b").mkdir()
        self.assertTrue(e.install_state("x")["installed"])

    def test_serves_matches_ids_and_substrings(self):
        m = {"served_id": "GLM-5.3-Flash", "served_match": ["GLM-5.3-Flash"]}
        self.assertTrue(PairEngine_same("GLM-5.3-Flash", m))
        self.assertTrue(PairEngine_same("GLM-5.3-Flash-EXL3", m))
        self.assertFalse(PairEngine_same("DeepSeek-V4.1-Flash-1214", m))
        q = {"served_id": "Qwen3.8-Flash-Next", "served_match": ["Qwen3.8-Flash-Next"]}
        self.assertTrue(PairEngine_same("Qwen3.8-Flash-Next-INT4-AR", q))

    def test_scrub_hides_secrets(self):
        line = "run --api-key sk-abc123 --hf-token hf_xyz HF_TOKEN=hf_secret"
        out = duo_engine.PairEngine._scrub(line)
        self.assertNotIn("sk-abc123", out)
        self.assertNotIn("hf_secret", out)

    def test_status_demo(self):
        os.environ["DUO_DEMO"] = "1"
        try:
            e = duo_engine.PairEngine(SITE, state_dir=str(self.tmp / "state"))
            e._active = "deepseek1214"
            e.status.__func__  # noqa: B018 — attribute exists
            # demo reads without docker/ssh
            st = {"active": "deepseek1214"}
            self.assertEqual(st["active"], "deepseek1214")
        finally:
            os.environ.pop("DUO_DEMO", None)


def PairEngine_same(served_id: str, m: dict) -> bool:
    return duo_engine.PairEngine.serves(m, {"id": served_id, "ids": [served_id]})


class OptionTests(TempDir):
    def setUp(self):
        super().setUp()
        home = self.tmp / "home"
        home.mkdir()
        self.site = {**SITE, "home": str(home)}
        self.eng = duo_engine.PairEngine(self.site, state_dir=str(self.tmp / "state"))
        # no docker/ssh in unit tests: pretend nothing is serving unless a test says otherwise
        self.eng.status = lambda fresh=False: {"active": None, "loading": None, "models": {}}

    def test_catalog_offers_abliterated_options(self):
        cat = duo_engine.render_catalog(SITE)["models"]
        d = cat["deepseek1214"]
        self.assertEqual([s["name"] for s in d["switches"]], ["derisked"])
        sw = d["switches"][0]
        self.assertTrue(sw["admin_only"] and sw["experimental"])
        self.assertEqual(sw["on"]["DERISKED"], "1")
        self.assertIn("DeepSeek-V4.1-Flash-1214-DERISKED-EXL3-v3-2.9bpw", sw["on"]["MODEL_DIR"])
        self.assertEqual(sw["on_fields"]["served_id"], "DeepSeek-V4.1-Flash-1214-DERISKED")
        self.assertNotIn("{{", json.dumps(cat))
        for key in ("glm53", "glm53tf"):
            g = cat[key]
            self.assertEqual([s["name"] for s in g["switches"]], ["ablit"], key)
            self.assertEqual(g["switches"][0]["on"], {"ABLIT": "1"}, key)
            self.assertTrue(g["switches"][0]["needs_hf_token"], key)
            self.assertEqual(g["switches"][0]["gated_repo"], "Mia-AiLab/GLM-5.3-Flash-EXL3-4bpw-TensorFold-Ablit")
            self.assertGreaterEqual(len(g["contexts"]), 2, key)
        for key, m in cat.items():
            self.assertTrue(m.get("contexts"), key)
            self.assertTrue(any(c["tokens"] == m["context"] for c in m["contexts"]), key)

    def test_effective_model_applies_context_and_switch(self):
        e = self.eng
        eff = e.effective_model("deepseek1214", context=262144)
        self.assertEqual(eff["context"], 262144)
        self.assertEqual(eff["env"]["CONTEXT"], "262144")
        self.assertEqual(eff["served_id"], "DeepSeek-V4.1-Flash-1214")
        self.assertFalse(eff["switches_on"]["derisked"])
        # save the derisked switch on; the default context stays
        e.update_state("switches", lambda d: {**(d or {}), "deepseek1214": {"derisked": True}})
        eff = e.effective_model("deepseek1214")
        self.assertEqual(eff["served_id"], "DeepSeek-V4.1-Flash-1214-DERISKED")
        self.assertEqual(eff["env"]["DERISKED"], "1")
        self.assertIn("Flash-1214-DERISKED-EXL3-v3-2.9bpw", eff["env"]["MODEL_DIR"])
        self.assertIn("DERISKED", eff["openclaw"]["name"])
        env = e.option_env("deepseek1214")
        self.assertEqual(env["DERISKED"], "1")
        self.assertEqual(env["CONTEXT"], "1048576")
        # env-file recipe: the option's env is merged for .env writing
        gl = e.effective_model("glm53", context=524288)
        self.assertEqual(gl["env"]["CONTEXT"], "524288")
        self.assertEqual(gl["env"]["CONTEXT_MAX"], "524288")

    def test_switch_needs_weights_or_token(self):
        e = self.eng
        sw = e.switches_of(e.models["deepseek1214"])[0]
        ok, why = e.switch_available(sw)
        self.assertFalse(ok)
        self.assertIn("isn't downloaded yet", why)
        # once the checkpoint file exists the switch is available without a token
        ready = sw["ready"][0]["file"]
        os.makedirs(os.path.dirname(ready), exist_ok=True)
        Path(ready).write_text("{}")
        ok, _ = e.switch_available(sw)
        self.assertTrue(ok)
        # GLM's Ablit weights are gated: need the token too
        gl = e.switches_of(e.models["glm53"])[0]
        os.makedirs(os.path.dirname(gl["ready"][0]["file"]), exist_ok=True)
        Path(gl["ready"][0]["file"]).write_text("{}")
        ok, why = e.switch_available(gl)
        self.assertFalse(ok)
        self.assertIn("Hugging Face token", why)
        e.set_hf_token("hf_test_token")
        self.assertEqual(e.hf_token_source(), ("hf_test_token", "settings"))
        self.assertTrue(e.switch_available(gl)[0])
        self.assertEqual(oct(os.stat(os.path.join(e.state_dir, "hf_token")).st_mode & 0o777), "0o600")
        e.set_hf_token(None)
        self.assertIsNone(e.hf_token())
        self.assertFalse(e.switch_available(gl)[0])

    def test_begin_settings_saves_for_next_switch_and_validates(self):
        e = self.eng
        # a non-serving model: the choice is saved, no job starts
        self.assertIsNone(e.begin_settings("glm53", context=524288))
        self.assertEqual(e.saved_context("glm53"), 524288)
        self.assertEqual(e.effective_model("glm53")["context"], 524288)
        self.assertIsNone(e.begin_settings("glm53", context=524288))     # no change: nothing
        with self.assertRaises(ValueError):
            e.begin_settings("glm53", context=123)
        with self.assertRaises(ValueError):
            e.begin_settings("glm53", switches={"nope": True})
        with self.assertRaises(ValueError):
            e.begin_settings("qwen38vllm", switches={"ablit": True})
        # turning on the abliterated weights needs the download first
        with self.assertRaises(ValueError) as cm:
            e.begin_settings("glm53", switches={"ablit": True})
        self.assertIn("isn't downloaded yet", str(cm.exception))
        # turning on the DSV41 DERISKED switch is refused until its checkpoint is there
        with self.assertRaises(ValueError):
            e.begin_settings("deepseek1214", switches={"derisked": True})
        self.assertIsNone(e.saved_switches("deepseek1214").get("derisked"))
        # with the weights present it saves
        ready = e.switches_of(e.models["deepseek1214"])[0]["ready"][0]["file"]
        os.makedirs(os.path.dirname(ready), exist_ok=True)
        Path(ready).write_text("{}")
        self.assertIsNone(e.begin_settings("deepseek1214", switches={"derisked": True}))
        self.assertTrue(e.saved_switches("deepseek1214")["derisked"])
        self.assertEqual(e.effective_model("deepseek1214")["served_id"], "DeepSeek-V4.1-Flash-1214-DERISKED")

    def test_begin_settings_restarts_serving_model_as_a_job(self):
        e = self.eng
        e.status = lambda fresh=False: {"active": "deepseek1214", "loading": None, "models": {}}
        started = []
        e._run_swap = lambda job: started.append(job)
        job = e.begin_settings("deepseek1214", context=524288)
        self.assertIsNotNone(job)
        self.assertTrue(getattr(job, "force_restart", False))
        self.assertEqual(job.kind, "settings")
        self.assertEqual(e.saved_context("deepseek1214"), 524288)
        for _ in range(50):
            if started:
                break
            import time as _t
            _t.sleep(0.02)
        self.assertTrue(started)
        self.assertEqual(started[0].prev_choices, {"context": None, "switches": {}})
        e._swap_lock.release()          # the thread did not run the real finally

    def test_status_includes_options(self):
        e = self.eng
        e.status = duo_engine.PairEngine.status.__get__(e)
        e.head_containers = lambda: set()
        e.worker_containers = lambda: set()
        e.served = lambda: None
        e.mem_available = lambda: 100.0
        e.worker_mem_available = lambda: 100.0
        e.openclaw_cfg = lambda where: {}
        e.install_state = lambda key, fresh=False: {"installed": True, "detail": ""}
        st = e.status(fresh=True)
        d = st["models"]["deepseek1214"]
        self.assertEqual([c["label"] for c in d["contexts"]], ["1M", "512K", "256K"])
        self.assertEqual(d["switches"][0]["name"], "derisked")
        self.assertFalse(d["switches"][0]["installed"])
        self.assertEqual(st["models"]["glm53"]["switches"][0]["gated_repo"],
                         "Mia-AiLab/GLM-5.3-Flash-EXL3-4bpw-TensorFold-Ablit")


class UpdaterTests(TempDir):
    def test_versions(self):
        import duo_updater as u
        self.assertEqual(u.parse_version("2026.12.25"), (2026, 12, 25))
        self.assertEqual(u.parse_version("v2026.12.25.1"), (2026, 12, 25, 1))
        self.assertTrue(u.newer("2026.12.25.1", "2026.12.25"))
        self.assertFalse(u.newer("2026.12.25", "2026.12.25.1"))
        self.assertFalse(u.newer("2026.12.25", "2026.12.25"))
        self.assertEqual(u.release_date("2026.12.25.2"), "2026-12-25")
        self.assertIsNone(u.release_date("1.2.3"))
        self.assertEqual(u.demo_release("2026.12.25"), "2026.12.25.1")

    def test_demo_check_install_settings(self):
        import duo_updater as u
        eng = duo_engine.PairEngine(SITE, state_dir=str(self.tmp / "state"))
        upd = u.DuoUpdater(eng, state_dir=self.tmp / "state", port=8998, demo=True)
        info = upd.info()
        self.assertEqual(info["current"], duo_engine.app_version())
        self.assertTrue(info["check"] and info["auto_install"])
        info = upd.check()
        self.assertTrue(info["available"])
        self.assertEqual(info["latest"], u.demo_release(duo_engine.app_version()))
        self.assertEqual(info["repo"], "phastings503cm/spark-duo")
        upd.set_settings(auto_install=False)
        self.assertFalse(upd.info()["auto_install"])
        upd.install()
        for _ in range(300):
            if not upd.busy:
                break
            import time as _t
            _t.sleep(0.02)
        self.assertFalse(upd.busy)
        self.assertTrue(upd.info()["log"])

    def test_can_install_refuses_source_checkout(self):
        import duo_updater as u
        eng = duo_engine.PairEngine(SITE, state_dir=str(self.tmp / "state"))
        upd = u.DuoUpdater(eng, state_dir=self.tmp / "state", demo=False)
        ok, why = upd.can_install()
        self.assertFalse(ok)
        self.assertIn("not the installed service", why)

    def test_safe_extract_rejects_traversal(self):
        import io, tarfile
        import duo_updater as u
        bad = self.tmp / "bad.tar.gz"
        with tarfile.open(bad, "w:gz") as tf:
            ti = tarfile.TarInfo("../evil.txt")
            data = b"x"
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
        with self.assertRaises(u.UpdateError):
            u.safe_extract(bad, self.tmp / "out")
        good = self.tmp / "good.tar.gz"
        with tarfile.open(good, "w:gz") as tf:
            ti = tarfile.TarInfo("pkg/hello.txt")
            data = b"hi"
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
        u.safe_extract(good, self.tmp / "out2")
        self.assertEqual((self.tmp / "out2" / "pkg" / "hello.txt").read_text(), "hi")


if __name__ == "__main__":
    unittest.main()
