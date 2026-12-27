# AGENTS.md

Guidance for working in `HTTPArchive/wptagent`, HTTP Archive's fork of the WebPageTest agent.

## Overview & Branches

- Production Ubuntu agents are provisioned by `HTTPArchive/wptagent-install` (`ubuntu2604.sh`), track the `haprod` branch (currently aligned with `main`), and run `python3 wptagent.py -vvvv --beanstalk ... --exit 60 --alive /tmp/wptagent`.
- Jobs are submitted to Beanstalk by `HTTPArchive/crawl` (`crawl.py`, `Desktop.json`, `Mobile.json`). Canonical crawl job profiles live in `HTTPArchive/profiles/{Desktop,Mobile}.json` and are applied automatically when a job sets `"httparchive_profile": "desktop"|"mobile"` (incoming job keys override profile defaults).
- `.github/workflows/wptagent_test.yml` still triggers on upstream `master` and `patch-2`, so do not assume CI runs on `haprod`/`main` pushes.

## Key Paths

- `wptagent.py` — CLI entry point, `WPTAgent` lifecycle, browser discovery, startup checks, `HTTPARCHIVE_PROFILES`, and `build_httparchive_job()`.
- `internal/webpagetest.py` — Job normalization (`process_job_json`), task/script setup, local artifact saving (`--testoutdir`), result upload, and loading local custom metrics from `custom/metrics/*.js`.
- `internal/chrome_desktop.py`, `internal/desktop_browser.py` — Desktop Chrome launch flags, `netlog.fifo` streaming, browser lifecycle, display video capture, and `/etc/hosts` handling.
- `internal/devtools_browser.py`, `internal/devtools.py` — CDP connection, tracing, UA/mobile/CPU overrides, `wappalyzer_detect()` / `wappalyzer_script()`, `run_lighthouse_test()`, and `custom/inject/*.js` injection.
- `internal/process_test.py` — Post-processing, HAR generation, local HTTP Archive JSON export (`save_httparchive_data`), and BigQuery Storage Write upload (`upload_bigquery`). Despite the `_test.py` suffix, this is production code, not a test file.
- `internal/traffic_shaping.py` — Shapers (`NoShaper`, `ChromeShaper`, `NetEm`, `MacDummynet`, `WinShaper`, `RemoteDummynet`).
- `internal/optimization_checks.py` — Page/resource optimization and image/font/CDN/WASM checks.
- `internal/support/Wappalyzer/` — Agent harness `script.js` plus synced `wappalyzer.js`, `categories.json`, and `technologies/*.json`. `.github/workflows/update.yml` runs `./update_wappalyzer.sh` monthly to overwrite `wappalyzer.js`, `*.json`, and `technologies/*.json` from `HTTPArchive/wappalyzer`; only `script.js` is owned here.
- `internal/support/FEATURES/` — Chrome feature names (updated monthly via `internal/support/FEATURES/update.py`).
- `HTTPArchive/` — HAR-to-BigQuery row transforms (`httparchive.py`, `transformation.py`, `utils.py`, `constants.py`).
- `HTTPArchive/profiles/` — Canonical crawl job profiles (`Desktop.json`, `Mobile.json`) and loader (`load_profile`, `apply_profile`).
- `schema/` — BigQuery JSON schemas and `.proto` / `*_pb2.py` definitions (rebuild with `cd schema && ./build.sh` after editing `.proto` files).
- `ws4py/` — Vendored WebSocket client (exclude from linting/formatting).
- `custom/` (gitignored, absent by default) — Optional `custom/metrics/*.js` and `custom/inject/*.js` copied from `HTTPArchive/custom-metrics` (`dist/` and `inject-dist/`) in production.

## Python Environment (`.venv`)

Always use a local virtualenv at `.venv` in the repository root (`/.venv` is gitignored). Do not install packages into system or Homebrew Python (PEP 668 `externally-managed-environment`; never pass `--break-system-packages`).

Create or refresh `.venv` from the repo root:

```bash
python3 -m venv .venv
.venv/bin/pip install dnspython pillow psutil requests tornado python-dateutil ujson fonttools
```

