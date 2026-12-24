# video-minutes

[中文](README.md) | English

Turn one or more video URLs (Bilibili, YouTube, or any site yt-dlp supports) into **timestamped Chinese minutes**: speech-to-text and visual understanding interleaved chronologically, with embedded keyframes and hover tooltips showing the corresponding transcript, exported as Markdown and a self-contained HTML reading version.

## Features

- **Fully local speech-to-text**: whisper.cpp (GPU-accelerated: Metal/CUDA/Vulkan automatically enabled).
- **Visual understanding via models**: any OpenAI-compatible model service that accepts image input (local vLLM / llama.cpp / LM Studio / online APIs, etc.).
- **Page dedup**: adaptive grayscale-difference threshold between adjacent frames; static scenes keep a single page.
- **Interleaved images & text with hover tooltips**: keyframe thumbnails and transcript/visual notes are merged on one timeline; hovering an image shows the full transcript sentences within that frame's display interval.
- **Batching & resources**: vision concurrency, ASR concurrency, per-job failure isolation, resumable runs.
- **Browser extension**: `extension/` ships a Chrome extension — queue a video from the page you are on, get a notification and open the minutes when it is done.

## Pipeline

```
video URL ─→ fetch (download + metadata) ─→ asr (local transcription)
              │                              │
              └→ frames (sampling + dedup) ──┘
                       │
                       ▼
              vlm (per-segment visual minutes, gated concurrency)
                       │
                       ▼
              report (overview + interleaved md/html)
```

## Requirements

