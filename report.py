"""第五步:把各段结果拼成带时间戳的中文纪要,并做全片总述。"""
import glob
import os
import sys
import time

from common import Endpoint, clock, env, load_env, read_json, sh, write_json


def ensure_thumbs(work, frames, width=640):
    """给 keep 帧生成 frames/thumb/ 下的 width px 缩略图;幂等,已存在的跳过。"""
    thumb_dir = os.path.join(work, "frames", "thumb")
    os.makedirs(thumb_dir, exist_ok=True)
    made = failed = 0
    for f in frames.get("frames") or []:
        name = f.get("file") or ""
        if not f.get("keep") or not name:
            continue
        src = os.path.join(work, "frames", name)
        dst = os.path.join(thumb_dir, name)
        if not os.path.isfile(src) or os.path.isfile(dst):
            continue
        proc = sh(["ffmpeg", "-y", "-loglevel", "error", "-i", src, "-vf", f"scale={width}:-2", "-q:v", "4", dst], quiet=True)
        made, failed = (made + 1, failed) if proc.returncode == 0 else (made, failed + 1)
    return made, failed

PROMPT_SUMMARY = """下面是同一个视频按时间分段的中文纪要,含带时间戳的要点与画面可辨认信息。
只输出一个 JSON 对象,不要任何解释或代码块围栏:
{"overview": "150-250 字中文总述:这个视频讲了什么、结论是什么、适合什么人在什么场景看", "takeaways": ["3-6 条最重要的结论或方法,每条 20-40 字"], "glossary": [{"term": "术语", "note": "一句话说明它在本片中的含义"}]}
规则:不要引入素材之外的信息;术语表只收素材里确实出现、且值得解释的条目;看不清的不要猜。"""


def digest_blocks(segs, max_chars):
    """各段要点+画面拼成总述素材;超过预算按段等比瘦身——
    先砍每段 visual 条数,再保头砍 points 尾部(要点按时间排,头部信息密度高)。"""

    def render(visual_cap, points_keep):
        out = []
        for item in segs:
            rng = item.get("range") or {}
            out.append(f"## 段 {rng.get('clock', '时间未知')}  主题: {item.get('topic')}")
            pts = item.get("points") or []
            if points_keep is not None:
                pts = pts[: max(1, round(len(pts) * points_keep))]
            for p in pts:
                out.append(f"- {p.get('at') or clock(p.get('at_s', 0), short=True)}  {p.get('text')}")
            for v in (item.get("visual") or [])[:visual_cap]:
                out.append(f"- 画面 {v.get('at') or clock(v.get('at_s', 0), short=True)}  {v.get('text')}")
        return "\n".join(out)

    for cap in (12, 6, 4, 2, 1, 0):
        text = render(cap, None)
        if len(text) <= max_chars:
            note = "\n\n(素材较长,每段画面条目已裁剪)" if cap < 12 else ""
            return text + note
    for keep in (0.75, 0.5, 0.25):
        text = render(0, keep)
        if len(text) <= max_chars:
            return text + "\n\n(素材较长,每段只保留了前部要点)"
    return render(0, 0.25)[:max_chars] + "\n\n(素材超出预算,已硬截断)"


def merge_vlm_log(work):
    """各段分片的调用记录合并成总账;老产物没有 vlm_log/ 目录就回退读共享的 vlm_log.json。"""
    calls, endpoint, model = [], None, None
    for path in sorted(glob.glob(os.path.join(work, "vlm_log", "seg_*.json"))):
        data = read_json(path, {})
        calls += data.get("calls") or []
        endpoint = endpoint or data.get("endpoint")
        model = model or data.get("model")
    if not calls:
        legacy = read_json(os.path.join(work, "vlm_log.json"), {})
        calls = legacy.get("calls") or []
        endpoint = legacy.get("endpoint")
        model = legacy.get("model")
    return {
        "endpoint": endpoint,
        "model": model,
        "calls": len(calls),
        "prompt_tokens_total": sum(c.get("prompt_tokens") or 0 for c in calls),
    }