- **Required for headless `--httparchive` runs:** `dnspython`, `pillow`, `psutil`, `requests`, `tornado`, `python-dateutil`. (`python-dateutil` is required by `HTTPArchive/utils.py`; `PyObjC`/`AppKit` and `selenium` are not needed for headless Chrome.)
- **Recommended locally:** `ujson` (prevents `wptagent.py`'s import-time `pip install ujson` inside a venv) and `fonttools` (prevents a caught `ModuleNotFoundError` in `optimization_checks.py`'s font check, and is required by `internal/font_metadata_test.py`).
- **System dependencies:** Chrome, ImageMagick (`magick`/`convert`), and `ffmpeg` (with AV1 decoding for the default local CLI `--screenrecording` mode; not required when using `--headless --noscreenrecording`). `lighthouse` CLI (`npm i -g lighthouse`) is optional locally (skipped automatically when absent in local CLI mode). `exiftool` is optional for extra image metadata.
- **Full dependency lists:** `.github/workflows/requirements.txt` and `wptagent-install/ubuntu2604.sh` (adds GCP/BigQuery, `greenstalk`, `selenium`, `pytest`, `pylint`, `black`, etc.).

Run commands with `.venv/bin/python ...` (or `source .venv/bin/activate` first).

## Local CLI Testing

Passing `--testurl` or `--testspec` without `--server`, `--pubsub`, or `--beanstalk` enables **local CLI mode** (`options.local_cli = True`):

- **Defaults:** `--shaper chrome` (DevTools throttling with `SocketLayerNetworkThrottling` enabled on Chrome 160+; or `--shaper none` when `--nothrottle` is passed), `--screenrecording`, `--noidle`, `--healthcheckport 0`, `--browser Chrome` (or `browser` from `--testspec`), and `discard_test_archive=True` when `--testoutdir` is not set.
- **Cloud/queue isolation:** Strips `bq_datastore`, `bq_datastore_failures`, `gcs_test_archive`, `beanstalk_retry_queue`, `beanstalk_completed_queue`, `pubsub_retry_queue`, `pubsub_completed_queue`, `work_server`, `work_servers`, `profile_data`, and `gcs_har_upload.bucket`, so dumped production job JSON can be passed safely via `--testspec`.
- **Host safety:** Skips `block_metadata()`, `sudo` commands (`flush_dns()`, `safaridriver --enable`, `chmod`/`chown` on `~/.config`, `apt`, Chrome managed policy, `/etc/hosts` and `nocoin/hosts.txt`), `xcrun simctl` when the requested browser is already found, and auto-`pip install` in `WPTAgent.requires()`. Terminates only the browser or Lighthouse process group it spawned (never runs global `kill_all` on Chrome, `ffmpeg`, or `node`).

### CLI Flags

