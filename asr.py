"""第二步:本地 whisper.cpp 转写,产出带时间戳的语句与词级时间戳。

调用 whisper-cli 命令行(Metal/CUDA/Vulkan GPU 自动启用),解析 JSON 输出。
"""
import json
import os
import shutil
import subprocess
import sys
import time

from common import clock, env, load_env, read_json, sh, write_json


def find_whisper_cli():
    """找 whisper-cli 二进制;返回路径或 None。"""
    for name in ("whisper-cli", "whisper-cpp"):
        path = shutil.which(name)
        if path:
            return path
    return None


def drop_invalid_utf8(raw):
    """丢掉不属于完整合法 UTF-8 序列的字节。

    whisper-cli 在段边界切开多字节字符时会吐出残缺首字节,且仍以 exit 0 结束
    (上游 issue #3980),严格解码会让整条转写失败。
    """
    out = bytearray()
    i = 0
    n = len(raw)
    while i < n:
        b = raw[i]
        if b < 0x80:
            out.append(b)
            i += 1
            continue
        if 0xC2 <= b <= 0xDF:
            size = 2
        elif 0xE0 <= b <= 0xEF:
            size = 3
        elif 0xF0 <= b <= 0xF4:
            size = 4
        else:
            i += 1
            continue
        if i + size > n:
            break
        tail = raw[i + 1:i + size]
        if any(c < 0x80 or c > 0xBF for c in tail):
            i += 1
            continue
        if size == 3:
            if b == 0xE0 and tail[0] < 0xA0:
                i += 1
                continue
            if b == 0xED and tail[0] > 0x9F:
                i += 1
                continue
        elif size == 4:
            if b == 0xF0 and tail[0] < 0x90:
                i += 1
                continue
            if b == 0xF4 and tail[0] > 0x8F:
                i += 1
                continue
        out += raw[i:i + size]
        i += size
    return bytes(out).decode("utf-8")


def model_path():
    """GGML 模型文件路径:VM_ASR_MODEL_PATH 优先,否则按 VM_ASR_MODEL 在 VM_HF_HOME 下找。"""
    explicit = env("VM_ASR_MODEL_PATH")
    if explicit and os.path.isfile(os.path.expanduser(explicit)):
        return os.path.expanduser(explicit)
    name = env("VM_ASR_MODEL", "small")
    home = os.path.expanduser(env("VM_HF_HOME", "~/models"))
    # 常见落点:~/models/whisper.cpp/ggml-<name>.bin 或 ~/models/ggml-<name>.bin
    for cand in (
        os.path.join(home, "whisper.cpp", f"ggml-{name}.bin"),
        os.path.join(home, f"ggml-{name}.bin"),
    ):
        if os.path.isfile(cand):
            return cand
    raise SystemExit(
        f"找不到 whisper GGML 模型 ggml-{name}.bin。\n"
        f"已查: {os.path.join(home, 'whisper.cpp')}/ 和 {home}/\n"
        f"请设置 VM_ASR_MODEL_PATH 指向 .bin 文件,或下载模型到上述目录。"
    )