- Python 3.10-3.12
- [ffmpeg](https://ffmpeg.org/): for frame extraction, thumbnails and the audio track.
- [yt-dlp](https://github.com/yt-dlp/yt-dlp): an open-source tool that downloads the video from the source site; the pipeline invokes it as a command line tool.
- [whisper-cli](https://github.com/ggml-org/whisper.cpp): local speech-to-text with GPU acceleration (Metal/CUDA/Vulkan). macOS: `brew install whisper-cpp`; see the project page for Linux/Windows.
- Python packages: `requirements.txt` (runtime needs only numpy; pytest is a dev dependency for `tests/`)
- An OpenAI-compatible multimodal model; image input is required

## Installation

> **Or let an AI agent do it all**: hand your AI coding assistant (Qoder, Claude Code, Cursor, etc.) this repo's URL and say "install this repo and generate minutes for a test video" — it will follow this README to clone, run the install script, configure the endpoint, and do a trial run.

One-shot install (checks system deps → creates venv → installs packages → generates config → smoke test; idempotent, safe to re-run):

```bash
bash install.sh                                      # macOS / Linux (tested)
powershell -ExecutionPolicy Bypass -File install.ps1 # Windows (not verified on real hardware)
```

Manual installation:

```bash
brew install ffmpeg yt-dlp whisper-cpp   # macOS; for Linux see the install commands under Requirements
git clone <repo-url> && cd video-minutes
uv venv --python 3.12 .venv        # or: python3.12 -m venv .venv
uv pip install --python .venv/bin/python -r requirements.txt
cp pipeline.env.example pipeline.env   # then edit per the comments
# Download the whisper model (one-time)
mkdir -p ~/models/whisper.cpp
curl -L -o ~/models/whisper.cpp/ggml-small.bin "https://hf-mirror.com/ggerganov/whisper.cpp/resolve/main/ggml-small.bin"
```

> Windows note: `install.ps1` mirrors `install.sh` but has not been tested on real hardware; if Chinese output errors out, set `PYTHONIOENCODING=utf-8`; the venv Python lives at `.venv\Scripts\python.exe`.

## Configuration

All knobs live in `pipeline.env` (template: `pipeline.env.example`). The common ones:

| Setting | Meaning |
| --- | --- |
| `VM_ENDPOINT` / `VM_MODEL` | Multimodal endpoint URL and model id |
| `VM_FRAME_STEP` / `VM_FRAME_SCALE` | Frame sampling interval (s) and width sent to the model |
| `VM_SEGMENT_SEC` | Seconds of video covered per visual request |
| `VM_ASR_MODEL` / `VM_ASR_BEAM` | Transcription model and beam (1 fast, 5 stable, 2 balanced); `VM_ASR_MODEL_PATH` to specify the GGML model file |
| `VM_ASR_LANG` | Transcription language: `zh` fixed / `auto` auto-detect |
| `VM_REPORT_DIGEST_MAX_CHARS` | Character budget for the overview digest; over-budget material is trimmed per segment (visual items first, then point tails) |
| `VM_VISION_GATE` / `VM_ASR_GATE` | Endpoint segment-level concurrency / local CPU concurrency (gates are per batch process) |
| `VM_WORK_ROOT` | Output root directory |
| `VM_DEDUP*` | Page dedup switch and thresholds |

## Usage

```bash
# single video (thin shell: flags become env vars, batch.py does the orchestration)
.venv/bin/python run.py "https://www.bilibili.com/video/BVxxxx"

# batch (gated, failure-isolated, resumable)
.venv/bin/python batch.py "<url1>" "<url2>" ...
```

run.py convenience flags: `--seg/--step/--asr-model/--asr-beam/--max-height` override the matching settings; `--only N --work <dir>` reruns a single visual segment; `--skip fetch frames asr vlm report` skips stages.

**Resume & retry**: every stage of batch.py checks "file exists and parameters match" — `video.json`, `frames.json`, `asr.json`, `seg_NN.json`, `minutes.md` are skipped when present with matching segment-length/frame-sampling parameters, so a rerun only fills in what is missing. Changing `VM_SEGMENT_SEC` or `VM_FRAME_STEP` makes mismatched segments/frames rerun automatically, and stale tail segments are pruned when the count shrinks. After changing the ASR beam, delete `asr.json` and rerun the whole thing (segment boundaries drift with the beam). The server/extension "retry" has the same semantics: nothing is wiped, missing pieces are refilled; if a job cannot be refilled, delete it (into the trash) and regenerate.

Output layout (`VM_WORK_ROOT`, default `~/video-minutes`) — final output lives inside the video's own directory:

```
~/video-minutes/
└── <video-title>/
    ├── video.json / video.mp4 / audio_16k.wav
    ├── frames/                  # sampled frames + frames.json; thumb/ holds 640px thumbnails
    ├── asr.json / asr_transcript.txt
    ├── segments/                # per-segment visual minutes seg_NN.json (.raw.txt = raw model output)
    ├── vlm_log/                 # per-segment endpoint call records (token ledger)
    └── minutes.md / minutes.html / minutes.json   # final output
```

The HTML and Markdown reference frames and the video by relative paths, so the folder is self-contained.

## Browser extension (optional)

The extension is only a remote control: it detects the video URL, submits the job, shows progress and fires a notification. Downloading, transcription, frame extraction and model calls all still happen in the local pipeline, so **install the dependencies on your machine and run the small local server first**.

```bash
.venv/bin/python3 server.py  # use the venv created by install.sh, defaults to http://127.0.0.1:8790
```

When the server is not running, the popup shows this command directly; the hint disappears once the server is up.

Loading it: open `chrome://extensions`, turn on「Developer mode」, click「Load unpacked」and pick the `extension/` directory of this repo.

Usage:

- Open a video page, click the extension icon (the URL defaults to the current tab, or paste another one) and hit the submit button.
- Right-click any link and pick "Add to video minutes queue" without leaving the page.
- The task list is driven by the minutes that exist on disk: finished minutes are listed as cards, and submitted jobs additionally show five-stage progress (download / frames / transcript / vision / summary), elapsed time and the log tail.
- "Cancel" on a running job: stops the process and marks it canceled — the record and the output directory are kept, so you can then retry (resume) or delete.
- "Delete" on a finished/canceled job or minutes: the directory moves into the trash (`.trash`), from which you can restore or purge.
- Chrome notifies you when a job finishes; clicking the notification opens the minutes HTML in a new tab.
- The collapsible "which AI looks at the frames" section lets you point the vision step at a different model (address + model name, with a button that fetches the list from that address); it only affects jobs submitted afterwards and never touches `pipeline.env`. Leave it collapsed and everything uses the machine's default configuration.

Security: the server listens on `127.0.0.1:8790` by default; when you host it on another machine in your LAN (e.g. a dedicated compute box), set `VM_SERVER_HOST=0.0.0.0` so the extension on other machines can reach it. It has no authentication — reads and writes are confined to the output directory (path traversal is blocked) and it can start pipeline processes on that machine, so **never forward the port to the public internet**.

## Self-check

```bash
# regression tests: synthetic video + mock endpoint, no real model needed, runs in seconds
.venv/bin/python -m pytest tests/ -q

# full pipeline: real video, real model, real download — the final acceptance after pipeline changes
.venv/bin/python run.py "<test video URL>"
```

## Site notes

- **Bilibili**: guests get roughly 480p; higher (premium) quality requires `VM_COOKIES` — export the cookies of your logged-in premium account into it.
- **Xiaohongshu (RED)**: `xhslink.com` short links redirect to a login page; resolve them to a direct `www.xiaohongshu.com/discovery/item/<note-id>?xsec_token=...` URL first. yt-dlp has a dedicated extractor that works without login; RED serves a single muxed format (no separate audio/video streams), and the format selector has a fallback for this.
- **Others**: any site yt-dlp supports should work in principle; quality and formats depend on the source.
- AI-generated subtitles on some platforms may not match the actual video; this pipeline never downloads platform subtitles — transcription always goes through local whisper.cpp (GPU-accelerated).

## Disclaimer

Only process content you have the right to access, and comply with each platform's terms of service; the author is not responsible for any misuse.

## License

[MIT](LICENSE)