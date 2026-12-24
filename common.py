import base64
import json
import mimetypes
import os
import re
import subprocess
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))


def load_env(path=None):
    # nohup/launchd 起的裸环境 PATH 很窄:补 pip/uv --user 工具(~/.local/bin)与 brew 工具
    # (/opt/homebrew/bin 等)。ffmpeg/yt-dlp 全靠这里进 PATH,子进程继承后才能找到。
    paths = os.environ.get("PATH", "").split(os.pathsep)
    for extra in (
        os.path.expanduser("~/.local/bin"),
        "/opt/homebrew/bin",
        "/usr/local/bin",
    ):
        if os.path.isdir(extra) and extra not in paths:
            paths.append(extra)
    os.environ["PATH"] = os.pathsep.join(paths)
    path = path or os.path.join(HERE, "pipeline.env")
    if not os.path.isfile(path):
        return
    for raw in open(path, encoding="utf-8"):
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        os.environ.setdefault(key.strip(), val.strip())


def env(key, default=None):
    val = os.environ.get(key)
    if val is None or val == "":
        return default if default is not None else ""
    return val


def num(key, default):
    return float(env(key, str(default)))


def _col_width(ch):
    """显示宽度粗算:CJK/全角算 2 列,其余 1 列。"""
    return 2 if ord(ch) > 0x2e7f else 1


def short_dir_name(title, channel="", limit=48):
    """标题 → 精简目录名:去频道后缀、净化文件系统麻烦字符、按显示宽度截断。"""
    raw = re.sub(r"\s+", " ", str(title or "")).strip()
    # "标题 - 频道名…"式的尾部后缀:最后一段分隔符后以频道名开头就整段去掉。
    # 必须在净化之前做——净化会把 "|" 换成空格," | " 分支就永远匹配不上了
    ch = re.sub(r"\s+", " ", str(channel or "")).strip().lower()
    if ch:
        for sep in (" - ", " | ", " – ", " — "):
            pos = raw.lower().rfind(sep)
            if pos > 0 and raw[pos + len(sep) :].lower().startswith(ch):
                raw = raw[:pos].rstrip(" -|–—")
                break
    safe = re.sub(r'[\x00-\x1f\x7f/\\:*?"<>|]', " ", raw)
    safe = re.sub(r"\s+", " ", safe).strip()
    safe = safe.strip(" .")
    if not safe:
        return ""
    used, cut = 0, None
    for i, chx in enumerate(safe):
        used += _col_width(chx)
        if used > limit:
            cut = i
            break
    if cut is None:
        return safe
    head = safe[:cut]
    # 截断点附近正好有空格就退到空格处,别把英文单词拦腰切断
    sp = head.rfind(" ")
    if sp != -1 and cut - sp <= 12:
        head = head[:sp]
    return head.rstrip(" -|–—") + "…"


def work_dir_name(root, meta, url):
    """视频工作目录名:精简标题;同一视频(id 相同)直接复用已有目录,不同视频同名时追加短 id 防撞。"""
    vid = str(meta.get("id") or "")
    # 同一视频的目录已存在就直接用(目录名可能是旧版规则生成的,重跑不该另起炉灶)
    if vid:
        try:
            for name in os.listdir(root):
                meta_path = os.path.join(root, name, "video.json")
                if not os.path.isfile(meta_path):
                    continue
                try:
                    old = read_json(meta_path, {})
                except ValueError:
                    continue  # 正在写入的半截 json,跳过
                if str(old.get("id") or "") == vid:
                    return os.path.join(root, name)
        except OSError:
            pass
    safe = short_dir_name(meta.get("title"), meta.get("uploader") or meta.get("channel") or "")
    if not safe:
        safe = re.sub(r"[^A-Za-z0-9._-]", "_", vid or "video")[:40]
    cand = os.path.join(root, safe)
    if os.path.isdir(cand):
        try:
            old_id = str(read_json(os.path.join(cand, "video.json"), {}).get("id") or "")
        except ValueError:
            old_id = ""
        # 只有"确实登记过别的视频"才防撞;失败运行留下的空目录直接复用,否则名字会莫名多一串 ID
        if old_id and old_id != vid:
            safe = f"{safe}_{(vid or 'video')[:8]}"
    return os.path.join(root, safe)


