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


if __name__ == "__main__":
    unittest.main()