def merge_glossary(segs, glossary):
    notes = {}
    for row in glossary or []:
        term = (row.get("term") or "").strip()
        if term:
            notes[term] = (row.get("note") or "").strip()
    for item in segs:
        for term in item.get("terms") or []:
            term = term.strip()
            if term:
                notes.setdefault(term, "")
    return notes


def main():
    load_env()
    work = sys.argv[1] if len(sys.argv) > 1 else None
    if not work:
        raise SystemExit("用法: report.py <工作目录>")
    work = os.path.normpath(work)  # 带尾斜杠的 argv 会让 basename 变空,终稿名会丢
    meta = read_json(os.path.join(work, "video.json"), {})
    asr = read_json(os.path.join(work, "asr.json"), {})
    frames = read_json(os.path.join(work, "frames", "frames.json"), {})
    made, failed = ensure_thumbs(work, frames)
    if made or failed:
        print(f"缩略图: 新做 {made} 张, 失败 {failed} 张(已有的跳过)")
    vlog = merge_vlm_log(work)
    paths = sorted(glob.glob(os.path.join(work, "segments", "seg_*.json")))
    segs = []
    for path in paths:
        seg = read_json(path, {})
        seg["__file"] = os.path.basename(path)
        segs.append(seg)
    if not segs:
        raise SystemExit("还没有分段结果,先跑 vlm.py")
    lens = {seg.get("seg_len") for seg in segs if seg.get("seg_len")}
    if len(lens) > 1:
        print(f"警告: 分段纪要混了 {len(lens)} 种 seg_len {sorted(lens)},建议清掉 segments/ 整条重跑 vlm")

    ep = Endpoint()
    t0 = time.time()
    digest_budget = int(env("VM_REPORT_DIGEST_MAX_CHARS", "40000"))
    raw = ep.chat(
        [{"type": "text", "text": PROMPT_SUMMARY + "\n\n===== 素材 =====\n" + digest_blocks(segs, digest_budget)}],
        max_tokens=int(env("VM_REPORT_MAX_TOKENS", "2200")),
        temperature=0.2,
    )
    summary = read_json_from_text(raw)
    (open(os.path.join(work, "summary.raw.txt"), "w", encoding="utf-8")).write(raw)
    print(f"总述完成,用时 {time.time() - t0:.0f}s")

    glossary = merge_glossary(segs, summary.get("glossary"))
    unclear = []
    for item in segs:
        rng = (item.get("range") or {}).get("clock", "")
        for note in item.get("unclear") or []:
            unclear.append((rng, note))

    chapters = [
        {
            "at": (item.get("range") or {}).get("clock", ""),
            "topic": item.get("topic"),
            "points": len(item.get("points") or []),
        }
        for item in segs
    ]

    payload = {
        "title": meta.get("title"),
        "url": meta.get("url"),
        "channel": meta.get("channel"),
        "duration_clock": meta.get("duration_clock"),
        "asr": {
            "model": asr.get("model"),
            "device": asr.get("device"),
            "rtf": asr.get("realtime_factor"),
            "elapsed_s": asr.get("elapsed_s"),
        },
        "vision": {**vlog, "frames_step_s": frames.get("step_sec"), "scale_width": frames.get("scale_width"), "frames_total": frames.get("count")},
        "overview": summary.get("overview"),
        "takeaways": summary.get("takeaways") or [],
        "chapters": chapters,
        "segments": segs,
        "glossary": glossary,
        "unclear": [{"at": at, "note": note} for at, note in unclear],
    }
    write_json(os.path.join(work, "minutes.json"), payload)
    # 终稿与视频/缩略图同在一个文件夹,统一管理:md/html 都写进 work 目录
    md_path = os.path.join(work, "minutes.md")
    write_markdown(md_path, payload, asr, meta, frames)
    name = os.path.basename(work)
    html_path = os.path.join(work, "minutes.html")
    write_html(html_path, payload, asr, meta, frames, name)
    print(f"纪要: {md_path}")
    print(f"HTML: {html_path}")
    print(f"数据: {os.path.join(work, 'minutes.json')}")


