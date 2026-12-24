"""薄壳:解析便利参数转成环境变量,编排全部交给 batch.py(唯一编排实现)。

工作目录由 batch.py 走 work_dir_name 按标题定位,这里不再自己拼一套命名。
--only/--skip 是手动调试用的: --only 需要配 --work,直接调 vlm.py 重跑单段。
"""
import argparse
import os
import subprocess
import sys

from common import HERE, load_env


def main():
    load_env()
    ap = argparse.ArgumentParser(description="单条视频出纪要(薄壳:实际编排由 batch.py 执行)")
    ap.add_argument("url", nargs="?", default=os.environ.get("VM_URL"))
    ap.add_argument("--work", help="工作目录(--only 时必填)")
    ap.add_argument("--seg", help="每段秒数,覆盖 VM_SEGMENT_SEC")
    ap.add_argument("--step", help="抽帧间隔秒数,覆盖 VM_FRAME_STEP")
    ap.add_argument("--asr-model", help="whisper GGML 模型名,如 small/medium/base")
    ap.add_argument("--asr-beam", help="转写 beam,1 最快,5 最稳")
    ap.add_argument("--max-height", help="yt-dlp 画面上限,默认 480")
    ap.add_argument("--only", type=int, help="只重跑某一段的视觉纪要(需要 --work)")
    ap.add_argument("--skip", nargs="*", default=[], help="跳过步骤: fetch frames asr vlm report")
    ap.add_argument("--meta", help="调试用:现成的 yt-dlp 元数据 JSON 文件,省一次抓取")
    args = ap.parse_args()

    if not args.url and not args.only:
        raise SystemExit("需要视频地址(位置参数或 VM_URL)")

    if args.seg:
        os.environ["VM_SEGMENT_SEC"] = args.seg
    if args.step:
        os.environ["VM_FRAME_STEP"] = args.step
    if args.asr_model:
        os.environ["VM_ASR_MODEL"] = args.asr_model
    if args.asr_beam:
        os.environ["VM_ASR_BEAM"] = args.asr_beam
    if args.max_height:
        os.environ["VM_MAX_HEIGHT"] = args.max_height

    if args.only:
        if not args.work:
            raise SystemExit("--only 需要配 --work")
        cmd = [sys.executable, os.path.join(HERE, "vlm.py"), args.work, "--only", str(args.only)]
    else:
        if args.skip:
            os.environ["VM_SKIP"] = " ".join(args.skip)
        cmd = [sys.executable, os.path.join(HERE, "batch.py"), args.url]
        if args.meta:
            cmd += ["--meta", args.meta]

    proc = subprocess.run(cmd, cwd=HERE)
    raise SystemExit(proc.returncode)


if __name__ == "__main__":
    main()