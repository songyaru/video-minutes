"""第四步:分段把关键帧 + 该段转写发给推理端点,产出每段结构化中文纪要。"""
import math
import os
import sys
import time

from common import Endpoint, clock, data_uri, env, load_env, num, parse_json, read_json, write_json

PROMPT = """你在整理一份中文视频纪要。下面给出某一段视频的按时间顺序抽取的关键帧(每帧前一行标注了它的绝对秒数与 mm:ss 时钟),以及该段的语音转写(行首是绝对秒数,识别可能有错字)。

只输出一个 JSON 对象,不要任何解释、前缀或代码块围栏。字段如下:
{
  "topic": "这一段在讲什么,不超过 20 字",
  "points": [{"at_s": 该帧绝对秒数, "at": "对应时钟串", "text": "一条要点,40 到 90 字,保留关键结论/数字/定义/方法名"}],
  "visual": [{"at_s": 该帧绝对秒数, "at": "对应时钟串", "text": "画面里可辨认的信息:幻灯片标题、公式、图表结构、代码要点、板书文字,尽量按原文抄"}],
  "terms": ["该段出现的专有名词或术语,按规范写法"],
  "unclear": ["看不清或无法确认的点,并说明原因(分辨率不够/无字幕/被遮挡/只有语音没有画面)"]
}

规则:
1. 时间戳必须来自我给出的标注:at_s 用该帧的绝对秒数,at 用该帧的时钟串;不要自己换算,不要编造新时刻。
2. points 按时间先后排列,每条只讲一件事;该段信息确实很少时可以少于 3 条,但不要把语音原样照抄。数量 3-14 条,并且相邻两条的间隔不超过 40 秒:两条之间只要还有内容就必须补一条,不要为了省事把一大段时间跳过去。
3. visual 只写画面里能确认的可见信息(幻灯片/板书/代码/图表/界面),不要复述语音内容,不要臆造看不到的文字。数量控制在 12 条以内,优先抄标题、结论行与图表结构。
4. 转写里的错别字按画面与上下文改正;改不了的写进 unclear。
5. 不要给出素材里不存在的结论。
6. unclear 最多 5 条,只写确实无法确认的(分辨率不够/无字幕/被遮挡/只有语音没有画面);已经按画面改正的错字不要列进 unclear,同类原因合并成一条。
7. 必须是能直接解析的 JSON:字段值里不要出现未转义的英文双引号,不要注释,不要尾逗号。"""


def build_plan(frames, asr, seg_len, duration):
    count = max(1, int(math.ceil(duration / seg_len)))
    plan = []
    for i in range(count):
        start = i * seg_len
        end = min((i + 1) * seg_len, duration)
        seg_frames = [f for f in frames if start <= f["t_s"] < end]
        if not seg_frames:
            near = min(frames, key=lambda f: abs(f["t_s"] - (start + end) / 2)) if frames else None
            seg_frames = [near] if near else []
        lines = [
            s
            for s in asr["segments"]
            if s["end"] > start - 2 and s["start"] < end + 2
        ]
        plan.append({"index": i + 1, "start": start, "end": end, "frames": seg_frames, "asr": lines})
    return plan


