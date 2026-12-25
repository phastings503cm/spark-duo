# Changelog

## 2026.12.25.2

- **Docs: where Spark Duo keeps its update state.** `DUO.md` now says where update packages, unpacked releases and
  the update log/result live (`/var/lib/spark-duo/{downloads,updates,update.log,update-result.json}`) and notes
  the dot on the Settings tab while a newer release is out.

## 2026.12.25.1

- **Per-model options, in the Spark Swapper style.** Cards now carry an **Options…** dialog and the Models tab an
  **Options** panel for the serving model, with the same controls as Spark Swapper: a context-window segmented
  control plus on/off settings. Choice per card: **Abliterated (DERISKED)** for DeepSeek V4.1 Flash 1214
  (`DERISKED=1`: the `DeepSeek-V4.1-Flash-1214-DERISKED-EXL3-v3-2.9bpw` checkpoint, served as
  `DeepSeek-V4.1-Flash-1214-DERISKED`, with its own caches and OpenClaw repointed to the `-DERISKED` id) and
  **Abliterated** for both GLM-5.3-Flash cards (`ABLIT=1`: the gated
  `GLM-5.3-Flash-EXL3-4bpw-TensorFold-Ablit` weights; needs a Hugging Face token). Every card offers its
  context-window choices (`1M`/`512K`/`256K`, `Auto (up to 1M)`, `600K`, …). A switch whose weights aren't on the
  Sparks yet shows **Install it** in Options… and runs the recipe's own prepare with that option's environment;
  turning it on before that is refused. Changing an option on the serving model restarts the pair with it (old
  options come back if it won't start); on any other card it is saved for the next switch. Choices live in
  `/var/lib/spark-duo/state.json` (`contexts`, `switches`); `POST /api/settings` changes them, `POST /api/install
  {"key", "switch"}` installs a switch's weights. Only an admin can turn on an abliterated switch.
- **Settings tab: GitHub releases and self-update.** Admin-only **Settings** tab with **Check now** / **Update now**
  (plus the weekly Sunday check and automatic install toggles): it asks GitHub for the latest release of
  `phastings503cm/spark-duo`, downloads `spark-duo-<version>.tar.gz`, checks it against the release's `SHA256SUMS`,
  compile-checks the new Python, and hands over to `deploy/duo/update.sh` from the new release via `systemd-run`
  (backup of `/opt/spark-duo`, run the new `deploy/duo/install.sh`, wait for the new version, put the old copy back
  if it doesn't come up). Models keep serving — only the portal restarts. The tab also holds the **Hugging Face
  token** (gated weights such as GLM's Abliterated) and lists which options need it. New endpoints: `GET
  /api/updates`, `POST /api/updates/check`, `/api/updates/install`, `/api/updates/settings`, `GET`/`POST
  `/api/hf/token`.

## 2026.12.25

- **No logs from queries.** The pair recipes' engine containers now run with Docker's `--log-driver none` (and the
  Sparks' Docker daemon defaults to it), so no per-request line reaches a container log; recipes keep `LOG_KEEP=0`
  (no gz logs saved on stop) and the DeepSeek engine runs with no NVMe session tier (`TF_DSV41_SESSION_DISK=`),
  so no prompt/KV state is written to `/sessions`. Host nginx access/error logs and the OpenClaw TLS fronts stop
  logging too. Existing logs, session files and old container logs were wiped.

## 2026.12.24

- **Spark Duo: the dual DGX Spark portal** (new public repo: phastings503cm/spark-duo). A fork of Spark Swapper that swaps the models built for **two** DGX
  Sparks (the 2-Spark recipes on mia-ai.net/models?for=spark:2) instead of one box: a swap stops whatever runs on
  both Sparks, waits for memory on both, runs the new pair's recipe (`./start.sh` on the head starts rank 1 on the
  worker over ssh), checks the API, and points OpenClaw on **both** Sparks at the serving model (provider, primary,
  compaction and allow-list, validating and restarting each gateway), with rollback when the load fails. Its own
  HTTPS portal on `:8998` with logins, the 9-recipe pair catalog (`swapper/duo/catalog.json`), per-recipe settings
  written into `scripts/local.sh` / `.env`, NFS exports for the worker, install/prepare from the card, and unit
  tests (`tests/test_duo.py`). Install on the head Spark with `sudo bash deploy/duo/install.sh`; see `DUO.md`.
## 2026.12.18

- **The model API's own certificate.** Another nginx site listening on :11443 (an OpenClaw setup's own front, with
  its own certificate) could answer instead of Spark Swapper's, while the Connect tab's codes still named this
  page's certificate, so Vision pinned the wrong one and refused the model API. Connection codes and
  `/api/connect` now also carry `api_fingerprint`: the certificate :11443 really presents. Provisioning ▸ HTTPS
  front reports when something else answers the port, names the program holding it, and run again sets the other
  nginx site aside (a copy goes to `/etc/spark-swapper/set-aside-nginx-sites/`) so Spark Swapper's front, which
  also serves the OpenClaw gateway at `/`, takes the port back.

## 2026.12.17.1

- **Mistral 5 Nano: the llama.cpp build links.** The `llamacpp-nemochonk` image compiled but failed its last step:
  `libggml-cuda` calls the CUDA driver (`cuMemCreate` and the rest of the virtual-memory API), and a `docker build`
  has no `libcuda.so.1`. llama-server now links with `--allow-shlib-undefined`, as llama.cpp's own CUDA Dockerfile
  does; `--gpus all` provides the driver when the container runs. Install Mistral 5 Nano again to build it.

## 2026.12.17

- **Mistral 5 Nano** (*experimental*): Mistral's 17 December release, the Mistral 5 Nano Preview
  (`mistralai/NemoChonk-Nano-95B-A7B-Preview`: 95.2B parameters, 6.7B active, images in, tool calls, reasoning effort
  low/high/max, a 1M-token window). It runs from loom-fun's MXFP4_MOE GGUF (pinned): Mistral's own MXFP4 experts bit
  for bit, the rest Q8_0 on Mistral's FP8 grid, KLD 0.0016 against the full weights; ~53 GiB with the vision
  projector, so it starts once 70 GiB are free. llama.cpp gained the architecture the same day
  (ggml-org/llama.cpp#35028) and no release binary has it yet, so a new `llamacpp-nemochonk` build compiles
  llama-server from the merge commit (`80ca635e`, sha256-checked source, CUDA 13.0 for the GB10 only, eight compile
  jobs, 24 GiB of free memory required); the other llama.cpp cards keep their image. Windows of 256K (the default),
  128K and an experimental 1M; Mistral's sampling (temperature 1.0, top_p 1.0, min_p 0.005); a **Thinking by
  default** switch (reasoning effort high, or low) and an experimental **MTP drafts** switch (the model's own head,
  one draft at a time). Mistral 5 Flash (422B) has no card: its smallest published quantization is 196 GiB, and the
  Spark has about 121 GiB.

## 2026.12.16

- **GLM-5.3-Flash: an Abliterated switch on one Spark** (*experimental*, admins only, off by default). The
  recipe's abliterated weights (`ABLIT=1`, Mia-AiLab/GLM-5.3-Flash-EXL3-4bpw-TensorFold-Ablit, pinned at
  `57edefd2`) are a ~164 GiB 4bpw tree for two Sparks, and its `graft.py` only moves tensors between trees of one
  layout. The switch builds a single-Spark overlay instead (`swapper/recipes/glm53_ablit.py`, which the catalog
  carries): the 2.5bpw checkpoint with layers 15–43's EXL3 `o_proj` replaced by the Ablit weights' 29 BF16 ones,
  served as `MODEL_SOURCE=local`. It downloads only those tensors (2.3 GiB of byte ranges out of the gated
  repository), checks each against `ABLIT_META.json`'s sha256 (and that file against a pinned git blob id), and
  copies the 10 shards that held the old tensors with same-length headers that leave them out, so every other
  tensor keeps its bytes and offset; the rest are hard links (~70 GB of disk in all). TensorFold picks each
  projection's format from what's stored and packs BF16 to 8 bits at load: ~0.5 GiB more memory, and the default
  window still fits. The overlay is built once, before the first start with the switch on, as the recipe's user;
  it needs a saved Hugging Face token whose account accepted the repository's terms. Not yet run on a Spark: the
  recipe measured refusals and quality on the 4bpw tree, not this overlay.
- **GLM-5.3-Flash: a host that kept freezing.** A Spark serving it froze hard (powered, unresponsive) after about
  30 minutes of agent use, with ~5.8 GB available and the recipe's memory guard silent. The card now runs
  [Spark Swapper's stability fork](https://github.com/gnubyte/GLM-5.3-Flash-1210-DGX-Spark) of the recipe, pinned
  at `3a75d82d` (the 1210 recipe at `ccfc2be6` plus script-only changes; the engine image is the same, so nothing
  rebuilds):
  - the engine leaves the host 7 GiB instead of 4.5 (`MEMORY_RESERVE_GIB`), so the window is now an auto-fitted
    **320K** (the page pool holds ~420K tokens); the recipe's 768K fits only with the thin reserve that froze it;
  - a memory guard that checks every second without starting other programs, and kills the engine outright under
    2 GiB, or under 3.5 GiB for 2 s, or at a sustained memory stall (it used to wait 4 s under 2.5 GiB, then stop
    gracefully for up to a minute); its samples (memory, stall, temperature) survive a crash;
  - the container is the kernel OOM killer's first choice; video tokens and queued requests are capped; prompt
    passes wait while the chip is over 90 °C; the engine's memory-pressure governor is on;
  - `CONTEXT=auto` now retries the engine's "other streams' fixed parts" refusal instead of exiting silently.
  A box on the older checkout is asked to **Update** before its next start (a new `git_head` ready check), and the
  installer points the checkout's origin at the fork.
- **Provisioning ▸ Crash safety** (optional, on a Spark): earlier memory reclaim (`vm.min_free_kbytes` 512 MiB,
  `vm.watermark_scale_factor` 20; about 1 GiB less for model KV pools), a panic after a task hung for 5 minutes with
  a reboot 3 minutes later (`kernel.hung_task_panic`, `kernel.panic=180`: the chip cools first), the journal kept
  and synced every 15 s, and chrony without `rtcsync` in place of systemd-timesyncd (servers carried over), so the
  kernel never writes the hardware clock — a write that can latch a GB10's GPU near 611 MHz until AC power is
  removed.
- **The GB10 latch, seen without fans.** Diagnostics flags it when the GPU is busy but stays under 900 MHz for
  about a minute and a half (nvidia-smi now also reads utilisation), for boxes whose firmware exposes no fan
  readings; the fan check stays for those that do.
- A switch's `fetch` (the step that gets a switch's own weights before a start) now runs for recipe-script
  cards too, as the user the recipe runs as, and can name a `done` file instead of a Hugging Face snapshot.
- **Crash logs and diagnostics.** A box that goes down hard (unified memory exhausted, a thermal or power-off by
  the embedded controller, a GB10 firmware fault) now leaves decisive evidence, and the memory side is guarded:
  - every Memory-tab sample also goes to a ring on disk (`state_dir/memring`, 48 h), with memory pressure (PSI),
    OOM-kill and reclaim-stall counters, the hottest thermal zone, the fans and (every 30 s) the GPU's
    temperature, power and clocks; it's fsync'd every 10 s, and on every sample while memory is short, under
    pressure or hot. The Memory tab can show the last hour of the boot before this one.
  - the boot record (`boots.json`) and a verdict on the previous boot (`crashes/<boot id>.json`, from the record,
    the ring and that boot's journal); a boot is clean only when the host shuts down (SIGTERM while
    `systemctl is-system-running` says `stopping`), never on a service restart.
  - after an unclean end while a model served, that model isn't started again at boot
    (`boot_autostart_after_crash`, off by default); the Models and Memory tabs show a banner with Export crash log,
    Start it anyway and Dismiss, and `/api/status` carries `last_crash`.
  - a last-resort low-memory guard (`lowmem.py`): every 0.5 s, from `/proc` alone; under 1.5 GiB available for
    two looks, or PSI full ≥ 40 % for 3 s, while a model serves, it kills the serving container's cgroup at once
    (`cgroup.kill`, else `docker kill -s KILL`), keeps Docker from reviving it and records why
    (`low_memory_guard` in the site config).
  - a recipe card's exited container has its `docker logs --timestamps` and redacted `docker inspect` copied to
    `crashes/<boot id>/` before the next start, so the recipe's cleanup can't erase the crashed run's log.
  - Settings ▸ Diagnostics: health findings with fixes (a GPU latched at its fail-safe clock, a journal that isn't
    kept or syncs every 5 minutes, thin headroom, heat, an unclean last boot), **Keep the last minutes before a
    crash** (journald `Storage=persistent`, `SyncIntervalSec=15s`) and **Export crash log**, a redacted
    `.tar.gz` of all of it (`GET /api/diagnostics/export`, admins signed in to the page only).

## 2026.12.15

- **GLM-5.3-Flash, hardened for the DGX Spark.** The card now follows the recipe's 1210 release
  ([MiaAI-Lab/GLM-5.3-Flash-1210-DGX-Spark](https://github.com/MiaAI-Lab/GLM-5.3-Flash-1210-DGX-Spark),
  which the Single-DGX-Spark repository now redirects to), **pinned at `ccfc2be6`**: TensorFold 1.3.0
  (`81de26f6`) with 96 engine patches. What made it struggle, and what changed:
  - *An unpinned checkout rebuilt the engine in the middle of a switch.* The recipe's image tag is a hash of
    its patches, and the install used to clone the recipe's moving `main` and fast-forward it on every update:
    once the patches changed (58 → 96), the next switch started a one-hour engine build inside a 45-minute
    start. The checkout is pinned now, the install builds the image (`prepare.sh --image`) and checks the
    weights (`prepare.sh --weights`) itself, removes engine images an older recipe built (~40 GiB each), and
    a new **recipe-image check** asks the recipe which image it runs (`prepare.sh --label`): a switch refuses
    to start, before the running model is stopped, until that image is built.
  - *768K didn't always fit.* The default window now **auto-fits** (`CONTEXT=auto`, up to 768K): when the
    engine refuses the window for memory, the recipe starts once more at the largest window that fits and
    remembers it for the boot, and OpenClaw is told the window the server reports. 256K and 128K stay fixed.
  - *The memory gate undercounted.* Spark Swapper's start gate read MemAvailable alone, while GB10 engines
    also count the free pages parked on the kernel's per-CPU lists (2–9 GiB after a model stops): it now
    counts them the same way (`meminfo()`'s `available`, with `mem_available` and `parked` beside it), so a
    switch no longer waits three minutes for memory the engine already has. When it does run out of time,
    the log names what holds the most memory.
  - A **Tool-call guard** switch (on) sets the recipe's `TF_TOOL_CALL_GUARD=1`, its fix for replies that
    carry raw `<tool_call>` text. The figures are the 1210 recipe's: 44.7 tok/s alone, 76.0 across four,
    1,865 prefill at 32K; ~100.29 GiB of weights, ~638 MiB of state a stream. The start waits for 110 GiB.
- **DeepSeek V4.1 Flash 1214** (*experimental*): DeepSeek's December release in Unsloth's UD-IQ1_S dynamic
  GGUF, run as [Unsloth's guide](https://unsloth.ai/docs/models/deepseek-v4.1-flash) runs it on mainline
  llama.cpp — b12973, the build Qwen4 and Ripple already use, which has the `deepseek41` architecture, the
  Engram flags (`--load-mode mmap --lazy-mode on`, `per_layer_token_embd` on the CPU) and DSpark drafts. The
  routed experts (~114 GiB at 1 bit) are memory-mapped on the CPU side (`--cpu-moe`), so the page cache keeps
  the ones in use; the 111 GB Engram table is read from the SSD row by row. Images in, parallel tool calls,
  windows of 128K, 256K or 1M, and an experimental **DSpark drafts** switch (Unsloth's 1214 drafter). About
  242 GB of download at a pinned revision.
- **YoungAi DeepSeek V4.1 Flash** (*experimental*): wenzhouwu's
  [YoungAi build](https://huggingface.co/wenzhouwu/YoungAi-DeepSeek-V4.1-Flash) — a ~1.6-bit vector-quantized
  V4.1 Flash base (113.6 GB, MTP built in) with the official n-gram tables read from the SSD and a coding
  sidecar that brings its next token closer to the full model's (a switch). It runs the release's own
  `ds4-server` (pinned by sha256) inside NVIDIA's CUDA 13 runtime image (pinned by digest); nothing is
  installed on the host. The install downloads ~318 GB with a new self-contained fetcher
  (`swapper/recipes/youngai_fetch.py`, whose text the catalog carries): every file checked against the
  repository's hashes, the base's 40 parts joined and deleted one at a time, resumable, and official n-gram
  shards already in the Hugging Face cache linked rather than downloaded again. 45.5 tok/s decode on the
  author's Spark. `served()` now also reads a server's window from `context_length`.
- **Music tab** (DGX Spark): music models as their own server on 127.0.0.1:8897, one at a time, beside the
  chat model or instead of it, with Install, Start, Stop and a Try it panel that plays and downloads the song.
  - **ACE-Step 1.5** (MIT): whole songs with vocals in 50+ languages, up to 10 minutes — about 8 s a song on a
    Spark. Its published image is amd64 only, so the install builds one on the box from the project's own
    lockfile (torch 2.10.0+cu130 for aarch64, the PyTorch LM backend).
  - **MiniMax Music 3** and **YuE2 3B** on vLLM-Omni's `/v1/audio/speech` (they run instead of the chat
    model: their deploy configs reserve most of the GPU), and **Stable Audio Open 1.0** on `/v1/audio/generate`
    (instrumental, gated).
  - A song is a job, like a video: followed in the background and kept until it's one of the newest 20.
    Media installs can now build an image (`docker_build`) as well as pull one.
- **Unload one model to load another.** When a picture, video, music or 3D model doesn't fit beside the chat model,
  the refusal names the other tabs' models whose unloading would make room ("Unloading MiniMax Music 3 (Music tab)
  would make room") and offers **Unload … and start**, which stops them and starts this one (`/api/media/start`
  with `make_room`). A model running instead of the chat model is never unloaded this way. The Memory tab lists
  what's **loaded now** beside the chat model, each with an **Unload** button.
- **MedGemma 2** (*experimental*), under a new **Medical** heading below the general chat models: Google's medical
  Gemma 4 in Unsloth's GGUFs on llama.cpp b12973 (which has the gemma4 architecture and its vision projector) —
  medical text and images (chest X-rays, CT and MRI slices, dermatology, pathology, ophthalmology), tool calling,
  thinking on request (a switch). **Options…** picks 26B-A4B UD-Q8_K_XL (the default), UD-Q4_K_XL or BF16, or the
  small E4B, and a 64K or 128K window (128K is what Google validated). Not for clinical use; Google's Health AI
  Developer Foundations terms apply. A chat card's `category` shows as a label on it.
- **3D tab** (DGX Spark): Sandflow's **Dust** models (9B, 4B, 2B; CC BY-NC 4.0) on vLLM write a Sand3D program
  from a description or one to four pictures, and the Swapper builds it into a GLB in a sealed executor container
  (no network, no capabilities, an 8 GB cap), retrying a program that fails at a warmer temperature as the card
  advises. The page shows the GLB turning on a canvas (drag to turn it), with the program and a download.
  Blender's `bpy` has no Linux Arm build, so the executor is an x86-64 image (Python 3.13, the hash-pinned
  lockfile of comfyui-dust's `execute` package) run under QEMU: a new Provisioning item, **x86-64 emulation**,
  installs Ubuntu's `qemu-user-static`.
- **More music**: **ACE-Step 1.5 XL base** (the 4B base DiT at 50 guided steps) and **Stable Audio 3 medium**
  (instrumental, up to 380 s, gated; served from a prepared folder, the only way vLLM-Omni v0.34.0 can).
  **ACE-Step fix:** its container now builds a writable `/app/checkpoints` of links at start, with the DiT's model
  code copied from the checkout, and puts remote code in `HF_MODULES_CACHE=/tmp` — ACE-Step writes both into
  folders the read-only cache can't take, and a folder it found missing would have sent it to ModelScope.
- The process tests that read `/proc` or the Windows API are skipped on a Mac, where neither exists (CI runs them
  on Linux and Windows).
- **Memory tab**: what holds the box's memory and how that changed, sampled every 2 seconds with an hour kept.
  A map of the whole memory by kind (GPU and driver allocations — on a Spark, the models' weights and KV
  caches —, programs, shared memory, the kernel, the page cache, parked free pages, free), the same by who
  holds it, a chart over 5, 15 or 60 minutes by kind or by container with every switch, container start and
  stop and big jump marked, a "what changed" table, and every container's and the largest processes' memory
  (their cgroup's own pages and page cache, and the GPU's figure where it gives one). `GET /api/memory`.

## 2026.12.9.2

- **The TensorFold servers answer through the HTTPS front again.** The engine refuses a request whose `Host`
  it doesn't recognise when it is bound to loopback — a DNS-rebinding check — and the HTTPS front proxies a
  request under the box's public address as its `Host`, so the first request from another machine (the
  Connect tab's "say hello", a vision request, any chat from a phone or laptop) came back a 403: *"Host header
  is not allowed on this loopback bind"*. The GLM-5.3-Flash, Qwen3.8 Flash Next and Nemotron 3.5 Bolt cards
  now pass the box's public address to the server as `--allowed-host` (GLM through the recipe's
  `SERVE_EXTRA_ARGS`, Flash Next and Bolt as extra `start.sh` arguments), so the front's proxied `Host` is
  trusted. The site config's `public_host` is now available to catalog entries as `{{PUBLIC_HOST}}`. A box
  whose IP changes still needs its `public_host` updated (the Connect tab shows it) and the model restarted.

## 2026.12.9.1

- **GLM-5.3-Flash on the DGX Spark** (*experimental*): Z.AI's GLM-5.3-Flash mixture of experts from Mia's
  AI Lab's EXL3 quantization (2.5 bpw routed experts, native 5/6-bit dense/attention/output weights), on
  TensorFold's native Zig/CUDA server — the engine the recipe
  [MiaAI-Lab/GLM-5.3-Flash-Single-DGX-Spark](https://github.com/MiaAI-Lab/GLM-5.3-Flash-Single-DGX-Spark)
  pins (commit `81de26f6` plus its 58 engine patches, built on the box for the GB10). Images and video in,
  tool calls, thinking on request.
  - **Install** builds the engine image (~40 GiB, about an hour) and downloads the ~95 GiB checkpoint and
    the ~2 GiB DFlash2 drafter with Spark Swapper's own resumable, checksum-verified downloader — then
    hard-links them into the recipe's cache with the `.revision` stamp the recipe checks, so the recipe
    never needs the host's `hf` CLI (which a Spark may not have). About 2–4 hours, ~150 GB of free disk.
  - **One Spark, one rank (TP=1).** The recipe's two-Spark and four-Spark modes, its
    block-FP8 and 4bpw checkpoints and its gated abliterated weights need more than this box or a gated
    download, so they aren't offered. The window is the recipe's single-Spark maximum.
  - **Options…** picks a window of 768K (the default), 256K or 128K, and two switches: **Thinking by
    default** (off; a request asks for thinking with a top-level `thinking` field or `reasoning_effort`)
    and **DFlash2 drafts** (on — incoai's drafter, **CC BY-NC-ND 4.0, non-commercial**; off serves without
    it, slower, and keeps no non-commercial weights on the box). The 2.5bpw checkpoint has no MTP layer,
    so DRAFTER=mtp isn't an option.
  - **Memory:** ~100 GiB of weights in memory, one shared FP8 page pool for the KV cache (6.80 KiB a
    token), ~510 MiB of fixed state a stream, the drafter's ~2 GiB. The start waits for 110 GiB free; the
    recipe itself refuses to start with under 100 GiB available and a memory guard stops the server if
    available memory stays under 2.5 GiB. No container memory limit applies — the recipe runs its own
    ranks.
  - **What to expect:** the recipe's own sparkDash figures on one Spark: 43.7 tok/s decode alone and 74.5
    across four on prose, 1,297 prefill at 32K. Spark Swapper measures it on your box after the first
    load. The server checks the API key (`TENSORFOLD_API_KEY`, which Spark Swapper sets) and binds to
    127.0.0.1; other machines reach it through the HTTPS front.
  - The demo shows the card as not downloaded, like the other large models.

## 2026.12.9

- **DeepSeek V4.1 Flash 1017 on the DGX Spark** (*experimental*): DeepSeek's October 17 update of
  V4.1 Flash in Baekpica's vector-quantized GGUF, sized for one 128 GB Spark, on ds4-dfm-rs v0.1.3
  — the engine the recipe [dedene/DeepSeek-V4.1-Flash-1017-DGX-Spark](https://github.com/dedene/DeepSeek-V4.1-Flash-1017-DGX-Spark)
  was built for. Images in, tool calls, the model's own 1,048,576-token window.
  - **Install** builds the engine from its pinned commit (`make cuda-spark`, sm_121a, on
    nvidia/cuda:13.0.0-devel pinned by digest) and downloads about 318 GB: the 113.6 GB base joined
    from 40 parts in place, the two 1017 Engram shards (189 GiB) and the 0.9 GB vision sidecar, each
    file checked against the recipe's pinned SHA256SUMS by the recipe's own download.sh, run inside
    the engine image. Resumable, and a no-op once the files are there. About 3–5 hours on a Spark.
  - **The window is the model's own**: ds4-server reads 1,048,576 tokens from the model and refuses
    `--ctx`, and serves one request at a time (concurrent requests queue), so the card offers no
    windows to choose. The start gate waits for 115 GiB free: the recipe measures 111–113 GB used
    once loaded, also at a 110K-token prompt. The base is memory-mapped with no container memory
    limit (a cgroup cap would evict exactly those pages).
  - **io_uring**: the container runs Docker's default seccomp profile with the three io_uring
    syscalls allowed, written to the box at install. The engine reads Engram rows with io_uring;
    without it the engine silently falls back to serial preads (prefill 147 instead of ~1,100
    tok/s). The boot log says which path runs.
  - **What to expect**: the quantization is lossy on purpose — the recipe's card says it picks the
    same next token as the full model 69–79% of the time — and the engine is young (v0.1.3).
    dedene's Spark agent benchmark (thinking off, temperature 0, one request at a time) measured
    39.4 tok/s decode weighted over code, prose and tool calls, 1,145 prefill at ~32K and 12.1
    agent-loop steps per minute; its prompt-injection resistance was the best of the five models
    compared there. Spark Swapper measures it on your box after the first load.
  - Thinking is off unless the request asks for it (a top-level `"thinking": {"type": "enabled"}`
    or `reasoning_effort`); the reasoning comes back in `message.reasoning_content`. DeepSeek
    recommends temperature 1.0 and top_p 1.0. The server has no API key of its own, so the HTTPS
    front enforces it, as with the TensorFold 27B and Nemotron cards.
  - The Engram tables must be the 1017 shards this card downloads: the V4.1 ones load without an
    error and quietly run a mismatched model. The download fetches only the 1017 ones.

## 2026.12.8

- **Images and Video: two new tabs that make pictures and videos with models on the box, beside the chat model or
  instead of it.** Each tab runs one model at a time as a server of its own, on 127.0.0.1 only: pictures on port 8898,
  videos on 8899, never on the chat model's port or behind the HTTPS front. They check the chat model's API key.
  - **Engines:** on the DGX Spark, vLLM-Omni v0.34.0 in a container (`swapper-media-images`, `swapper-media-videos`),
    with the weights in the Hugging Face cache; its 14.5 GB image is shared by every card. On the Strix Halo, Linux
    and the Windows edition, stable-diffusion.cpp's `sd-server` (release `master-1204-682da3a`, Vulkan), which the
    Provisioning tab installs and checks against its SHA-256. It runs as a sandboxed systemd unit on Linux, as
    llama.cpp does, and as a background process on Windows. Its Linux build is made on Ubuntu 26.04 and needs a C
    library that new; the install says so when that's what stops it.
  - **Pictures:** Z-Image Turbo (Apache-2.0, the fast one), Qwen-Image 2.1 Turbo (Qwen's newest: makes and edits
    images, but its license allows research and evaluation only) and FLUX.2 [klein] 4B (Apache-2.0) on both boxes;
    FLUX.3 Image Klein (free under US$5M revenue) on the Strix Halo; Qwen-Image-2512 (Apache-2.0) on the Spark.
  - **Video:** Wan 2.2 TI2V-5B (Apache-2.0, the safe choice), LTX-2.5 with its soundtrack (free under US$10M revenue)
    and MiniMax H3 with stereo audio on both boxes; HyperFlow H3 Flash 14B (H3 in 6 steps) and HunyuanVideo 1.5 on the
    Strix Halo. On the Spark, H3 is the full model in FP8: it needs about 110 GiB, so it only runs instead of the chat
    model, and a clip took about 36 minutes in vLLM-Omni's own Spark recipe (on older versions). The Strix Halo gets
    its 4-bit GGUF.
  - **Beside or instead:** a model starts beside the chat model when the memory it needs is free with 4 GiB to spare,
    and on a Strix Halo when the GPU memory left covers it. A model switch pauses it and starts it again afterwards if
    it still fits; a picture or video problem never fails or holds up a switch. **Run instead of the chat model** stops
    the chat model, the NVIDIA voice and the other tab's server first, as a job with steps, a log and **Cancel**, and a
    failed or cancelled start brings the chat model back. Switching back is an ordinary switch. After a reboot, a model
    that ran beside starts again if there's room; one that ran instead doesn't, and the chat model comes back.
  - **Licenses:** MiniMax H3, HyperFlow H3 Flash, HunyuanVideo 1.5 and FLUX.3 ask an admin to accept their license at
    install, and Spark Swapper keeps who did and when. H3 and HyperFlow aren't licensed in the USA, the EU, the UK or
    South Korea without a separate license from MiniMax, HunyuanVideo not in the EU, the UK or South Korea. LTX-2.5's
    files are gated on Hugging Face: accept its terms there and save a token in Settings first.
  - **Try it:** the running model's card takes a prompt and shows the picture with the time it took, or makes the clip
    as a job and plays it. Installing and removing are for admins on the page; app connections can start, stop, run
    instead and generate.
  - **For Vision Server:** `/api/status` has a `media` block (`image` and `video`, shaped like `voice`) with each
    server's address, model and readiness. Vision Server doesn't read it yet: its picture tool still uses the Pictures
    switch (Qwen-Image through ComfyUI), which hasn't changed. The Storage tab counts these downloads as the tabs', and
    removing a model keeps an image or file another one still uses.
  - **None of these models has run on a DGX Spark or a Strix Halo yet.** Every card is marked untested. Files and
    flags follow the engines' own guides and recipes, most memory figures are estimates, and the timings are other
    people's runs or estimates; the Strix Halo's video cards have none yet.
- **Ripple 65B Preview on the DGX Spark and the Strix Halo** (*experimental*): Ricursive Intelligence's dense 65B model
  for coding and agents (Apache-2.0, released 4 November 2026), text only, with tool calls, in AtomicChat's imatrix
  GGUFs at a pinned commit.
  - **On the Spark** it runs on the llama.cpp b12973 CUDA image the Qwen4 card builds. **Options…** picks AD-Q4_K_M
    (the default), AD-Q6_K or Q8_0 and a window of 32K, 128K (the default) or 256K, one chat at a time. A start needs
    58, 74 or 84 GiB free at 128K; 32K takes 6 GiB off and 256K adds 9.
  - **On the Strix Halo**, Linux and the Windows edition, it needs Unsloth's llama.cpp b12966 or newer, as Qwen4 does,
    and offers AD-Q4_K_M, AD-Q5_K_M or AD-Q6_K with the same windows. It all sits in GPU memory: 52, 59 or 68 GiB at
    128K.
  - **DFlash2 drafts**, off by default and experimental: Beinsezii's DFlash2 drafter proposes up to 16 tokens a step
    on the Spark and 8 on the Strix Halo, and llama.cpp checks them, so the answers stay the same. The memory figures
    above count its 4 GiB either way.
  - **What speed to expect:** slow, because a dense model reads all of its weights for every token. About 5 tok/s at
    4-bit and 3 at 8-bit, less as a chat fills the window, and the Strix Halo reads prompts at about 140 tok/s, so a
    full 128K prompt takes about 16 minutes before the first word. These are estimates from other people's runs on
    other builds. Drafts reached 16.9 tok/s on a Spark and 9.6 on a Strix Halo, but in greedy runs; at Ricursive's
    recommended temperature 1.0, which the cards use, they help much less.
  - Both cards pass `--jinja` and Ricursive's sampling (temperature 1.0, top-p 0.95, no top-k). Ripple decides for
    itself whether to think, and llama.cpp's `--reasoning off` doesn't stop it, so the cards don't pass it.
    Ricursive's own Spark launcher (SGLang `spark.py`: NVFP4 and DFlash2, about 19.5 tok/s, up to 131K) is faster,
    but it runs outside Docker and isn't packaged here.
  - Not yet run on either box with Spark Swapper.
- **What a model holds, and how fast it can go.** Every chat card now carries figures for its weights, KV cache per
  token, per-chat state, vision projector and drafter, and for how many bytes a token reads.
  - **On the Models tab:** a strip on each card shows what the model needs against the box's memory, part by part,
    with the numbers in Details, and **Options…** shows what each window or build adds. The footer's memory meter is
    stacked: the chat model, the voice, pictures, the Images and Video servers, everything else, and what's free.
  - **Speed, in Details:** the box's memory bandwidth (DGX Spark 273 GB/s peak, about 220 in practice; Strix Halo 256
    and about 210), the fastest the model can decode with it, how that falls as a chat fills the window, what drafts
    add, and what Spark Swapper measured. The Windows edition counts 195 GB/s, because Windows decodes about 7–9%
    slower on the same box; on a PC that isn't a Strix Halo the figures are still a Strix Halo's, and it says so.
    `"bandwidth_gbs"` in the site config sets your box's peak.
  - It's all estimates, worked out from file sizes, model configs and the bandwidth, and labelled so; the measured
    speed is the one to trust. On Windows the meter is rough: memory set aside for the GPU (Variable Graphics Memory)
    counts as available.
  - Measured speeds are kept per build now, so a figure measured with one quantization isn't shown for another.
    Figures measured before this update still show.
- **Two new voices on the Voice tab, and downloaded recognizers on Windows.**
  - **NVIDIA Magpie TTS Zeroshot** (DGX Spark): NVIDIA's zero-shot Magpie model with its two built-in voices, a
    woman's and a man's. It runs from Magpie Multilingual's container image (`swapper-voice-magpie-zeroshot` on
    127.0.0.1:8896, with its own model cache), so with one installed the other downloads only its model, and it holds
    about 18 GiB. NVIDIA grants access to the model on request (*Apply for access* on its NGC page); until then its
    first start fails and Vision keeps speaking with Kokoro. English only for now: Vision Server tells a voice's
    language from its name, and these names carry none.
  - **Parakeet TDT 0.6B Ultra** (both platforms): Moondream's further training of Parakeet v3, in sherpa-onnx's int8
    export. It hears the same 25 languages and does better than v3 at German, French and Spanish on FLEURS. For
    English, v2 stays the better ear (6.48% word error rate against 8.51%), and this export predates sherpa-onnx's
    int8 fix (k2-fsa/sherpa-onnx#4179), which was worth about 2 points.
  - **One NVIDIA voice at a time:** choosing Zeroshot while Magpie Multilingual runs, or the other way round, stops the
    running one first (two loading at once could run the box out of memory), counts the memory it gives back, and
    starts it again if the new one won't start. Removing one of the two keeps the container image while the other
    still uses it.
  - **The Windows edition offers Parakeet v3 and Ultra.** Their four files are downloaded at the pinned commit as plain
    files into `%LOCALAPPDATA%\Spark Swapper\runtime\models\<owner>\<name>`, because the Hugging Face cache links its
    files and Windows refuses links without Developer Mode, and Vision Server is given that folder. Linux keeps the
    Hugging Face cache, and NVIDIA's speech NIMs stay Linux-only.
  - Neither new voice has run yet: not Zeroshot on a Spark, not Ultra in Vision Server.
- **A fresh look, "Evergreen", and a choice of themes.** New colours throughout, with every text colour readable to
  WCAG AA in light and dark mode, and the brand mark recoloured to match, the Windows edition's icon included. The
  amber is gone: loading and work in progress are blue, a warning is a clear yellow and something down a true red,
  and the health dots also say it by shape. **Theme**, in the footer and on the Settings tab, picks Evergreen (light
  or dark with the system), Evergreen light, Evergreen dark, or one of four dark terminal themes: Phosphor, Neon, Mono
  and Ice, in a monospace font with square corners, faint scanlines and a cursor that blinks for a few seconds and
  then holds still (it doesn't blink when the system asks for reduced motion). Every theme keeps WCAG AA, and each
  browser remembers its own. The header fits all nine tabs (Models, Images, Video, Voice, Storage, Connect,
  Provisioning, Users, Settings) on a 1280-pixel screen and still works on a phone. The Connect tab's Vision guide no
  longer stops with "v is not defined", and a few small page defects are fixed.
- **A light Christmas touch from 1 December to 6 January:** a little snow behind the cards, a sprig of holly on the
  logo and a thin candy-cane ribbon, in every theme. **Snow** turns it off and is remembered per browser. The snow is
  also off when the system asks for reduced motion, in forced-colours mode and in print, and the festive colours never
  stand for a status.
- **The page says which version it runs and when it came out:** "Version 2026.12.8 · Released 8 December 2026" in the
  footer, on the Settings tab and on the sign-in screen.
- **Releases are named by the day they ship.** This one is 2026.12.8; a second release the same day would be
  2026.12.8.1. Copies on 2.8.0 or older see it as newer and update as usual.
  - Windows Installer versions stop at 255.255.65535, so the MSI's own version is 26.12.800, which is what *Installed
    apps* shows; the file name keeps 2026.12.8. It replaces the 2.8.0 MSI like any update.
  - The release workflow checks that the version is a real date and newer than the latest release, smoke-tests the
    MSI fresh and as an update over the latest release's, and marks the release as the latest.
- **Windows edition fixes from its first run on a PC:**
  - A switch no longer has an OpenClaw step that only said OpenClaw isn't installed: there's no OpenClaw on Windows.
  - A PC that isn't a Strix Halo is named after its AMD graphics card ("AMD Radeon RX 6800 XT"), or "Windows PC"
    without one, on the page, in the connection code and in the log. The platform stays `amd-strix-halo`, which picks
    the catalog.
  - The check after a switch asks llama-server itself (http://127.0.0.1:8888/v1) instead of an nginx front that
    isn't there, so switches no longer end with a warning.
  - The page's files go out with fixed types instead of ones the Windows registry can change: a wrong type for the
    page's script, together with `nosniff`, left the page blank.
  - Saving the switch's state no longer fails with "Access is denied" (WinError 5) when the page's status read, or a
    virus scan, has the file open at that moment: Windows can't replace an open file, so the save tries again for up
    to two seconds.
- **llama.cpp's real window.** The page, the Connect tab and connection codes now show the window llama-server
  serves (its `n_ctx`, never the model's training length) instead of the card's setting, on every box. Choosing a
  window restarts a llama.cpp model that still serves another (on Windows llama-server outlives an update), and a
  restart checks the window it came back with. vLLM, SGLang and TabbyAPI are read as before.
- **Qwen3.8 Flash Next installs on the Strix Halo again.** Unsloth re-sharded its GGUF repo on 4 November, so the
  card's files were gone from `main` and a fresh install stopped with "has no file … any more". The card now pins
  commit `766911a6`, which still has them; boxes that have the files keep them.
- **Drafts only where llama.cpp has them.** On the Strix Halo, Linux and Windows, a card's drafts are passed only
  when `llama-server --help` lists the kind the card uses (`draft-dflash2` for Ripple, `draft-mtp` for the others);
  otherwise the model runs without them and the log names what's missing. Updating llama.cpp asks again.
- **A request's length is a number of bytes, or it isn't read.** A `Content-Length` of `-1` (or anything but digits)
  had the page server read until the client hung up, past the 64 KB limit on a request body, and before anyone signed
  in. Such a request now has an empty body, and `POST /api/media/generate` answers 400.
- **The demo** (`SWAPPER_DEMO=1`) of the Windows edition shows the Strix Halo's catalog, the only one that edition
  runs, instead of an empty Spark list; `SWAPPER_DEMO_PLATFORM` still picks either. Both Ripple cards show as not
  downloaded, and a picture model runs and makes placeholder pictures. The demo's memory now follows what it runs,
  so its memory bar adds up like a box's.
- **For apps:** `/api/status` adds `media`, `bandwidth` and `memory_use`, and each model `memory` and `speed`;
  `/api/session` adds `released` (`"2026-12-08"`, or null for a version that isn't a date) and `platform_short`, and
  `/api/updates` adds `released`. New routes: `GET /api/media`, `POST /api/media/start`, `/stop`, `/instead` and
  `/generate`, `GET /api/media/jobs/<id>` and its `/content`, and, admin only, `POST /api/media/install` and `/remove`.
  Nothing was removed or renamed.
- **Not yet run on real hardware:** every picture and video model, on a Spark or a Strix Halo; Ripple 65B on either
  box; Magpie TTS Zeroshot; Parakeet Ultra in Vision Server; and Qwen4 35B-A3B on the Windows edition (the edition
  itself has so far run only on a Radeon RX 6800 XT, not on a Strix Halo). Speeds are estimates unless a card names a
  measurement: all of Ripple's, Qwen4's on the Windows edition, most picture and video timings, and every ceiling and
  curve in the new speed view.

## 2.8.0

- **Spark Swapper for Windows: an MSI for AMD Strix Halo PCs.** `SparkSwapper-2.8.0-win-x64.msi` installs the
  same app for one Windows account, with no administrator rights, and brings its own Python (python.org's 3.15.2
  embeddable). When the install finishes it starts and opens http://127.0.0.1:8999; after that it starts at
  sign-in. The README's *Windows edition* section has the steps.
  - **What it shows:** the Strix Halo's llama.cpp cards (Qwen4 35B-A3B, Qwen3.8 27B, Qwen3.8 Flash Next) and GGUFs
    added from Hugging Face. Docker, vLLM and SGLang cards and the NVIDIA voices stay Linux-only.
  - **Provisioning** checks the AMD graphics driver's Vulkan, installs Unsloth's llama.cpp for Windows (Vulkan, MTP
    drafts, checked against its SHA-256) and shows how much memory the GPU may use, with where to raise Variable
    Graphics Memory in AMD Software.
  - **Serving:** `llama-server.exe` runs in the background at http://127.0.0.1:8888/v1 with its own `sk-local-…` key.
    **Stop it** on the dashboard stops it; quitting or updating Spark Swapper leaves it serving, and the next start
    picks it up again.
  - **Updates** come as the release's MSI, checked against `SHA256SUMS` (and a signature once a copy ships
    `release-signers`) and installed quietly; the page is back within seconds and models keep serving.
  - **Uninstalling** stops the models it started and removes the program. Settings and models stay in
    `%LOCALAPPDATA%\Spark Swapper`.
  - Tested on Windows 11 with a Radeon RX 6800 XT: the install, llama.cpp b12966 over Vulkan, a GGUF from Hugging
    Face (Qwen3 0.6B, 284 tok/s), an update from 2.7.0 with the model serving, and the uninstall. Not yet run on a
    Strix Halo.
- **Qwen4 35B-A3B on the Strix Halo: choose the quantization, the window and MTP drafts**, on Linux and Windows,
  as on the Spark's card. **Options…** offers `UD-Q4_K_XL`, `UD-Q5_K_M` (the default, as before), `UD-Q6_K` and
  `UD-Q8_K_XL`, windows of 128K, 256K, 512K or 1M, and MTP drafts on or off. A larger window raises the GPU memory
  the card asks for. The speeds stay estimates until Spark Swapper measures your box.
- Releases carry the MSI as well, built and smoke-tested (install, start, update in place, uninstall) on a Windows
  runner, and `SHA256SUMS` covers both packages. `deploy/sign-release.sh` signs both.

## 2.7.0

- **A new card: Qwen4 35B-A3B NVFP4 on vLLM with MTP drafts**, the setup tonyd2wild's DGX Spark runs call the best
  all-round.
  - **What it runs:** RadixArk's NVFP4 checkpoint (the SGLang card's 46.9 GB download, so with that card installed
    only the image is fetched) on `vllm/vllm-openai:qwen4`, the image vLLM's own Qwen4 recipe points to. The
    install pins it by digest and tags it `swapper/vllm-qwen4:f247de7`, adding nothing. Qwen4's MTP head drafts one
    token a step, the KV cache is FP8 and the n-gram table is read from the disk, which leaves room for ~3.5M
    tokens of cache at 62% of the memory.
  - **Options…** chooses a window of 128K, 256K or 512K (eight chats at once) and turns MTP drafts on or off.
  - **What speed to expect:** on a Spark it measured 48.1 tok/s alone, 140.9 across four and a ~9.6K-token prompt
    in 1.79 s: about 2% behind SGLang with DFlash2 for one chat, ahead with several, and ready in about 2 minutes
    instead of 9–13.
  - Experimental, and not yet run on a box with Spark Swapper. Neither NVFP4 card's accuracy has been measured.
- The Qwen4 cards now sit llama.cpp, vLLM, SGLang in that order, and their notes point to each other.

## 2.6.0

- **Qwen4 35B-A3B on the DGX Spark: choose the quantization, the window and the drafts.** **Options…** on the card
  now offers:
  - **Four quantizations** of Unsloth's GGUFs: `UD-Q4_K_XL` (36 GB, the fastest: 75–81 tok/s with MTP in Unsloth's
    RTX Spark runs), `UD-Q5_K_M` (42 GB, the default, as before), `UD-Q6_K` (51 GB) and `UD-Q8_K_XL` (62 GB, the
    closest to the original). Each is its own download. On a card with nothing installed, choose one and press
    Install. Once one is installed, another is installed from Options… while the model keeps serving, then chosen.
    The others stay on the disk, and `UD-Q6_K` and `UD-Q8_K_XL` share their 22 GB engram.
  - **Windows of 128K, 256K, 512K or the native 1M.** Four chats share the KV cache, and the free memory a start
    needs grows with the window.
  - **MTP drafts** on or off.
- **A new card: Qwen4 35B-A3B NVFP4 on SGLang with DFlash2 drafts**, the setup behind SGLang's DGX Spark figures.
  - **What it runs:** RadixArk's NVFP4 checkpoint (46.9 GB) with RadixArk's DFlash2 block drafter, at 256K, 128K or
    512K and eight chats at once. Options… turns DFlash2 off in favour of Qwen4's own MTP head.
  - **Why it builds its own image:** DFlash2 needs a hidden-state capture that is only in SGLang's open Qwen4 pull
    request (sgl-project/sglang#55182). The install builds `swapper/sglang-qwen4:pr55182-b69214f`: SGLang's
    published Qwen4 image, pinned by digest, with that pull request's Python at commit `b69214f` laid over it and
    checked against its SHA-256. Nothing is compiled.
  - **What speed to expect:** on a Spark this setup measured 49.1 tok/s alone and 115.6 across four on ordinary
    prompts. SGLang's 104.1 tok/s goes with prompts the drafter predicts about twice as well (4.35 tokens accepted a
    step on its card's benchmarks, against 2.09).
  - Experimental, and not yet run on a box with Spark Swapper.
- **Fresh installs of the Qwen4 card work again.** Unsloth rewrote the GGUF repo's history, so the commit 2.4.0
  pinned (`a1d33fca`) is gone from Hugging Face and the download stopped at "Hugging Face has no model … at
  a1d33fca…". The card pins `85a51187` now, which holds the same files. A box that already downloaded `UD-Q5_K_M`
  has those files linked into the new commit when Spark Swapper starts, so nothing is downloaded again and the model
  keeps starting. The Strix Halo card pins the same commit; its files are kept by name, so nothing changes there.
- A quantization no longer counts as installed because another one of the same commit is: they share the vision
  projector, which alone used to satisfy the check.
- For catalog authors: a `docker` card's command line can have `{{ARGS:name}}` places, filled by the chosen build,
  window and switches (`arg_slots`, `args`, `on_args`/`off_args`). A card can offer builds to choose between
  (`own_build`, and `variants` marked `choosable`), and an `hf_snapshot` step can name `carry_from` commits.
  `/api/settings` takes `build`, and each card in `/api/status` lists its `builds`.

## 2.5.0

- **A Voice tab: choose what Vision Server speaks and hears with.** Until now its voice was fixed: Kokoro v1.0
  speaking (53 voices, 9 languages) and NVIDIA Parakeet TDT 0.6B v2 listening (English), both on the CPU inside
  Vision Server. The tab lists, for each role, what this box can use, installs and removes the NVIDIA ones, and
  switches between them. Vision Server (Sparkia) follows the choice when it's connected to this Spark Swapper and
  uses its own built-in models whenever a choice isn't ready, so a conversation never goes silent. Vision for Android
  needs no update: the phone still gets 24 kHz audio and the voice list from the server.
  - **NVIDIA Magpie TTS Multilingual** (DGX Spark): NVIDIA's speech NIM, which sounds more natural than Kokoro,
    speaks 12 languages and has voices with emotions (calm, happy, sad, angry, fearful). It runs on the GPU in its
    own container (`swapper-voice-magpie`, `nvcr.io/nim/nvidia/magpie-tts-multilingual:1.11.0`), with its HTTP API
    on 127.0.0.1:8897 only. It holds about 18 GiB while it's on, which fits beside Qwen4 35B-A3B and the other
    llama.cpp models with room to spare. A model switch pauses it while the new model loads and starts it again when
    there's room; it stays paused (and Vision speaks with Kokoro) next to a model that leaves too little. After a
    reboot it starts once the model is up, never at the same time. Installing
    it needs a free **NGC API key** (Settings ▸ NVIDIA NGC). The first start downloads the model (the whole install
    takes 20–45 minutes). NVIDIA watermarks every clip it makes (Perth), and that can't be turned off.
  - **NVIDIA Parakeet TDT 0.6B v3** (both platforms): the same recognizer as v2, now hearing 25 European languages.
    It's sherpa-onnx's int8 export (about 1 GB), downloaded into the Hugging Face cache, and Vision Server loads it on
    the CPU just as it loads v2.
- **`/api/status` has a `voice` block** (`speak` and `hear`: the chosen model's `key`, `kind`, `ready`, `state`,
  and its `url` or `folder`), which Vision Server reads. There are new routes too: `GET /api/voice`,
  `POST /api/voice {role, key}`, `POST /api/voice/install {key}`, and, admin only, `POST /api/voice/remove {key}`
  and `GET`/`POST /api/ngc/token`. App connections can't remove a voice model or see the key.
- Signing in to nvcr.io uses a throwaway docker config that's deleted after the pull, so the NGC key isn't left in
  root's `~/.docker`. The Storage tab treats the voice models' downloads as theirs rather than as leftovers.

## 2.4.1

- **Strix Halo: Qwen3.8 27B (4-bit and 8-bit), Qwen3.8 Flash Next and GGUF models added from Hugging Face start on
  the llama.cpp Spark Swapper installs.** Their cards passed `--no-mmap`, which llama.cpp replaced with `--load-mode`
  in b10875 (September 2026). Every Unsloth build the Provisioning tab installs is newer than that, and `llama-server`
  exits on an argument it doesn't know, so these models stopped at `error: invalid argument: --no-mmap`. The cards now
  pass `--load-mode none`, which does the same thing (the weights are read into memory, not memory-mapped). A model
  added from Hugging Face before this update has the flag rewritten when it starts, and so do `--mmap`, `--mlock` and
  `--direct-io` in a local override.
- **Qwen4 35B-A3B on Strix Halo runs on Unsloth's llama.cpp b12966-mix-e49c75f** (published 4 December 2026). That
  build merges Qwen4 support (ggml-org/llama.cpp#33626) into b12966, so the card no longer asks for b12969 and turns
  it away. Update llama.cpp on the Provisioning tab to get it.

## 2.4.0

- **Qwen4 35B-A3B** (Qwen, released 3 December 2026): a 35B mixture of experts with 3B active, a 1M native window,
  images in, thinking and tool calling, in Unsloth's `UD-Q5_K_M` GGUF (27 GB of weights plus a 15 GB engram). Marked
  experimental until it has run on more boxes.
  - **DGX Spark:** the first llama.cpp card on the Spark. Qwen4 needs llama.cpp b12969 or newer, which no Spark engine
    image has yet, so the install builds a small image (`swapper/llama-cpp-cuda:b12973`) from llama.cpp's own arm64
    CUDA 13.5 release, which has kernels for the GB10 (`sm_121a`). Both downloads are checked against the SHA-256 the
    release publishes, and nothing is compiled. The card serves 256K, four chats at once, with the built-in MTP head
    drafting (depth 2) and the engram read from the disk as it's needed, as Unsloth's guide runs it. It speaks the
    Anthropic API too. About 65 tok/s is expected (Unsloth's RTX Spark runs of the 4-bit quant); Spark Swapper
    measures it after the first load.
  - **Strix Halo:** a llama.cpp (Vulkan) card at 128K. It needs Unsloth's llama.cpp built on b12969 or newer and says
    so, rather than failing to load, until that build is installed (Provisioning ▸ llama.cpp).
- **One quantization, not the whole repo.** An `hf_snapshot` install step can name `include` patterns, as
  `hf download --include` takes them: Qwen4's card fetches `UD-Q5_K_M/*` and the vision projector (~43 GB) at a pinned
  commit, not the repo's other ~775 GB of quantizations and engram tables. Whether it is installed is judged by the
  same files, and another quantization of the same commit is kept track of alongside.
- llama.cpp cards can name a vision projector (`mmproj_file`) and the oldest llama.cpp build they run on
  (`llamacpp_min_build`).

## 2.3.1

- **Flash Next 512K / 1M installs again.** The INT4-AutoRound checkpoint's author squashed its Hugging Face history
  on 2026-11-01, so the commit the long-context recipe pins (`14642741`) is gone and `prepare.sh` stopped with
  "Revision not found". The install and both long windows now pass `MODEL_REVISION` = `8b145d7f`, the one commit
  left (same 125 files, 121.9 GiB, `qwen4_exp` GPTQ int4 g128).
- **Abliterated at 512K, on the vLLM Flash Next card.** TensorFold can't do it (its v1.2.7 build stops at 256K, and
  the long-context build's INT4 checkpoint can't take the abliteration overlay), but the vLLM recipe serves drowzeys's
  abliterated checkpoint with YaRN at 512K. *Options…* ▸ **Abliterated** on that card (admin only, Hugging Face token
  required): the first start downloads the gated ~99 GiB checkpoint with the recipe's `download.sh`, once. A switch can
  now name a checkpoint of its own to fetch before the start (`fetch`).
- **No engine phones home.** Every model start sets `VLLM_NO_USAGE_STATS=1`, `DO_NOT_TRACK=1`,
  `HF_HUB_DISABLE_TELEMETRY=1` and `TENSORFOLD_NO_UPDATE_CHECK=1`: in docker cards' containers (recreated once), in
  recipe scripts' environment, and into the vLLM Flash recipe's container through its `EXTRA_DOCKER_ARGS`. vLLM's
  anonymous usage reports (stats.vllm.ai) were on for the vLLM Flash Next, Laguna, Inkling and FP4 cards. None of
  the MiaAI-Lab recipes or the TensorFold builds they pin contacts a MiaAI host.

## 2.3.0

- **Qwen3.8 Flash Next on TensorFold v1.2.7.** The card follows its recipe's new build: 58.5 tok/s alone and 230.1
  across five on prose (51.9 / 206.8 on code), first tokens in less than half the time, prefill ≈2,300 tok/s. It reads
  images (data: URLs, up to 50 a request).
- **Longer windows on Flash Next: 512K and 1M.** TensorFold v1.2.7 has no YaRN, so those two windows run the recipe's
  long-context build — TensorFold db281878 with the INT4-AutoRound checkpoint and YaRN ×4, pinned to its
  `zig-int4-ar` branch — from its own checkout and container, under the same model ID. Options… installs it (~160 GB)
  while the serving model keeps serving. A catalog window can now name such a build (`variants`), and git install
  steps can pin a `branch` and `ref`.
- **Model options.** *Options…* on a card sets what the model starts with: its context window and on/off settings
  declared in the catalog (`contexts`, `switches`). A model that isn't serving keeps them for its next start; the
  serving one restarts with them as a job, and comes back as it was if it won't start. Flash Next (TensorFold) offers:
  - **256K or 128K**, or **512K / 1M** on the long-context build. 128K serves two chats and keeps ~28 GiB free, so
    Qwen-Image can draw beside it.
  - **Abliterated** (`ABLIT=1`, drowzeys's Keys house-qsa overlay; safety refusals removed). The overlay is gated: the
    Hugging Face token from Settings goes to the recipe only while this is on, and only an admin signed in to the page
    can turn it on.
  - **Video input** (experimental) and **PDF input**, and **thinking by default** on or off.
  The vLLM Flash Next card's 256K / 512K windows now come from the catalog the same way. OpenClaw is told the window
  a model really serves after a change, not its catalog default.
- **Update recipe…** in the Details of an installed recipe pulls its newest version and prepares it (for Flash Next:
  the v1.2.7 engine image, about an hour, the weights aren't downloaded again). The model keeps serving meanwhile.
- **Clearer pages.** Cards say what each model reads (*Images*, *Images & video*, *Images & PDFs*) instead of
  "Images & video" for every vision model, and show the options set differently from the default; *Now serving*
  says them too. The switch dialog names the window and options a model starts with. The Connect tab has an
  **Images** guide with a ready-to-paste Python and curl example for the model serving, and its Claude Code guide
  lists the models that speak the Anthropic API instead of naming two. Settings ▸ Hugging Face lists what needs a
  token, with a link to each gated repo's terms. The Users tab says who may change options.
- **Cancel a switch.** A switch or restart that is running has a Cancel button: it stops at the next safe point and
  brings back what was serving, as a failed switch does.
- **Measure speed** on the serving card times one reply again without a restart.
- **Users** shows each account's last sign-in.
- The demo, and the API tests with it, now start on Windows and macOS too (the certificate's host name no longer
  needs `os.uname`).
- API: `POST /api/settings {key, context?, switches?}`, `POST /api/swap/cancel`, `POST /api/measure`,
  `POST /api/models/install {key, variant}`; models in `/api/status` carry `contexts`, `switches`,
  `inputs` and `updatable`; `/api/connect` carries the serving model's `inputs`, `anthropic_models` and
  `vision_models`.

## 2.2.1

- **Inkling 2 Mini.** Thinking Machines' looped 26B MoE (3.4B active) in about 20 GB,
  multimodal: it takes images, so OpenClaw uses it as its image model too. It runs on vLLM's
  own Inkling build (arm64 image and checkpoint both pinned) with the vLLM recipe's DGX Spark
  settings: 262K context, reasoning and tool calling, DSpark drafts, half the Spark's memory.
  Installing, switching, the speed check, Storage and Delete all handle it like the other
  vLLM cards. A catalog entry's `template_kwargs` can now name the template's own way to
  switch thinking off (Inkling uses `reasoning_effort`, not `enable_thinking`).

## 2.2.0

- **Pictures & context** (Models tab). Qwen3.8 Flash Next's recipe can serve **256K** — its native window, with a
  smaller KV pool that leaves ~11 GiB more free, room for Qwen-Image next to it — or **512K** (YaRN, the recipe's own
  pool, no room for pictures). The window is a per-card choice kept in the state dir (`contexts` in `state.json`) and
  put into the card's env at load (`YARN`, `MAX_MODEL_LEN` / `YARN_MAX_MODEL_LEN`, `HOST_RESERVE_GIB`); the site config
  isn't touched. Changing it on the serving model restarts it as a job like a switch — steps, a log, and the old
  window back if the new one won't start; switching to 512K turns pictures off first.
- **Pictures on/off.** A switch for Qwen-Image (ComfyUI as the box user's `qwen-image.service`, started on demand by
  `~/.local/bin/qwen-image`): off writes `~/qwen-image/enabled.json` and stops ComfyUI at once, so its memory goes back
  to the model; on is refused while the model serves 512K. The panel shows each check (installed, switched on, the
  window, memory free against the 22 GiB a picture needs to start, ComfyUI loaded) and the last picture.
- **Activity and logs.** `activity.log` in the state dir records switches, context changes and the pictures switch;
  the panel shows it with the end of `qwen-image.service`'s journal.
- API (sessions and app tokens): `GET /api/pictures` (status, checks, `log`, `activity`), `POST /api/pictures
  {enabled}`, `POST /api/context {key, tokens}` (202 with a job when the model restarts; 200 when it isn't serving —
  saved for its next switch — or already serves that window), `GET /api/activity`. `GET /api/status` carries
  `pictures`, and each Flash Next model its `contexts`.
- `deploy/pictures/` keeps the box's picture setup: the `qwen-image` command, its units and the ComfyUI node that loads
  a GGUF text encoder for Qwen-Image 2.1.

## 2.1.2

- **Add from Hugging Face through an app connection.** An admin's app connection (the connection code Vision Server
  takes) may check a Hugging Face model and add it (`/api/hf/inspect`, `/api/hf/add`), so models can be added from
  Vision's Models page. It adds them with the recipe's own launch settings only: extra launch arguments and
  `trust_remote_code` stay with the admin signed in to this page, and app connections still can't set the Hugging Face
  token, delete models or touch storage.

## 2.1.1

- **Vision Server.** A box can replace OpenClaw with Vision Server (Vision's agent as a service, with real-time voice and
  the memory and skills brought over from OpenClaw). When OpenClaw's gateway unit is disabled — or `"enabled": false` is
  set in the site config's `"openclaw"` section — switching models no longer repoints OpenClaw or restarts its gateway
  (which started it again), and neither does a rollback; Vision Server follows the serving model by itself. The footer
  shows Vision Server's health (`"vision_port"`, default 8443) with a link to it, in place of the gateway's.
- **The site config can't be emptied by an install any more.** `deploy/install.sh` rendered
  `/etc/spark-swapper/models.json` with `sed`, which fails on the slashes in OpenClaw's path *after* the shell has
  truncated the file; the service then exited on every start. It is rendered with Python now, and a config an older
  install kept next to the app is carried over.

## 2.1.0

- **New recipes.** *Nemotron 3.5 Bolt* (NVIDIA's 74B-A9B in 23 GB on TensorFold's Zig engine,
  16 streams, images and video) and *Laguna S 2.1* (Poolside's 118B coding model on vLLM 0.25.1
  with DFlash drafts) join the DGX Spark models, from MiaAI-Lab's recipes. Two Hugging Face
  models can be installed and switched to with one button as well: *Qwen3.8 Flash Next on
  NVIDIA's FP4 checkpoint with vLLM* (the community b12x Spark image, sharing the checkpoint the
  TensorFold recipe already downloads) and *Ornith 1.5 122B* (EXL3 4-bit, ExLlamaV3 + TabbyAPI,
  built on the box — experimental).
- **Qwen3.8 Flash Next (TensorFold) is brought up to date** with its recipe: NVIDIA's FP4
  checkpoint on the new Zig engine (about 49.8 tok/s alone, 198 across 5, prefill ≈2,400 tok/s;
  it needs ~108 GiB free to start and ~160 GB of disk). The memory and disk figures, speeds and
  install notes in the catalog say so.
- **Add from Hugging Face.** Paste a model link on the Models tab (admin): Spark Swapper checks
  the repo, says whether the box can run it and how, downloads it into the shared Hugging Face
  cache (resumable, SHA-256 checked, the token never sent to the CDN) and creates a card.
  Safetensors repos run on vLLM, EXL3 on ExLlamaV3/TabbyAPI (DGX Spark), GGUF on llama.cpp
  (Strix Halo). A Hugging Face token for gated models goes on the Settings tab.
- **Storage tab.** Disk usage with the models' share, what each model takes (weights, engine
  image, recipe, caches), what deleting it really frees (weights and images that two models share
  are counted once and kept for the one that remains), and a list of leftovers nothing accounts
  for — old checkpoints, unused images, docker's build cache. Cards show their size on disk and
  the footer a disk meter.
- **Delete models.** Delete… on a model card or the Storage tab removes its container, weights,
  images, recipe, caches, measured speed and OpenClaw provider entry, after showing the plan.
  It refuses the model that is serving and removes nothing outside the box user's home, the
  Hugging Face cache and the Swapper's download folder.
- New model kind `docker` (a container made from the catalog entry's `docker_run`), install steps
  `hf_snapshot`, `docker_build` and `mkdirs`, shared `snippets`/`builds`/`profiles` in the
  catalog. The speed check no longer sends `chat_template_kwargs` to servers that reject it.

## 2.0.1

- **Connect Vision.** The Mac and Windows apps that connect with a connection code are
  now called Vision, and the Connect tab, its setup guide and the default name of a new
  app connection say so. Vision was previously called DSH: the section notes this for
  anyone whose app still says *Connect DSH*, app connections made under that name keep
  working, and links to the old `#dsh` section open the new one.
- An update also replaces an HTTPS front written by Vision for Windows's own Spark guide
  (as it already did for fronts that app wrote under its old name), so the front checks
  the API key.

## 2.0.0

- **AMD Strix Halo support.** Spark Swapper now runs on a Ryzen AI Max+ 395 box with
  128 GB as well as on a DGX Spark, and offers the models that fit each one. On a
  Strix Halo it installs Mesa's Vulkan driver, Unsloth's llama.cpp build (checksum-
  verified, with MTP drafts), and can raise the GPU memory limit; models run as
  systemd units with OpenClaw, the HTTPS front and model switching working as on
  the Spark.
- **New models.** Qwen3.8 27B and Qwen3.8 Flash Next on TensorFold, and Nemotron 3.5
  Lightning on a DGX Spark; Qwen3.8 27B (4-bit and 8-bit) and Qwen3.8 Flash Next on a
  Strix Halo. Every model card shows its context window and published speed, plus
  the speed measured on your box after each switch. Models install from their card.
- **Automatic updates.** Every Sunday the Swapper checks GitHub for a new release and
  installs it (checksum-verified, with automatic rollback if the new version doesn't
  start). Turn it off on the new Settings tab or with `SWAPPER_AUTO_UPDATE=0`.
- **Connect tab.** The API address, key and model with a test button; copy-paste setup
  for curl, Python, JavaScript, Continue, Cline / Roo / Kilo, Aider, OpenCode, Qwen
  Code, Claude Code and OpenClaw; certificate trust steps.
- **Connection codes for Vision.** Vision for Mac and Windows connect with one pasted code:
  API address and key, certificate fingerprint, and an app token for switching models.
  App connections can be revoked.
- **The HTTPS front checks the API key.** Provisioning ▸ HTTPS front now installs and
  configures nginx on :11443 itself, refusing requests without the key — needed for
  model servers that have no key of their own.
- The model catalog ships with the app (`catalog.json`), so updates bring new models
  to existing boxes; local overrides in `/etc/spark-swapper/models.json` still win, and
  boxes set up with 1.x pick up the new model titles instead of showing duplicates.
- Security: fresh installs get their own API key; models without a key of their own
  won't start behind a front that doesn't check it; llama-server runs unprivileged;
  release signatures (`swapper/release-signers`, `deploy/sign-release.sh`) can be
  required for updates; app connections end when their user's password changes;
  provisioning is admin-only; adding a user no longer signs the admin in as them.