def read_json_from_text(raw):
    from common import parse_json

    try:
        return parse_json(raw)
    except ValueError:
        return {"overview": raw.strip()[:1500], "takeaways": [], "glossary": []}


def _at_sec(item):
    """取条目的秒级时间:优先 at_s,否则解析 at 的 mm:ss。"""
    if item.get("at_s") is not None:
        return float(item["at_s"])
    try:
        secs = 0.0
        for part in (item.get("at") or "").strip().split(":"):
            secs = secs * 60 + float(part)
        return secs
    except ValueError:
        return 0.0


def seg_flow(seg, frames):
    """段内时间轴:events=(秒, rank, obj),rank 0=帧 1=语音 2=画面;upper_by_file 给每帧显示上界。"""
    rng = seg.get("range") or {}
    rng_s, rng_e = rng.get("start_s"), rng.get("end_s")
    seg_frames = [
        f for f in frames.get("frames") or []
        if f.get("keep") and rng_s is not None and rng_e is not None
        and rng_s <= (f.get("t_s") or 0) < rng_e
    ]
    events = [(float(f.get("t_s") or 0), 0, f) for f in seg_frames]
    events += [(_at_sec(p), 1, p) for p in seg.get("points") or []]
    events += [(_at_sec(v), 2, v) for v in seg.get("visual") or []]
    events.sort(key=lambda e: (e[0], e[1]))
    frame_ts = [float(f.get("t_s") or 0) for f in seg_frames]
    upper_by_file = {}
    for i, f in enumerate(seg_frames):
        upper_by_file[f.get("file")] = (
            frame_ts[i + 1] if i + 1 < len(frame_ts)
            else (rng_e if rng_e is not None else frame_ts[i] + 30.0)
        )
    return events, upper_by_file


def frame_sentences(sec, hi, asr_segs):
    """帧显示区间 [sec, hi) 内完整转写的原句(带 mm:ss)。"""
    out = []
    for s in asr_segs or []:
        t = float(s.get("start") or 0)
        if sec <= t < hi:
            out.append(f"{clock(t, short=True)} {s.get('text') or ''}".strip())
    return out


_PLAYER_JS = """<script>
(function(){
var player=document.getElementById('player'),vid=player.querySelector('video'),
    ptime=document.getElementById('ptime'),pfloat=document.getElementById('pfloat');
function show(p){player.hidden=!p;pfloat.hidden=p;}
vid.onclick=function(){player.classList.toggle('big');};
function fmt(s){s=Math.max(0,Math.floor(s));return Math.floor(s/60)+':'+('0'+s%60).slice(-2);}
function seek(t){if(player.hidden)show(true);try{vid.currentTime=t;}catch(e){}}
document.getElementById('pclose').onclick=function(){show(false);try{localStorage.setItem('vm-player-closed','1');}catch(e){}};
document.getElementById('psmall').onclick=function(){player.hidden=true;pfloat.hidden=false;};
pfloat.onclick=function(){show(true);};
document.querySelectorAll('a.ts').forEach(function(a){
  a.onclick=function(){seek(parseFloat(a.dataset.t));};
});
vid.addEventListener('error',function(){show(false);});
vid.addEventListener('timeupdate',function(){
  ptime.textContent=fmt(vid.currentTime)+' / '+fmt(vid.duration);
  var cur=null,best=-1;
  document.querySelectorAll('a.ts').forEach(function(a){
    var t=parseFloat(a.dataset.t);
    if(t<=vid.currentTime+0.5&&t>best){best=t;cur=a;}
  });
  document.querySelectorAll('.item.playing').forEach(function(e){e.classList.remove('playing');});
  if(cur){var p=cur.closest('.item');if(p)p.classList.add('playing');}
});
try{if(localStorage.getItem('vm-player-closed')==='1')show(false);}catch(e){}
})();
</script>"""