def sh(args, cwd=None, quiet=False, stdin=None, timeout=None):
    cmd = [str(a) for a in args]
    try:
        proc = subprocess.run(cmd, cwd=cwd, capture_output=True, input=stdin, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise SystemExit(f"命令执行超时({timeout}s): {' '.join(cmd)}")
    if proc.returncode != 0 and not quiet:
        err = proc.stderr.decode("utf-8", errors="replace")
        raise SystemExit(f"命令执行失败: {' '.join(cmd)}\n{err[-1500:]}")
    return proc


def clock(sec, short=False):
    sec = max(0.0, float(sec))
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = sec % 60
    if short:
        s = int(s)
        return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"
    return f"{h}:{m:02d}:{s:05.2f}" if h else f"{m:02d}:{s:05.2f}"


def clean_url(url):
    """分享/推荐链接去跟踪参数(trackid/spm/vd_source)与尾斜杠:
    同一视频的不同入口归一化成同一个地址,POST 算 job id 时据此合并重复提交。"""
    s = str(url or "").strip()
    if not s:
        return ""
    from urllib.parse import urlparse, urlunparse

    p = urlparse(s)
    q = [(k, v) for k, v in (tuple(x.split("=", 1)) for x in p.query.split("&") if x) if k.lower() not in ("trackid", "spm_id_from", "vd_source")]
    path = p.path.rstrip("/") or p.path
    return urlunparse((p.scheme, p.netloc, path, p.params, "&".join(f"{k}={v}" for k, v in q), ""))


def read_json(path, default=None):
    if not os.path.isfile(path):
        return default
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def write_json(path, obj):
    # tmp+replace 原子写:崩在写一半只留 .tmp,正式文件永远是完整的
    # ("文件存在=内容完整",续跑与进度探测都靠这条铁律)
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = os.path.abspath(path) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def data_uri(path):
    mime = mimetypes.guess_type(path)[0] or "image/jpeg"
    with open(path, "rb") as fh:
        return f"data:{mime};base64,{base64.b64encode(fh.read()).decode()}"


def _json_slice(text):
    """从文本里取出第一个完整 JSON 对象的切片;失败抛 ValueError。"""
    start = text.find("{")
    if start < 0:
        raise ValueError("回复里没有 JSON 对象")
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    raise ValueError("JSON 没有闭合")


def _repair_json(text):
    """模型偶尔吐坏 JSON:串内裸引号、尾逗号、相邻对象间缺逗号。严格解析失败后才用。"""
    out = []
    in_str = False
    esc = False
    for i, ch in enumerate(text):
        if in_str:
            if esc:
                esc = False
                out.append(ch)
            elif ch == "\\":
                esc = True
                out.append(ch)
            elif ch == '"':
                j = i + 1
                while j < len(text) and text[j] in " \t\r\n":
                    j += 1
                # 后面跟结构符才算字符串收尾,否则是串内裸引号,转义它
                if j >= len(text) or text[j] in ",}]:":
                    in_str = False
                    out.append(ch)
                else:
                    out.append('\\"')
            else:
                out.append(ch)
        else:
            if ch == '"':
                in_str = True
            out.append(ch)
    text = "".join(out)
    text = re.sub(r",(\s*[}\]])", r"\1", text)
    text = re.sub(r"}(\s*){", r"},\1{", text)
    return text


def parse_json(text):
    """从模型回复里取出第一个完整的 JSON 对象;严格解析失败先试宽松恢复。"""
    try:
        return json.loads(_json_slice(text), strict=False)
    except ValueError:
        return json.loads(_json_slice(_repair_json(text)), strict=False)


class Endpoint:
    """OpenAI 兼容的多模态推理端点(需支持图像输入)。"""

    def __init__(self, base=None, model=None, key=None, timeout=None):
        load_env()
        self.base = (base or env("VM_ENDPOINT", "http://localhost:1234/v1")).rstrip("/")
        self.model = model or env("VM_MODEL", "RadixArk/Qwen3.8-Flash-Next-NVFP4")
        self.key = key or env("VM_API_KEY", "")
        self.timeout = int(env("VM_TIMEOUT", "900"))
        self.calls = 0
        self.prompt_units = 0
        # 推理模型默认会把输出预算花在链式推理上,纪要这种任务只要抄要点,所以按环境关掉它
        self.off_thinking = env("VM_DISABLE_THINKING", "1") == "1"
        self.last = {}

    def chat(self, content, max_tokens=1500, temperature=0.2, retries=4):
        payload = {
            "model": self.model,
            "messages": [{"role": "user", "content": content}],
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": False,
        }
        if self.off_thinking:
            payload["chat_template_kwargs"] = {"enable_thinking": False}
        body = json.dumps(payload).encode("utf-8")
        last = None
        for attempt in range(retries):
            req = urllib.request.Request(
                self.base + "/chat/completions", data=body, headers={"Content-Type": "application/json"}
            )
            if self.key:
                req.add_header("Authorization", f"Bearer {self.key}")
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    j = json.load(resp)
                self.calls += 1
                usage = j.get("usage") or {}
                self.prompt_units += int(usage.get("prompt_tokens") or 0)
                self.last = {
                    "prompt_tokens": usage.get("prompt_tokens"),
                    "completion_tokens": usage.get("completion_tokens"),
                    "reasoning_tokens": usage.get("reasoning_tokens"),
                    "finish_reason": j["choices"][0].get("finish_reason"),
                }
                return (j["choices"][0]["message"]["content"] or "").strip()
            except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError, KeyError) as err:
                last = err
                detail = ""
                if isinstance(err, urllib.error.HTTPError):
                    try:
                        detail = err.read().decode("utf-8", "replace")[:300]
                    except Exception:
                        detail = ""
                print(f"  ! 端点第 {attempt + 1} 次失败: {type(err).__name__} {err} {detail}", flush=True)
                if attempt + 1 < retries:
                    time.sleep(6 * (attempt + 1))
        raise SystemExit(f"端点调用最终失败: {last}")
