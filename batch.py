"""批量编排:一次喂多条视频地址,带资源闸、失败隔离与断点续跑。

闸的口径:ASR 是本地 CPU 活(VM_ASR_GATE 路),视觉是端点活、按"段"级并发
跨视频共享(VM_VISION_GATE 路);取片/抽帧先过磁盘水位闸。
每个阶段落盘后才算完成,某条视频某阶段失败只记一笔,不拖别的 job。
"""
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from common import HERE, env, load_env, num, read_json, sh, work_dir_name


def step(name, args, label=""):
    cmd = [sys.executable, os.path.join(HERE, name)] + [str(a) for a in args]
    t0 = time.time()
    # 子阶段往 stdout/stderr 打坏字节时不能让管道解码把任务炸掉(见 asr.py 同款坑)
    proc = subprocess.run(cmd, cwd=HERE, capture_output=True)
    stdout = proc.stdout.decode("utf-8", errors="replace")
    stderr = proc.stderr.decode("utf-8", errors="replace")
    ok = proc.returncode == 0
    print(f"    [{'ok' if ok else 'FAIL'}] {label or name} {time.time() - t0:.0f}s", flush=True)
    if not ok:
        print(stdout[-300:] + stderr[-300:], flush=True)
    return ok


def work_dir(url, root, meta_file=None):
    """工作目录定位。meta_file 是上游(如 server)已经抓好的 yt-dlp 元数据,
    有就直接用——同一条视频不再抓第二遍元数据。"""
    if meta_file and os.path.isfile(meta_file):
        meta = read_json(meta_file, {}) or {}
    else:
        pre = ["yt-dlp", "--no-playlist"]
        if env("VM_COOKIES"):
            pre += ["--cookies", env("VM_COOKIES")]
        meta = json.loads(sh(pre + ["-j", url], timeout=60).stdout.decode())
    return work_dir_name(root, meta, url), meta


def prune_stale_segs(work, count):
    """段长改小后段数会缩水;尾部的旧 seg 文件与调用日志不清掉,
    report 会把新旧口径混收、token 总账也会虚高。"""
    seg_dir = os.path.join(work, "segments")
    if os.path.isdir(seg_dir):
        for name in os.listdir(seg_dir):
            m = re.fullmatch(r"seg_(\d+)\.(?:json|raw\.txt)", name)
            if m and int(m.group(1)) > count:
                os.remove(os.path.join(seg_dir, name))
    log_dir = os.path.join(work, "vlm_log")
    if os.path.isdir(log_dir):
        for name in os.listdir(log_dir):
            m = re.fullmatch(r"seg_(\d+)\.json", name)
            if m and int(m.group(1)) > count:
                os.remove(os.path.join(log_dir, name))


