# video-minutes

[中文](README.md) | English

Turn one or more video URLs (Bilibili, YouTube, or any site yt-dlp supports) into **timestamped Chinese minutes**: speech-to-text and visual understanding interleaved chronologically, with embedded keyframes and hover tooltips showing the corresponding transcript, exported as Markdown and a self-contained HTML reading version.

## Features

- **Fully local speech-to-text**: faster-whisper runs offline (model weights downloaded once via an HF mirror).
- **Visual understanding on your own endpoint**: any OpenAI-compatible multimodal model that accepts image input (local vLLM / llama.cpp / LM Studio etc. all work).
- **Page dedup**: adaptive grayscale-difference threshold between adjacent frames; static scenes keep a single page, saving 2-3× tokens.
- **Interleaved images & text with hover tooltips**: keyframe thumbnails and transcript/visual notes are merged on one timeline; hovering an image shows the full transcript sentences within that frame's display interval (title-attribute tooltip in Markdown, right-side tooltip in HTML).
- **Batching with resource gates**: vision concurrency gate, ASR concurrency gate, disk watermark, per-job failure isolation, resumable runs.
- **Honest uncertainty**: anything the model can't read clearly goes into an `unclear` list — no guessing, no fabrication.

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

- Python 3.10-3.12 (newer versions may lack ctranslate2/onnxruntime wheels)
- [ffmpeg](https://ffmpeg.org/) (frame extraction, thumbnails, audio track)
- [yt-dlp](https://github.com/yt-dlp/yt-dlp) (must be on PATH)
- Python packages: `requirements.txt` (faster-whisper, av<15, requests)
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
git clone <repo-url> && cd video-minutes
uv venv --python 3.12 .venv        # or: python3.12 -m venv .venv
uv pip install --python .venv/bin/python -r requirements.txt
cp pipeline.env.example pipeline.env   # then edit per the comments
```

> Windows note: `install.ps1` mirrors `install.sh` but has not been tested on real hardware; if Chinese output errors out, set `PYTHONIOENCODING=utf-8`; the venv Python lives at `.venv\Scripts\python.exe`.

## Configuration

All knobs live in `pipeline.env` (template: `pipeline.env.example`). The common ones:

| Setting | Meaning |
| --- | --- |
| `VM_ENDPOINT` / `VM_MODEL` | Multimodal endpoint URL and model id |
| `VM_FRAME_STEP` / `VM_FRAME_SCALE` | Frame sampling interval (s) and width sent to the model |
| `VM_SEGMENT_SEC` | Seconds of video covered per visual request |
| `VM_ASR_MODEL` / `VM_ASR_BEAM` | Transcription model and beam (1 fast, 5 stable, 2 balanced) |
| `VM_VISION_GATE` / `VM_ASR_GATE` | Endpoint segment-level concurrency / local CPU concurrency |
| `VM_WORK_ROOT` | Output root directory |
| `VM_DEDUP*` | Page dedup switch and thresholds |

## Usage

```bash
# single video
.venv/bin/python run.py "https://www.bilibili.com/video/BVxxxx"

# batch (gated, failure-isolated, resumable)
.venv/bin/python batch.py "<url1>" "<url2>" ...
```

Output layout (`VM_WORK_ROOT`, default `~/video-minutes`):

```
~/video-minutes/
├── <video-title>.md    # final minutes (image links rewritten, renders at top level)
├── <video-title>.html  # self-contained reading version (right-side hover tooltips)
└── <video-title>/      # intermediate files
    ├── video.json / asr.json / frames/ / segments/ / minutes.json ...
```

## Site notes

- **Bilibili**: guests get roughly 480p; higher (premium) quality requires `VM_COOKIES` — export the cookies of your logged-in premium account into it.
- **Xiaohongshu (RED)**: `xhslink.com` short links redirect to a login page; resolve them to a direct `www.xiaohongshu.com/discovery/item/<note-id>?xsec_token=...` URL first. yt-dlp has a dedicated extractor that works without login; RED serves a single muxed format (no separate audio/video streams), and the format selector has a fallback for this.
- **Others**: any site yt-dlp supports should work in principle; quality and formats depend on the source.
- AI-generated subtitles on some platforms may not match the actual video; this pipeline never downloads platform subtitles — transcription always goes through local whisper.

## Disclaimer

Only process content you have the right to access, and comply with each platform's terms of service; the author is not responsible for any misuse.

## License

[MIT](LICENSE)