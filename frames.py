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


def compute_keep(files, floor, mult, gap, step, merge_s=15.0, merge_mean=3.6, merge_ink=2.0):
    """返回 (keep 下标列表, 阈值, 噪声底 p50)。gap 是强制保留的最大空档帧数。

    merge:后处理"同页增量动画"——相邻保留帧间隔 ≤ merge_s 秒,且满足
    平均差 < merge_mean,或 256x144 下后帧墨量(非黑像素占比)比前帧高 ≥ merge_ink 个点
    (后帧把页面画全了,前帧只是打字/画到一半的过渡态)时,后帧吞掉前帧。
    翻页帧两个信号都不命中,不受影响。
    """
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
    if merge_mean > 0 or merge_ink > 0:
        ink = None
        if merge_ink > 0:
            raw_hi = subprocess.run(
                [
                    "ffmpeg", "-loglevel", "error", "-pattern_type", "glob",
                    "-i", os.path.join(os.path.dirname(files[0]), "f_*.jpg"),
                    "-vf", "scale=256:144,format=gray", "-f", "rawvideo", "-",
                ],
                capture_output=True,
            ).stdout
            hi_side = 144 * 256
            if len(raw_hi) // hi_side == n:
                hi = np.frombuffer(raw_hi[: n * hi_side], np.uint8).reshape(n, 144, 256)
                ink = (hi > 40).mean(axis=(1, 2)) * 100
        merged = []
        for i in keep:
            if merged and (i - merged[-1]) * step <= merge_s:
                subsumes = float(np.abs(arr[i] - arr[merged[-1]]).mean()) < merge_mean
                if not subsumes and ink is not None:
                    subsumes = ink[i] - ink[merged[-1]] >= merge_ink
                if subsumes:
                    merged[-1] = i
                    continue
            merged.append(i)
        keep = merged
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
    reuse = bool(existing and old and old.get("step_sec") == step and old.get("scale_width") == scale)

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
        floor, mult, gap = num("VM_DEDUP_FLOOR", 6.0), num("VM_DEDUP_MULT", 2.5), int(num("VM_DEDUP_GAP", 40))
        keep, thr, p50 = compute_keep(existing, floor, mult, gap, step, num("VM_DEDUP_MERGE_S", 15.0), num("VM_DEDUP_MERGE_MEAN", 3.6), num("VM_DEDUP_MERGE_INK", 2.0))
        keepset = set(keep)
        for i, f in enumerate(frames):
            f["keep"] = i in keepset
        dedup = {"on": True, "thr": round(thr, 2), "noise_p50": round(p50, 2), "kept": len(keep), "of": len(frames)}
        print(f"页面去重: 阈值 {thr:.2f}(噪声底 p50 {p50:.2f} × {mult})  保留 {len(keep)}/{len(frames)} 帧(含同页动画合并)")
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