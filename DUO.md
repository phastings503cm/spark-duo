# Spark Duo — the dual DGX Spark portal

This fork of [Spark Swapper](https://github.com/gnubyte/DGX-Spark-Swapper) adds **Spark Duo**:
a one-click model switcher for models meant to run across **two DGX Sparks** (the 2-Spark
recipes listed on [mia-ai.net/models?for=spark:2](https://mia-ai.net/models?for=spark%3A2)).

Spark Swapper itself manages how one box serves a model. Spark Duo sits on the head Spark of a
pair, and a swap does the same job for both Sparks at once:

1. stop whatever is running on both Sparks (the recipe's `./stop.sh`, plus a direct docker stop
   of its containers on the head and the worker as a backstop),
2. wait until both Sparks have enough memory free (MemAvailable on the link over ssh),
3. start the new pair — the recipe's `./start.sh` on the head starts rank 1 on the worker over
   ssh and rank 0 here,
4. check the OpenAI API on the head serves the model, and send it a test prompt,
5. point **OpenClaw on both Sparks** at the serving model (provider, primary model, compaction /
   memory-flush models, allow-list), validating and restarting each gateway. If the model
   loaded but OpenClaw didn't follow, the switch is still a success with a note; if the model
   fails to load, the previous pair model is brought back.

The portal is HTTPS on `:8998` with a self-signed certificate and its own logins (the first
visitor creates the admin, one time; admin can add/remove users and reset passwords).

## Models (the 2-Spark list)

The catalog lives in `swapper/duo/catalog.json`; placeholder values (`{{WORKER}}`,
`{{HEAD_LINK_IP}}`, …) come from the site config `/etc/spark-duo/duo.json`.

| Card | Recipe | Engine |
|---|---|---|
| DeepSeek V4.1 Flash 1214 | `MiaAI-Lab/DeepSeek-V4.1-Flash-1214-2x-DGX-Sparks` | TensorFold Zig · EXL3 2.92-bit · DSpark |
| GLM-5.3-Flash (EXL3, TensorFold) | `MiaAI-Lab/GLM-5.3-Flash-EXL3-2x-DGX-Sparks-TensorFold` | TensorFold Zig · EXL3 4-bit · DFlash2 |
| GLM-5.3-Flash (1104 recipe) | `MiaAI-Lab/GLM-5.3-Flash-DGX-Sparks-1104` | TensorFold 1.1.9 Zig · EXL3 4-bit · DFlash2 |
| Qwen3.8 Flash Next (TensorFold) | `MiaAI-Lab/Qwen3.8-Flash-Dual-DGX-Sparks-TensorFold` | TensorFold Zig · NVFP4 · MTP |
| Qwen3.8 Flash Next (vLLM) | `MiaAI-Lab/Qwen3.8-Flash-Next-Dual-DGX-Sparks` | vLLM TP2+EP · NVFP4 · MTP3 |
| DeepSeek V4 Flash | `MiaAI-Lab/DeepSeek-v4-Flash-DSpark-2x-DGX-Spark` | vLLM · DSpark |
| DeepSeek V4.1 Flash EXL3 (vLLM) | `MiaAI-Lab/DeepSeek-v4.1-Flash-EXL3-2x-DGX-Sparks` | vLLM · EXL3 2.9-bit · DSpark |
| Inkling 2 Small | `MiaAI-Lab/Inkling-2-Small-DGX-Sparks` | TensorFold Zig · EXL3 2.55-bit · DSpark |
| MiMo V2.6 Flash | `MiaAI-Lab/MiMo-V2.6-Flash-2x-DGX-Sparks` | SGLang · MXFP4 · EAGLE |

Each entry tells the engine where the recipe lives, which files it writes into the recipe
(`scripts/local.sh` and/or `.env`), how to install/prepare it (`Install` on the card: `git clone`
+ the recipe's own `prepare.sh`/`download.sh`), how to start and stop it, its served model ID,
its containers on both Sparks, which head directories to export read-only over NFS to the
worker (`/etc/exports` + `exportfs -ra`), and the OpenClaw provider entry to create.

## Install on the head Spark

From the source checkout:

```bash
git clone https://github.com/phastings503cm/spark-duo.git ~/spark-duo
sudo bash ~/spark-duo/deploy/duo/install.sh
```

Or from a [release](https://github.com/phastings503cm/spark-duo/releases): download `spark-duo-<version>.tar.gz`
(and check it against `SHA256SUMS`), unpack it and run its installer:

```bash
tar -xzf spark-duo-<version>.tar.gz
sudo bash spark-duo-<version>/deploy/duo/install.sh
```

A release is published automatically when `swapper/VERSION` changes on `main` (CI must pass): the commit is tagged
`v<version>` and the release carries the full source tarball, `spark-duo-<version>-portal.tar.gz` (the portal on its
own, for an existing `/opt/spark-duo`) and `SHA256SUMS`. Versions are named by the day they ship: `YYYY.M.D`, or
`YYYY.M.D.N` for another release that day. To ship one: bump `swapper/VERSION`, add a `## <version>` section to
`CHANGELOG.md` and push to `main` (or run the `release` workflow by hand on `main`).

It installs the app to `/opt/spark-duo`, writes `/etc/spark-duo/duo.json` (the pair's hosts,
link addresses, interface, IB HCA, GID index and the OpenClaw unit), generates a self-signed
certificate and runs the `spark-duo.service` systemd unit on **https://\<head\>:8998**.

To seed the config on the first install: `sudo DUO_CONF_SRC=~/duo.json bash deploy/duo/install.sh`.
The config is never overwritten afterwards. Edit it and `sudo systemctl restart spark-duo`.

Forgot the admin password: `sudo spark-duo-reset-login`.

### `/etc/spark-duo/duo.json`

```json
{
  "user": "user", "home": "/home/user",
  "public_host": "10.0.0.1", "api_port": 8888,
  "pair": {
    "head_host": "spark-head", "worker_host": "spark-worker",
    "worker_addr": "192.168.1.10",
    "head_link_ip": "10.0.0.1", "worker_link_ip": "10.0.0.2",
    "worker_user": "user", "link_iface": "enp1s0f0np0",
    "ib_hca": "rocep1s0f0", "gid_index": 5,
    "worker_openclaw_base": "http://10.0.0.1:8888/v1"
  },
  "openclaw": {"bin": "/home/user/.npm-global/bin/openclaw",
               "unit": "openclaw-native.service", "gateway_port": 18800},
  "models": {}
}
```

`models` overrides (or adds) catalog entries field by field. `head_link_ip` / `worker_link_ip`
are the addresses on the Sparks' direct ConnectX link (the recipes' `MASTER`/`FABRIC_PEER`
and the worker's ssh target); the worker's OpenClaw uses `worker_openclaw_base` (the head's
link address) to reach the API.

## What a swap does to a recipe

Before starting a recipe the engine writes only the settings the catalog manages:

* `scripts/local.sh` — `WORKER=<worker_user>@<worker_link_ip>`, `FABRIC_PEER=<worker_link_ip>`
  (and `MODEL_REVISION` where the recipe's cached checkpoint needs its pin), leaving any other
  line in the file alone;
* `.env` / `.env.dspark` — the managed keys (`HEAD_IP`, `WORKER_IP`/`WORKER_HOST`,
  `MASTER_ADDR`, `NCCL_IB_HCA`, `NCCL_SOCKET_IFNAME`, the pipes, the NFS share settings, the
  port, …) are replaced in place from the recipe's sample; everything else stays as it was.

Then it runs the recipe's own `./start.sh` as the box user with `PORT`, `WORKER`,
`FABRIC_PEER`, `WAIT_TIMEOUT`, and the privacy env (`TENSORFOLD_NO_UPDATE_CHECK`, `DO_NOT_TRACK`,
`HF_HUB_DISABLE_TELEMETRY`, `VLLM_NO_USAGE_STATS`). Output is streamed into the portal's job
log; secrets in `KEY=value` / `--api-key …` form are masked.

`Stop it` stops the serving pair and keeps it stopped; a switch starts the chosen one. At
boot, if nothing is serving and the last chosen model is installed, the portal brings it back.

## API (for scripts)

Everything the page uses is JSON under `X-Duo: 1` (CSRF header) with the session cookie or
`/api/login`:

```
GET  /api/session   /api/status   /api/connect   /api/activity   /api/catalog
POST /api/setup     /api/login    /api/logout
POST /api/swap {"target": "glm53tf"}   /api/swap/cancel   /api/stop
POST /api/install {"key": "qwen38tf"}       (admin)
```

## Tests

```bash
python3 -m unittest tests.test_duo -v
```

`tests/test_duo.py` covers the catalog rendering, the OpenClaw config rewrite (primary,
compaction, policy, aliases, API key), the recipe settings merge (`local.sh`, `.env`), the
install checks, secret masking and served-ID matching.
