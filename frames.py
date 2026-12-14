"""第三步:ffmpeg 按固定间隔抽帧,并把绝对时间写进 frames.json 供后续标注。

抽完再算一次"页面去重":相邻帧缩到 64x36 灰度比平均差,差超过阈值才算新页。
阈值自适应每条视频的噪声底(p50 的 MULT 倍,下限 FLOOR),避免跨视频写死一个数。
"""
import glob
import json
import os
import subprocess
import sys

import numpy as np

from common import clock, env, load_env, num, read_json, sh, write_json


def compute_keep(files, floor, mult, gap):
    """返回 (keep 下标列表, 阈值, 噪声底 p50)。gap 是强制保留的最大空档帧数。"""
    if not files:
        return [], 0.0, 0.0
    raw = subprocess.run(
        [
            "ffmpeg", "-loglevel", "error", "-pattern_type", "glob",
            "-i", os.path.join(os.path.dirname(files[0]), "f_*.jpg"),
            "-vf", "scale=64:36,format=gray", "-f", "rawvideo", "-",
        ],
        capture_output=True,
    ).stdout
    side = 36 * 64
    n = len(raw) // side
    if n != len(files) or n < 2:
        return list(range(len(files))), 0.0, 0.0
    arr = np.frombuffer(raw[: n * side], np.uint8).reshape(n, 36, 64).astype(float)
    consec = np.abs(arr[1:] - arr[:-1]).mean(axis=(1, 2))
    p50 = float(np.percentile(consec, 50))
    thr = max(floor, mult * p50)
    keep = [0]
    last = 0
    for i in range(1, n):
        if float(np.abs(arr[i] - arr[last]).mean()) > thr or i - last >= gap:
            keep.append(i)
            last = i
    return keep, thr, p50


def main():
    load_env()
    work = sys.argv[1] if len(sys.argv) > 1 else None
    if not work:
        raise SystemExit("用法: frames.py <工作目录>")
    meta = read_json(os.path.join(work, "video.json"), {})
    video = meta.get("video_path")
    if not video or not os.path.isfile(video):
        raise SystemExit(f"没有视频文件: {video}")

    step = num("VM_FRAME_STEP", 3.0)
    scale = env("VM_FRAME_SCALE", "768")
    frames_dir = os.path.join(work, "frames")
    os.makedirs(frames_dir, exist_ok=True)

    existing = sorted(glob.glob(os.path.join(frames_dir, "f_*.jpg")))
    index_path = os.path.join(frames_dir, "frames.json")
    old = read_json(index_path, None)
    reuse = bool(existing and old and old.get("step_sec") == step and old.get("scale") == scale)

    if reuse:
        print(f"复用已抽好的帧: {len(existing)} 张 ({step}s 间隔 / 宽 {scale})")
    else:
        for path in existing:
            os.remove(path)
        sh(["ffmpeg", "-y", "-loglevel", "error", "-i", video, "-vf", f"fps=1/{step},scale={scale}:-2", "-q:v", "3", os.path.join(frames_dir, "f_%05d.jpg")])
        existing = sorted(glob.glob(os.path.join(frames_dir, "f_*.jpg")))

    frames = []
    for i, name in enumerate(existing):
        t = i * step
        frames.append({"file": os.path.basename(name), "t_s": round(t, 2), "clock": clock(t, short=True)})

    if env("VM_DEDUP", "1") == "1":
        keep, thr, p50 = compute_keep(existing, num("VM_DEDUP_FLOOR", 6.0), num("VM_DEDUP_MULT", 2.5), int(num("VM_DEDUP_GAP", 40)))
        keepset = set(keep)
        for i, f in enumerate(frames):
            f["keep"] = i in keepset
        dedup = {"on": True, "thr": round(thr, 2), "noise_p50": round(p50, 2), "kept": len(keep), "of": len(frames)}
        print(f"页面去重: 阈值 {thr:.2f}(噪声底 p50 {p50:.2f} × {env('VM_DEDUP_MULT', 2.5)})  保留 {len(keep)}/{len(frames)} 帧")
    else:
        for f in frames:
            f["keep"] = True
        dedup = {"on": False, "kept": len(frames), "of": len(frames)}

    payload = {
        "video_id": meta.get("id"),
        "step_sec": step,
        "scale_width": scale,
        "count": len(frames),
        "first_t_s": frames[0]["t_s"] if frames else None,
        "last_t_s": frames[-1]["t_s"] if frames else None,
        "dedup": dedup,
        "frames": frames,
    }
    write_json(index_path, payload)
    size_mb = sum(os.path.getsize(p) for p in existing) / 1e6
    print(f"抽帧完成: {len(frames)} 张, 间隔 {step}s, 宽 {scale}, 合计 {size_mb:.1f} MB")
    print(f"覆盖 {payload['first_t_s']}s 到 {payload['last_t_s']}s (视频总长 {meta.get('duration_s')}s)")
    print(f"索引: {index_path}")


if __name__ == "__main__":
    main()