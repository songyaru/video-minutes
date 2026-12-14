"""第二步:本地 faster-whisper 转写,产出带时间戳的语句与词级时间戳。"""
import os
import sys
import time

from common import clock, env, load_env, read_json, sh, write_json


def main():
    load_env()
    work = sys.argv[1] if len(sys.argv) > 1 else None
    if not work:
        raise SystemExit("用法: asr.py <工作目录>")
    meta = read_json(os.path.join(work, "video.json"), {})
    wav = meta.get("audio_path") or os.path.join(work, "audio_16k.wav")
    if not os.path.isfile(wav):
        video = meta.get("video_path")
        if not video or not os.path.isfile(video):
            raise SystemExit(f"找不到音轨 {wav} 也找不到视频 {video}")
        sh(["ffmpeg", "-y", "-loglevel", "error", "-i", video, "-vn", "-ac", "1", "-ar", "16000", wav])
        meta["audio_path"] = wav

    model_name = env("VM_ASR_MODEL", "small")
    device = env("VM_ASR_DEVICE", "cpu")
    compute = env("VM_ASR_COMPUTE", "int8")
    beam = int(env("VM_ASR_BEAM", "5"))
    language = env("VM_ASR_LANG", "zh")

    os.environ.setdefault("HF_ENDPOINT", env("VM_HF_ENDPOINT", "https://hf-mirror.com"))
    os.environ.setdefault("HF_HOME", os.path.expanduser(env("VM_HF_HOME", "~/models")))

    t_load = time.time()
    from faster_whisper import WhisperModel

    model = WhisperModel(model_name, device=device, compute_type=compute)
    load_s = time.time() - t_load

    t0 = time.time()
    segments, info = model.transcribe(
        wav,
        language=None if language == "auto" else language,
        beam_size=beam,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 500, "speech_pad_ms": 200},
        word_timestamps=True,
        condition_on_previous_text=False,
    )
    segs = []
    words = []
    for seg in segments:
        segs.append(
            {
                "start": round(float(seg.start), 2),
                "end": round(float(seg.end), 2),
                "text": seg.text.strip(),
                "no_speech_prob": round(float(getattr(seg, "no_speech_prob", 0.0) or 0.0), 3),
            }
        )
        for w in seg.words or []:
            words.append({"start": round(float(w.start), 2), "end": round(float(w.end), 2), "word": w.word})
    elapsed = time.time() - t0
    dur = float(info.duration or 0.0)

    out = {
        "video_id": meta.get("id"),
        "language": info.language,
        "model": model_name,
        "device": device,
        "compute_type": compute,
        "beam_size": beam,
        "audio_duration_s": round(dur, 2),
        "elapsed_s": round(elapsed, 1),
        "load_s": round(load_s, 1),
        "realtime_factor": round(elapsed / dur, 3) if dur else None,
        "segment_count": len(segs),
        "segments": segs,
    }
    write_json(os.path.join(work, "asr.json"), out)
    write_json(os.path.join(work, "asr_words.json"), words)

    with open(os.path.join(work, "asr_transcript.txt"), "w", encoding="utf-8") as fh:
        fh.write(f"# {meta.get('title')}\n")
        fh.write(f"# 转写模型: faster-whisper {model_name} / {device} / {compute} / 耗时 {elapsed:.0f}s\n\n")
        for seg in segs:
            fh.write(f"[{clock(seg['start'], short=True)} -> {clock(seg['end'], short=True)}] {seg['text']}\n")

    print(f"转写完成: {len(segs)} 段, {len(words)} 个词, 音频 {clock(dur, short=True)}, 用时 {elapsed:.0f}s (RTF {elapsed / dur if dur else 0:.2f})")
    print(f"加载模型耗时 {load_s:.1f}s, 模型缓存位置 {os.environ['HF_HOME']}")
    print(f"产物: asr.json / asr_words.json / asr_transcript.txt")


if __name__ == "__main__":
    main()