def _clean_url(url):
    """去掉分享链接里的 trackid/spm/vd_source 等跟踪参数,只留干净的视频地址。"""
    s = str(url or "").strip()
    if not s:
        return ""
    from urllib.parse import urlparse, urlunparse

    p = urlparse(s)
    q = [(k, v) for k, v in (tuple(x.split("=", 1)) for x in p.query.split("&") if x) if k.lower() not in ("trackid", "spm_id_from", "vd_source")]
    return urlunparse((p.scheme, p.netloc, p.path, p.params, "&".join(f"{k}={v}" for k, v in q), ""))


def write_html(path, payload, asr, meta, frames, name):
    """自包含 HTML 阅读版:悬停气泡字体可控(md 的 title 气泡字体由渲染器决定,改不了)。"""
    import html as _h

    esc = _h.escape
    asr_segs = asr.get("segments") or []
    # html 与视频/缩略图同目录,引用一律相对路径
    video_rel = None
    for cand in ("video.mp4", "video.webm"):
        if os.path.isfile(os.path.join(os.path.dirname(path), cand)):
            video_rel = cand
            break
    out = [
        '<!DOCTYPE html><html lang="zh"><head><meta charset="utf-8">',
        f"<title>{esc(payload['title'] or '未命名')}</title>",
        "<style>",
        'body{font-family:-apple-system,"PingFang SC","Microsoft YaHei",sans-serif;max-width:960px;margin:24px auto;padding:0 20px;line-height:1.75;color:#222}',
        "h1{font-size:26px}h2{font-size:20px;margin-top:28px}h3{font-size:17px;margin-top:24px}",
        ".meta{color:#666;font-size:13px}.meta a{color:#666}",
        ".frame{position:relative;display:inline-block;margin:6px 0}",
        ".frame img{width:480px;border-radius:6px;display:block}",
        ".frame .tip{display:none;position:absolute;left:100%;top:0;margin-left:12px;z-index:10;background:#fff;color:#222;border:1px solid #ddd;line-height:1.7;padding:10px 14px;border-radius:8px;width:440px;box-shadow:0 4px 16px rgba(0,0,0,.12)}",
        ".frame:hover .tip{display:block}",
        ".item{margin:4px 0}.item .t{color:#888;font-family:monospace}",
        ".voice .t{color:#266ef1}.screen .t{color:#0f8a4d}",
        ".item.playing{background:#eef4ff;border-radius:6px}",
        "a.ts{color:inherit;text-decoration:none;border-bottom:1px dashed #bbb;cursor:pointer}",
        "a.ts:hover{color:#266ef1;border-bottom-color:#266ef1}",
        "#player{position:fixed;right:16px;bottom:16px;z-index:50;width:260px;background:#111;border-radius:10px;overflow:hidden;box-shadow:0 6px 24px rgba(0,0,0,.35);transition:width .15s ease}",
        "#player video{width:100%;display:block;cursor:pointer}",
        "#player.big{width:min(880px,calc(100vw - 32px))}",
        "#player .bar{display:flex;align-items:center;gap:8px;padding:4px 8px;background:#111;color:#ccc;font-size:12px}",
        "#player .bar .grow{flex:1}",
        "#player button{background:none;border:1px solid #555;color:#ccc;border-radius:6px;padding:1px 8px;cursor:pointer;font-size:12px}",
        "#player button:hover{border-color:#999;color:#fff}",
        "#pfloat{position:fixed;right:16px;bottom:16px;z-index:50;width:44px;height:44px;border-radius:50%;background:#111;color:#fff;border:none;font-size:18px;cursor:pointer;box-shadow:0 4px 14px rgba(0,0,0,.35)}",
        "[hidden]{display:none!important}",
        "</style></head><body>",
    ]
    if video_rel:
        out.append(
            f'<div id="player" hidden><video controls preload="metadata" src="{esc(video_rel)}"></video>'
            '<div class="bar"><span class="grow" id="ptime">--:--</span><button id="psmall" title="缩小">–</button>'
            '<button id="pclose" title="关闭">×</button></div></div>'
            '<button id="pfloat" title="打开播放器" hidden>▶</button>'
        )
    out.append(f"<h1>{esc(payload['title'] or '未命名')}</h1>")
    src = _clean_url(payload.get("url"))
    meta_line = (f'<a href="{esc(src)}" target="_blank" rel="noopener">{esc(src)}</a>' if src else "")
    out.append(
        f"<p class=\"meta\">{meta_line} · "
        f"{esc(str(payload.get('channel')))} · {esc(str(payload.get('duration_clock')))}</p>"
    )
    out.append(f"<h2>总述</h2><p>{esc(payload.get('overview') or '')}</p>")
    if payload.get("takeaways"):
        out.append("<h2>最重要的结论</h2><ul>" + "".join(f"<li>{esc(t)}</li>" for t in payload["takeaways"]) + "</ul>")
    out.append("<h2>分段纪要</h2>")

    def ts(sec, label):
        """时间戳:视频在就做成可点跳的链接,否则纯文本。"""
        text = esc(label)
        if not video_rel:
            return text
        return f'<a class="ts" data-t="{sec:.0f}" role="button">{text}</a>'

    for seg in payload.get("segments") or []:
        rng = seg.get("range") or {}
        sec0 = float(rng.get("start_s") or 0)
        out.append(f"<h3>{ts(sec0, str(rng.get('clock') or ''))} {esc(str(seg.get('topic') or ''))}</h3>")
        events, upper_by_file = seg_flow(seg, frames)
        for sec, rank, obj in events:
            if rank == 0:
                sents = frame_sentences(sec, upper_by_file.get(obj.get("file"), sec + 30.0), asr_segs)
                tip = "<br>".join(esc(s) for s in sents) or "(该帧区间无对应转写)"
                out.append(
                    f"<span class=\"frame\"><img src=\"frames/thumb/{esc(obj.get('file'))}\" "
                    f"alt=\"{esc(str(obj.get('clock') or ''))}\"><span class=\"tip\">{tip}</span></span>"
                )
            else:
                cls, lab = ("voice", "语音") if rank == 1 else ("screen", "画面")
                at = obj.get("at") or clock(obj.get("at_s", 0), short=True)
                out.append(
                    f"<p class=\"item {cls}\"><span class=\"t\">{lab} {ts(sec, str(at))}</span> "
                    f"{esc(obj.get('text') or '')}</p>"
                )
    out.append("</body></html>")
    if video_rel:
        out.append(_PLAYER_JS)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(out))