def job(url, vis_pool, asr_pool, disk_floor_gb, keep_media, out_root, meta_file=None):
    res = {"url": url, "stages": {}}
    try:
        work, meta = work_dir(url, out_root, meta_file)
    except SystemExit as err:
        res["error"] = f"取元数据失败: {err}"
        return res
    os.makedirs(work, exist_ok=True)
    rec = res["stages"].__setitem__
    skip = set((env("VM_SKIP") or "").split())

    def have(*rel):
        return os.path.isfile(os.path.join(work, *rel))

    # 水位量产物盘:仓库和工作目录可能不在同一个卷上
    free_gb = shutil.disk_usage(out_root).free / 1e9
    if free_gb < disk_floor_gb:
        res["error"] = f"磁盘只剩 {free_gb:.1f}G,低于水位 {disk_floor_gb}G,跳过"
        return res

    fetch_args = [url, out_root] + (["--meta", meta_file] if meta_file else [])
    rec("fetch", True if "fetch" in skip or have("video.json") else step("fetch.py", fetch_args, label="fetch"))
    if not res["stages"]["fetch"]:
        res["error"] = "fetch 失败"
        return res

    # frames.json 在但口径(抽帧间隔/帧宽)变了要重抽,否则 vlm 拿旧帧配新参数
    frames_ok = have("frames", "frames.json")
    if frames_ok:
        fj = read_json(os.path.join(work, "frames", "frames.json"), {})
        if fj.get("step_sec") != num("VM_FRAME_STEP", 3.0) or str(fj.get("scale_width")) != env("VM_FRAME_SCALE", "768"):
            frames_ok = False
    rec("frames", True if "frames" in skip or frames_ok else step("frames.py", [work], label="frames"))
    if not res["stages"]["frames"]:
        res["error"] = "frames 失败"
        return res

    rec("asr", True if "asr" in skip or have("asr.json") else asr_pool.submit(step, "asr.py", [work], label="asr").result())
    if not res["stages"]["asr"]:
        res["error"] = "asr 失败"
        return res

    frames = read_json(os.path.join(work, "frames", "frames.json"), {})
    dur = float(meta.get("duration") or (frames.get("frames") or [{}])[-1].get("t_s") or 0.0)
    seg_len = num("VM_SEGMENT_SEC", 240.0)
    count = max(1, math.ceil(dur / seg_len))
    prune_stale_segs(work, count)
    segs = []
    for i in range(1, count + 1):
        path = os.path.join(work, "segments", f"seg_{i:02d}.json")
        if os.path.isfile(path) and read_json(path, {}).get("seg_len") == seg_len:
            segs.append(True)
            continue
        if "vlm" in skip:
            segs.append(True)
            continue
        segs.append(vis_pool.submit(step, "vlm.py", [work, "--only", i], label=f"vlm seg{i:02d}").result())
    rec("vlm", all(segs) if segs else False)
    if not res["stages"]["vlm"]:
        res["error"] = "有段视觉纪要失败"
        return res

    rec("report", True if "report" in skip or have("minutes.md") else step("report.py", [work], label="report"))
    if res["stages"]["report"] and not keep_media:
        for name in ("video.mp4", "audio_16k.wav"):
            p = os.path.join(work, name)
            if os.path.isfile(p):
                os.remove(p)
        print(f"    已按 VM_KEEP_MEDIA=0 清掉片与音轨", flush=True)
    return res


def main():
    load_env()
    argv = sys.argv[1:]
    meta_file = None
    if "--meta" in argv:
        i = argv.index("--meta")
        meta_file = argv[i + 1]
        argv = argv[:i] + argv[i + 2 :]
    urls = [a for a in argv if not a.startswith("--")]
    if not urls:
        raise SystemExit("用法: batch.py <视频地址>... [--meta yt-dlp元数据文件]")
    vis_gate = int(env("VM_VISION_GATE", "4"))
    asr_gate = int(env("VM_ASR_GATE", "2"))
    disk_floor_gb = num("VM_DISK_FLOOR_GB", 5.0)
    keep_media = env("VM_KEEP_MEDIA", "1") == "1"
    out_root = os.path.expanduser(env("VM_WORK_ROOT", "~/video-minutes"))
    os.makedirs(out_root, exist_ok=True)

    vis_pool = ThreadPoolExecutor(max_workers=vis_gate)
    asr_pool = ThreadPoolExecutor(max_workers=asr_gate)
    t0 = time.time()
    print(f"批量 {len(urls)} 条  视觉闸 {vis_gate} 路  ASR 闸 {asr_gate} 路  磁盘水位 {disk_floor_gb}G", flush=True)
    with ThreadPoolExecutor(max_workers=min(len(urls), 4)) as ex:
        for res in ex.map(lambda u: job(u, vis_pool, asr_pool, disk_floor_gb, keep_media, out_root, meta_file), urls):
            bad = [k for k, v in res["stages"].items() if v is not True]
            flag = "OK " if not res.get("error") and not bad else "ERR"
            print(f"  [{flag}] {res['url']}  阶段:{res['stages']}" + (f"  错误:{res['error']}" if res.get("error") else ""), flush=True)
    vis_pool.shutdown()
    asr_pool.shutdown()
    print(f"批量总用时 {time.time() - t0:.0f}s", flush=True)


if __name__ == "__main__":
    main()