def main():
    load_env()
    work = sys.argv[1] if len(sys.argv) > 1 else None
    if not work:
        raise SystemExit("用法: asr.py <工作目录>")

    cli = find_whisper_cli()
    if not cli:
        raise SystemExit(
            "找不到 whisper-cli。请先安装:\n"
            "  macOS:  brew install whisper-cpp\n"
            "  Linux:  从源码编译或参考 https://github.com/ggml-org/whisper.cpp\n"
            "  Windows: choco install whisper-cpp 或源码编译"
        )

    meta = read_json(os.path.join(work, "video.json"), {})
    wav = meta.get("audio_path") or os.path.join(work, "audio_16k.wav")
    if not os.path.isfile(wav):
        video = meta.get("video_path")
        if not video or not os.path.isfile(video):
            raise SystemExit(f"找不到音轨 {wav} 也找不到视频 {video}")
        sh(["ffmpeg", "-y", "-loglevel", "error", "-i", video, "-vn", "-ac", "1", "-ar", "16000", wav])
        meta["audio_path"] = wav

    model = model_path()
    beam = int(env("VM_ASR_BEAM", "2"))
    language = env("VM_ASR_LANG", "zh")

    # whisper-cli 输出 JSON(-oj)到 stdout;同时写 txt(-otxt)供人工查阅
    out_prefix = os.path.join(work, "asr_json_out")
    cmd = [
        cli,
        "-m", model,
        "-f", wav,
        "-l", language if language != "auto" else "zh",
        "-bs", str(beam),
        "-oj",
        "-of", out_prefix,
    ]

    t0 = time.time()
    # text=True 会在管道字节流上严格解码,whisper-cli 打到 stderr 的坏字节
    # 会让整条转写失败(dae998e 只修了 JSON 输出文件这条路径)
    proc = subprocess.run(cmd, capture_output=True)
    stderr = proc.stderr.decode("utf-8", errors="replace")
    elapsed = time.time() - t0

    if proc.returncode != 0:
        raise SystemExit(f"whisper-cli 失败 (exit {proc.returncode}):\n{stderr[-1500:]}")

    # 读 JSON 输出文件
    json_file = out_prefix + ".json"
    if not os.path.isfile(json_file):
        raise SystemExit(f"whisper-cli 未生成 JSON 输出: {json_file}")

    with open(json_file, "rb") as fh:
        data = json.loads(drop_invalid_utf8(fh.read()))

    transcription = data.get("transcription") or []
    segs = []
    words = []
    for seg in transcription:
        offsets = seg.get("offsets") or {}
        t = float(offsets.get("from", 0)) / 1000.0
        t_end = float(offsets.get("to", 0)) / 1000.0
        text = (seg.get("text") or "").strip()
        if not text:
            continue
        segs.append({"start": round(t, 2), "end": round(t_end, 2), "text": text, "no_speech_prob": 0.0})
        # whisper.cpp JSON 没有词级时间戳,用段均分近似
        tok_list = text.split()
        if tok_list and t_end > t:
            step = (t_end - t) / len(tok_list)
            for i, w in enumerate(tok_list):
                ws = t + i * step
                words.append({"start": round(ws, 2), "end": round(ws + step, 2), "word": w})

    # 音频时长:从最后一个 segment 的 end 估算,或用 ffprobe
    dur = float(meta.get("duration_s") or 0)
    if not dur and segs:
        dur = segs[-1]["end"]
    if not dur:
        try:
            probe = subprocess.run(
                ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", wav],
                capture_output=True, text=True, timeout=10,
            )
            dur = float(probe.stdout.strip()) if probe.stdout.strip() else 0.0
        except Exception:
            dur = 0.0

    out = {
        "video_id": meta.get("id"),
        "language": language,
        "model": f"whisper.cpp/{env('VM_ASR_MODEL', 'small')}",
        "device": "gpu",
        "compute_type": "auto",
        "beam_size": beam,
        "audio_duration_s": round(dur, 2),
        "elapsed_s": round(elapsed, 1),
        "load_s": 0.0,
        "realtime_factor": round(elapsed / dur, 3) if dur else None,
        "segment_count": len(segs),
        "segments": segs,
    }
    write_json(os.path.join(work, "asr.json"), out)
    write_json(os.path.join(work, "asr_words.json"), words)

    with open(os.path.join(work, "asr_transcript.txt"), "w", encoding="utf-8") as fh:
        fh.write(f"# {meta.get('title')}\n")
        fh.write(f"# 转写模型: whisper.cpp {env('VM_ASR_MODEL', 'small')} / GPU / beam={beam} / 耗时 {elapsed:.0f}s\n\n")
        for seg in segs:
            fh.write(f"[{clock(seg['start'], short=True)} -> {clock(seg['end'], short=True)}] {seg['text']}\n")

    print(f"转写完成: {len(segs)} 段, {len(words)} 个词, 音频 {clock(dur, short=True)}, 用时 {elapsed:.0f}s (RTF {elapsed / dur if dur else 0:.2f})")
    print(f"模型: {model}")
    print(f"产物: asr.json / asr_words.json / asr_transcript.txt")


if __name__ == "__main__":
    main()