def write_markdown(path, payload, asr, meta, frames):
    lines = []
    add = lines.append
    add(f"# {payload['title'] or '未命名视频'}")
    add("")
    add(f"- 来源: {payload['url']}")
    add(f"- 作者: {payload['channel']}   时长: {payload['duration_clock']}")
    add(f"- 语音转写: 本地 {payload['asr'].get('model')},用 {payload['asr'].get('elapsed_s')}s,实时率 {payload['asr'].get('rtf')}")
    add(f"- 画面理解: 局域网端点 {payload['vision'].get('endpoint')} 上的 {payload['vision'].get('model')}")
    add(f"- 抽帧: 每 {payload['vision'].get('frames_step_s')}s 一帧,宽度 {payload['vision'].get('scale_width')},共 {payload['vision'].get('frames_total')} 帧")
    add(f"- 端点调用: {payload['vision'].get('calls')} 次(含重跑段),输入 token 合计 {payload['vision'].get('prompt_tokens_total')}")
    add("")
    add("## 总述")
    add("")
    add(payload.get("overview") or "(总述生成失败)")
    add("")
    add("## 最重要的结论")
    add("")
    for item in payload.get("takeaways") or []:
        add(f"- {item}")
    add("")
    add("## 章节时间线")
    add("")
    add("| 时间 | 主题 | 要点数 |")
    add("| --- | --- | --- |")
    for ch in payload.get("chapters") or []:
        add(f"| {ch.get('at')} | {ch.get('topic')} | {ch.get('points')} |")
    add("")
    add("## 分段纪要")
    add("")
    for seg in payload.get("segments") or []:
        rng = seg.get("range") or {}
        add(f"### {rng.get('clock')} {seg.get('topic')}")
        add("")
        events, upper_by_file = seg_flow(seg, frames)
        asr_segs = asr.get("segments") or []
        for sec, rank, obj in events:
            if rank == 0:
                hi = upper_by_file.get(obj.get("file"), sec + 30.0)
                tip = " ｜ ".join(frame_sentences(sec, hi, asr_segs))
                tip = tip.replace('"', "'").replace("(", "（").replace(")", "）").replace("\n", " ")
                if len(tip) > 1200:
                    tip = tip[:1200] + "…"
                title = f' "{tip}"' if tip else ""
                add("")
                add(f"![{obj.get('clock') or ''}](frames/thumb/{obj.get('file')}{title})")
                add("")
            elif rank == 1:
                add(f"- 语音 `{obj.get('at') or clock(obj.get('at_s', 0), short=True)}` {obj.get('text')}")
            else:
                add(f"- 画面 `{obj.get('at') or clock(obj.get('at_s', 0), short=True)}` {obj.get('text')}")
        add("")
        if seg.get("unclear"):
            add("**这段还看不清的地方**")
            add("")
            for note in seg["unclear"]:
                add(f"- {note}")
            add("")
    add("## 术语表")
    add("")
    add("| 术语 | 说明 |")
    add("| --- | --- |")
    for term, note in sorted((payload.get("glossary") or {}).items()):
        add(f"| {term} | {note or '素材中未给出解释'} |")
    add("")
    add("## 未能确认的点(汇总)")
    add("")
    for row in payload.get("unclear") or []:
        add(f"- {row.get('at')}: {row.get('note')}")
    add("")
    add("## 局限说明")
    add("")
    add(f"- 画面分辨率来自在线抓取(约 {meta.get('resolution')}),抽帧宽度 {payload['vision'].get('scale_width')},所以小字号代码、密集公式、快速操作会被压平或整段跳过,这属于抽帧密度与源分辨率的极限,不是模型漏看。")
    add(f"- 抽帧间隔 {payload['vision'].get('frames_step_s')}s:两段画面之间发生的事情不在纪要里,想知道细节就调小 VM_FRAME_STEP 或用该时间戳去原片核对。")
    add("- 关键帧是去重保留帧的 640px 缩略图(frames/thumb/),段内与语音/画面文本按时间顺序图文混排;语音/画面前缀区分信息源,原图在 frames/ 按抽帧宽度保存。")
    add("- 关键帧缩略图悬停气泡(md 的 title 属性)与 HTML 版悬停气泡的内容都是该帧显示区间(本帧时刻到下一帧时刻)内完整转写的原句;md 气泡字体由渲染器决定改不了,HTML 版气泡在图片右侧、字体与正文一致。")
    add(f"- 语音行自带 mm:ss,画面行自带抽帧时刻;两者都指向同一条绝对时间轴,可直接跳转原片复核。")
    add(f"- 视觉端点只吃图,不会替你把看不清的幻灯片补全,所以 unclear 是特性不是缺陷。")
    if not (asr.get("segments") or []):
        add("- 本条转写为空(无人声或纯音乐),纪要只含画面信息,没有语音行。")
    add("")
    add("## 附录:带时间戳的完整转写")
    add("")
    add("```text")
    for seg in asr.get("segments") or []:
        add(f"[{clock(seg['start'], short=True)}] {seg['text']}")
    add("```")
    add("")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))


if __name__ == "__main__":
    main()
