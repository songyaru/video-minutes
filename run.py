"""编排整条流水线:抓下载 -> 本地转写 -> 抽帧 -> 分段视觉纪要 -> 汇总。"""
import argparse
import os
import subprocess
import sys
import time

from common import HERE, load_env


def step(name, args, env_extra=None):
    cmd = [sys.executable, os.path.join(HERE, name)] + [str(a) for a in args]
    print(f"\n===== {name} =====", flush=True)
    print("$ " + " ".join(cmd), flush=True)
    merged = dict(os.environ)
    if env_extra:
        merged.update({k: str(v) for k, v in env_extra.items()})
    t0 = time.time()
    proc = subprocess.run(cmd, cwd=HERE, env=merged)
    if proc.returncode != 0:
        raise SystemExit(f"{name} 失败(退出码 {proc.returncode})")
    print(f"[{name} 用时 {time.time() - t0:.0f}s]", flush=True)


def main():
    load_env()
    ap = argparse.ArgumentParser(description="从一个视频地址产出带时间戳的中文纪要")
    ap.add_argument("url", nargs="?", default=os.environ.get("VM_URL"))
    ap.add_argument("--work", help="工作目录,默认 out/<视频id>/")
    ap.add_argument("--seg", help="每段秒数,覆盖 VM_SEGMENT_SEC")
    ap.add_argument("--step", help="抽帧间隔秒数,覆盖 VM_FRAME_STEP")
    ap.add_argument("--asr-model", help="whisper GGML 模型名,如 small/medium/base")
    ap.add_argument("--asr-beam", help="转写 beam,1 最快,5 最稳")
    ap.add_argument("--max-height", help="yt-dlp 画面上限,默认 480")
    ap.add_argument("--only", type=int, help="只重跑某一段的视觉纪要(需要 --work)")
    ap.add_argument("--skip", nargs="*", default=[], help="跳过步骤: fetch asr frames vlm report")
    args = ap.parse_args()

    if not args.url:
        raise SystemExit("需要视频地址(位置参数或 VM_URL)")

    overrides = {}
    if args.seg:
        overrides["VM_SEGMENT_SEC"] = args.seg
    if args.step:
        overrides["VM_FRAME_STEP"] = args.step
    if args.asr_model:
        overrides["VM_ASR_MODEL"] = args.asr_model
    if args.asr_beam:
        overrides["VM_ASR_BEAM"] = args.asr_beam
    if args.max_height:
        overrides["VM_MAX_HEIGHT"] = args.max_height
    os.environ.update(overrides)

    work = args.work
    if not work:
        root = os.path.join(HERE, "out")
        os.makedirs(root, exist_ok=True)
        from common import sh as runsh

        meta = __import__("json").loads(runsh(["yt-dlp", "-j", "--no-playlist", args.url]).stdout.decode())
        import re

        safe = re.sub(r"[^A-Za-z0-9._-]", "_", str(meta.get("id") or "video"))[:80]
        work = os.path.join(root, safe)

    if args.only:
        if not args.work:
            raise SystemExit("--only 需要配 --work")
        step("vlm.py", [work, "--only", args.only], overrides)
    else:
        skip = set(args.skip)
        video_meta = os.path.join(work, "video.json")
        if "fetch" not in skip:
            done = False
            if os.path.isfile(video_meta):
                meta = __import__("json").load(open(video_meta, encoding="utf-8"))
                done = bool(meta.get("video_path")) and os.path.isfile(meta.get("video_path"))
            if done:
                print(f"已存在视频与元数据,跳过 fetch: {work}")
            else:
                step("fetch.py", [args.url, os.path.join(HERE, "out")], overrides)
        if "asr" not in skip and not os.path.isfile(os.path.join(work, "asr.json")):
            step("asr.py", [work], overrides)
        elif "asr" not in skip:
            print("asr.json 已存在,跳过 asr.py")
        if "frames" not in skip:
            step("frames.py", [work], overrides)
        if "vlm" not in skip:
            step("vlm.py", [work], overrides)
        if "report" not in skip:
            step("report.py", [work], overrides)

    print(f"\n纪要: {os.path.join(work, 'minutes.md')}")


if __name__ == "__main__":
    main()