def main():
    load_env()
    args = [a for a in sys.argv[1:]]
    if not args:
        raise SystemExit("用法: vlm.py <工作目录> [--only N] [--plan] [--seg N]")
    work = args[0]
    only = None
    show_plan = "--plan" in args
    if "--only" in args:
        only = int(args[args.index("--only") + 1])
    seg_len = num("VM_SEGMENT_SEC", 240.0)
    for i, a in enumerate(args):
        if a == "--seg":
            seg_len = float(args[i + 1])

    meta = read_json(os.path.join(work, "video.json"), {})
    frames = read_json(os.path.join(work, "frames", "frames.json"), {})
    asr = read_json(os.path.join(work, "asr.json"), {})
    if not frames.get("frames"):
        raise SystemExit("frames.json 里没有帧,先跑 frames.py")
    if not asr.get("segments"):
        # 纯音乐/无人声的片子转写为空是正常结果,不该把整条判死;这种片子只出画面纪要
        print("警告: asr.json 里没有句子(可能是纯音乐或无人声),本次只按画面出纪要")
    if env("VM_DEDUP", "1") == "1":
        kept = [f for f in frames["frames"] if f.get("keep", True)]
        if kept and len(kept) < len(frames["frames"]):
            d = frames.get("dedup") or {}
            print(f"页面去重: 只用 {len(kept)}/{len(frames['frames'])} 帧(阈值 {d.get('thr')}, 噪声底 {d.get('noise_p50')})")
            frames = {**frames, "frames": kept}

    duration = float(meta.get("duration_s") or frames["frames"][-1]["t_s"] or 0.0)
    plan = build_plan(frames["frames"], asr, seg_len, duration)

    if show_plan:
        for item in plan:
            print(f"段 {item['index']:02d}  {clock(item['start'], short=True)} -> {clock(item['end'], short=True)}  帧 {len(item['frames'])}  转写 {len(item['asr'])} 行")
        print(f"总段数 {len(plan)}  每段 {seg_len:.0f}s  视频 {clock(duration, short=True)}")
        return

    ep = Endpoint()
    out_dir = os.path.join(work, "segments")
    # 调用记录按段分片:batch 的视觉闸会并发跑多个 vlm.py 进程,
    # 共享一份 vlm_log.json 必然读改写丢更新,各写各的就没这个问题
    log_dir = os.path.join(work, "vlm_log")
    os.makedirs(out_dir, exist_ok=True)
    os.makedirs(log_dir, exist_ok=True)
    step = frames.get("step_sec")

    def write_seg_log(index, calls):
        write_json(
            os.path.join(log_dir, f"seg_{index:02d}.json"),
            {
                "segment": index,
                "seg_len": seg_len,
                "endpoint": ep.base,
                "model": ep.model,
                "thinking_off": ep.off_thinking,
                "calls": calls,
            },
        )

    for item in plan:
        if only and item["index"] != only:
            continue
        path = os.path.join(out_dir, f"seg_{item['index']:02d}.json")
        if os.path.isfile(path):
            old = read_json(path, {})
            if old.get("seg_len") == seg_len:
                print(f"段 {item['index']:02d} 已存在,跳过(删掉该文件可重跑)")
                continue
            print(f"段 {item['index']:02d} 口径不符(旧 seg_len {old.get('seg_len')} / 现 {seg_len:g}),重跑该段")

        max_frames = int(env("VM_MAX_FRAMES_PER_SEG", "120"))
        chosen = item["frames"]
        if len(chosen) > max_frames:
            stride = max(1, round(len(chosen) / max_frames))
            chosen = chosen[::stride]

        content = [{"type": "text", "text": PROMPT}]
        content.append(
            {
                "type": "text",
                "text": (
                    f"本段绝对时间范围 {item['start']:.0f}s 到 {item['end']:.0f}s"
                    f"({clock(item['start'], short=True)} 到 {clock(item['end'], short=True)}),"
                    f"抽帧间隔 {step}s,下面给出 {len(chosen)} 张帧(按时间顺序):"
                ),
            }
        )
        for k, frame in enumerate(chosen, start=1):
            content.append({"type": "text", "text": f"帧 {k}/{len(chosen)}  at_s={frame['t_s']}  at={frame['clock']}"})
            content.append({"type": "image_url", "image_url": {"url": data_uri(os.path.join(work, "frames", frame["file"]))}})

        if item["asr"]:
            trans = "\n".join(f"[{s['start']:.0f}s {clock(s['start'], short=True)}] {s['text']}" for s in item["asr"])
            trans_block = f"该段语音转写(共 {len(item['asr'])} 行):\n{trans}"
        else:
            trans_block = "该段语音转写为空(全片可能无人声或只有音乐),points 只依据画面与帧标注给出,不要编造说话内容。"
        content.append({"type": "text", "text": trans_block + "\n\n现在开始,只输出 JSON。"})

        t0 = time.time()
        try:
            raw = ep.chat(content, max_tokens=int(env("VM_VLM_MAX_TOKENS", "2600")), temperature=0.2)
            open(os.path.join(out_dir, f"seg_{item['index']:02d}.raw.txt"), "w", encoding="utf-8").write(raw)
            try:
                obj = parse_json(raw)
            except ValueError as err:
                raw = ep.chat(
                    content
                    + [
                        {
                            "type": "text",
                            "text": f"上一次的输出无法解析成 JSON({err})。请只重发正确的 JSON 对象,不要任何其他文字。",
                        }
                    ],
                    max_tokens=int(env("VM_VLM_MAX_TOKENS", "2600")),
                    temperature=0.0,
                )
                open(os.path.join(out_dir, f"seg_{item['index']:02d}.raw.txt"), "w", encoding="utf-8").write(raw)
                obj = parse_json(raw)
        except ValueError as err:
            write_seg_log(
                item["index"],
                [
                    {
                        "segment": item["index"],
                        "frames": len(chosen),
                        "asr_lines": len(item["asr"]),
                        "elapsed_s": round(time.time() - t0, 1),
                        "error": f"输出无法解析成 JSON: {err}",
                        "raw_chars": len(raw),
                        **ep.last,
                    }
                ],
            )
            raise

        elapsed = time.time() - t0
        obj["range"] = {
            "start_s": item["start"],
            "end_s": item["end"],
            "clock": f"{clock(item['start'], short=True)} -> {clock(item['end'], short=True)}",
        }
        obj["frames_used"] = len(chosen)
        obj["asr_lines"] = len(item["asr"])
        obj["seg_len"] = seg_len
        write_json(path, obj)
        write_seg_log(
            item["index"],
            [
                {
                    "segment": item["index"],
                    "frames": len(chosen),
                    "asr_lines": len(item["asr"]),
                    "elapsed_s": round(elapsed, 1),
                    **ep.last,
                }
            ],
        )
        print(
            f"段 {item['index']:02d} 完成: {obj.get('topic')}  要点 {len(obj.get('points') or [])} 条"
            f"  输入 {ep.last.get('prompt_tokens')} / 输出 {ep.last.get('completion_tokens')} token"
            f"  finish={ep.last.get('finish_reason')}  用时 {elapsed:.0f}s"
        )

    print(f"端点 {ep.base}  模型 {ep.model}  本次调用 {ep.calls} 次  本次输入 {ep.prompt_units} token")


if __name__ == "__main__":
    main()