- `--headless` — Launch Chrome with `--headless=new` and no display capture (replaces `HeadlessChrome/` with `Chrome/` in the default UA when `uastring` is unset; uses DevTools trace screenshots when `--noscreenrecording` is set).
- `--screenrecording` / `--noscreenrecording` — Use Chrome DevTools `Page.startScreenRecording` (Chrome 153+, AV1 MP4, viewport target) instead of `ffmpeg` display capture or DevTools trace screenshots for desktop Chrome video. Enabled by default in local CLI mode (pass `--noscreenrecording` to opt out). Still uses `ffmpeg` (with AV1 decoding) in `visualmetrics.py` to extract frames; set `"keepvideo": 1` in `--testspec` to retain `{prefix}_video.mp4`.
- `--httparchive [desktop|mobile]` — Emulate an HTTP Archive crawl job using `HTTPArchive/profiles/{Desktop,Mobile}.json` (`desktop` default). Writes `{prefix}_httparchive_{pages,requests,parsed_css}.json` (and enables `--har` when `--testoutdir` is set without `--noarchive`) locally without uploading to GCS or BigQuery.
- `--nothrottle` — Strip `bwIn`, `bwOut`, `latency`, `plr`, `shaperLimit`, `throttle_cpu`, `dtShaper`, and `lighthouseThrottle`, and bypass traffic shaping (including Lighthouse's profile).
- `--nolighthouse` — Set `lighthouse: 0` (otherwise skipped with a warning if `lighthouse` is not in `PATH` during local CLI mode).
- `--noarchive` — Enable `discard_test_archive=True` even when `--testoutdir` is passed (matching production behavior: `gzip_level=1`, skip Lighthouse HTML/trace/log, trace timeline, post-processed devtools rewrite, and HAR file write). When combined with `--testoutdir`, saves only `job.json` and any `{prefix}_httparchive_*.json` files. Enabled automatically in local CLI mode when `--testoutdir` is omitted.
- `--testspec <file>` — JSON job definition; when combined with `--httparchive`, overrides fields on top of the emulated profile.
- `--testoutdir <dir>` — Copy all raw result artifacts (`job.json`, `video_*`, `{prefix}_har.json.gz`, `{prefix}_page_data.json.gz`, `{prefix}_httparchive_*.json`, etc.) before `work/` is cleaned up (or only `job.json` and `{prefix}_httparchive_*.json` when `--noarchive` is set).
- `--testout json` — Print `{id, url, success, error, outdir, runs}` as JSON to `stdout`, redirecting Chrome, `visualmetrics.py`, and tracebacks to `stderr` so `stdout` can be piped to `jq`. Specify `--testoutdir` or `--testout`, or results will not be kept.

### Examples

```bash
# Desktop HTTP Archive emulation (headless, default DevTools shaper + screen recording)
.venv/bin/python wptagent.py -vv --headless --httparchive desktop \
  --testurl https://httparchive.org/ \
  --testoutdir ./tmp-out \
  --testout json > ./tmp-out.json

# Mobile HTTP Archive emulation without Lighthouse warning
.venv/bin/python wptagent.py -vv --headless --httparchive mobile --nolighthouse \
  --testurl https://httparchive.org/ \
  --testoutdir ./tmp-out-mobile \
  --testout json > ./tmp-out-mobile.json

# Override an HTTP Archive job with a custom or dumped --testspec
.venv/bin/python wptagent.py -vv --headless --httparchive desktop --nolighthouse \
  --testspec ./my-spec.json \
  --testurl https://example.com/ \
  --testoutdir ./tmp-out-spec
```

### Inspecting Wappalyzer Results

- From `--testout json`: `.runs[0].pageData | {detected, detected_apps, detected_technologies, wappalyzer_failed}` and `.runs[0].httparchive.pages[0].technologies`.
- From `--testoutdir`: `1_httparchive_pages.json` (BigQuery `pages` row shape, including `technologies`) and `1_page_data.json.gz`.
- To test a `HTTPArchive/wappalyzer` PR instead of the bundled definitions, set `"wappalyzerPR": <number>` in `--testspec`.

## Unit Tests & Checks

- **Syntax check:** `.venv/bin/python -m py_compile <modified.py>`
- **Unit tests** (requires `pytest`): `pytest -vv internal/font_metadata_test.py` (`wptagent_test.py` only checks imports and also expects `numpy` and `selenium`).
- **Formatting / linting** (from `.github/workflows/wptagent_test.yml`):
  - `black --include font --check .`
  - `find . -name "*.py" -not -path "./ws4py/*" -not -path "./.venv/*" -exec pylint {} --errors-only \;`

## Gotchas

- **Avoid non-local runs on developer machines:** Running `wptagent.py` without `--testurl`/`--testspec` (or with `--server`, `--pubsub`, or `--beanstalk`) can `killall` your Chrome/`node`/`ffmpeg` processes, overwrite `/etc/hosts`, configure `pfctl`/`netem` traffic shaping via `sudo`, and wait up to 5 minutes for CPU idle.
- **Port 8888:** `MessageServer` binds `127.0.0.1:8888` for desktop runs and must be free.
- **Empty `_custom` / `parsed_css` locally:** Expected unless `custom/metrics/*.js` and `custom/inject/*.js` are populated from `HTTPArchive/custom-metrics`.
- **Disabled GCS uploads:** GCS HAR and test-archive uploads are disabled in this fork (`discard_test_archive` in `internal/webpagetest.py`, `generate_har` in `internal/process_test.py`); `gcs_har_upload.path` is retained solely to derive crawl date and client name.
- **macOS `resource_tracker` warning:** On Python 3.15/macOS, `stderr` includes a leaked-semaphore warning at exit because `wptagent.py` terminates with `os._exit(0)`. This is pre-existing.
- **Legacy Python 2 shims:** Some modules still carry `sys.version_info` guards (`unicode`, `GZIP_TEXT`), though production and local development use Python 3. Match surrounding style and keep diffs minimal.
