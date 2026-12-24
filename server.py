"""给浏览器插件用的本地小服务:收视频地址 -> 起流水线 -> 回报进度 -> 送纪要。

只用标准库,不进 requirements;跑法: .venv/bin/python3 server.py  (默认 127.0.0.1:8790)
用 venv 的解释器跑,流水线子进程才带 numpy/av 等依赖。
真正的重活还是 batch.py 干的,这里只做排队、进度探测和产物投递。
"""
import argparse
import fnmatch
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from common import HERE, clean_url, env, load_env, read_json, sh, write_json

STATE_FILE = os.path.join(HERE, ".server-state.json")
LOG_DIR = os.path.join(HERE, ".job-logs")
META_DIR = os.path.join(HERE, ".job-meta")
TRASH_DIR = os.path.expanduser("~/video-minutes/.trash")
STAGES = ["fetch", "frames", "asr", "vlm", "report"]
STAGE_CN = {"fetch": "取片", "frames": "抽帧", "asr": "转写", "vlm": "视觉纪要", "report": "汇总"}


def work_root():
    """生效的产物目录:插件里的覆盖优先,否则 pipeline.env / 默认值。"""
    ov = (store.config.get("overrides") or {}).get("VM_WORK_ROOT")
    return os.path.expanduser(ov or env("VM_WORK_ROOT", "~/video-minutes"))


def alt_roots():
    """换过目录后旧产物还在老地方,列纪要/取文件时要回退去找。"""
    root = work_root()
    return [r for r in (store.config.get("alt_roots") or []) if r != root]


class Store:
    """任务表落盘,进程重启后插件还能看到历史任务。"""

    def __init__(self):
        self.lock = threading.Lock()
        self.jobs = []
        self.config = {}
        try:
            with open(STATE_FILE, encoding="utf-8") as fh:
                data = json.load(fh)
            self.jobs = data.get("jobs") or []
            self.config = data.get("config") or {}
        except (OSError, ValueError):
            pass

    def save(self):
        tmp = STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"jobs": self.jobs, "config": self.config}, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, STATE_FILE)

    def add(self, job):
        with self.lock:
            self.jobs.insert(0, job)
            del self.jobs[200:]
            self.save()

    def update(self, job_id, **fields):
        with self.lock:
            for job in self.jobs:
                if job["id"] == job_id:
                    job.update(fields)
                    break
            self.save()

    def get(self, job_id):
        with self.lock:
            return next((j for j in self.jobs if j["id"] == job_id), None)

    def remove(self, job_id):
        with self.lock:
            job = next((j for j in self.jobs if j["id"] == job_id), None)
            self.jobs = [j for j in self.jobs if j["id"] != job_id]
            self.save()
        trash_job(job_id, (job or {}).get("work"), job)

    def replace(self, job):
        """同 URL 重提时原地替换旧记录,任务表里不留同 id 的第二条。"""
        with self.lock:
            for i, j in enumerate(self.jobs):
                if j["id"] == job["id"]:
                    self.jobs[i] = job
                    break
            else:
                self.jobs.insert(0, job)
            self.save()

    def reset(self, job_id):
        """重试前把任务记录复位成刚入队的样子,进度条与报错不带到下一轮。"""
        with self.lock:
            for job in self.jobs:
                if job["id"] == job_id:
                    job.update(
                        status="queued",
                        message="排队中",
                        stages={s: False for s in STAGES},
                        elapsed_s=0,
                        created_at=time.time(),
                        started_at=0.0,
                        pid=None,
                        work=None,
                        minutes={},
                        log_tail=None,
                        exit_code=None,
                        finished_at=None,
                        video_id=None,
                    )
                    break
            self.save()

    def clear_finished(self):
        """清空只动已结束的;在跑的删了记录会让流水线成孤儿,留着。"""
        with self.lock:
            gone = [j for j in self.jobs if j["status"] not in ("queued", "running")]
            self.jobs = [j for j in self.jobs if j["status"] in ("queued", "running")]
            self.save()
        for job in gone:
            trash_job(job["id"], job.get("work"), job)
        return len(gone)


store = Store()
# 任务 id -> 流水线进程,取消任务要靠它
procs = {}
procs_lock = threading.Lock()


def trash_job(job_id, work, job=None):
    """删除任务时把工作目录、日志与任务记录移进回收站(.trash),不真删,可找回。"""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dest = os.path.join(TRASH_DIR, f"{stamp}-{job_id}")
    os.makedirs(TRASH_DIR, exist_ok=True)
    if work and os.path.isdir(work):
        try:
            shutil.move(work, os.path.join(dest, os.path.basename(work)))
        except (OSError, shutil.Error):
            pass
    log = os.path.join(LOG_DIR, job_id + ".log")
    if os.path.isfile(log):
        try:
            shutil.move(log, os.path.join(dest, os.path.basename(log)))
        except (OSError, shutil.Error):
            pass
    if job:
        try:
            write_json(os.path.join(dest, "job.json"), job)
        except OSError:
            pass


def list_trash():
    """回收站里的条目:每个 .trash/<时间戳>-<id>/ 目录一项。"""
    if not os.path.isdir(TRASH_DIR):
        return []
    rows = []
    for entry in os.listdir(TRASH_DIR):
        path = os.path.join(TRASH_DIR, entry)
        if not os.path.isdir(path):
            continue
        # 目录里第一个含 minutes.html 的子目录就是纪要文件夹
        name = ""
        for sub in os.listdir(path):
            if os.path.isfile(os.path.join(path, sub, "minutes.html")):
                name = sub
                break
        rows.append({"id": entry, "name": name, "mtime": os.path.getmtime(path)})
    rows.sort(key=lambda r: -r["mtime"])
    return rows


def entry_ok(entry):
    """回收站条目名来自 .trash 真实目录名,带空格/中文都正常;只挡路径分隔符与点段。"""
    return bool(entry) and entry not in (".", "..") and "/" not in entry and "\\" not in entry


def trash_restore(entry):
    """把回收站里的纪要文件夹与任务记录移回:文件夹回产物根目录,记录回任务表。"""
    if not entry_ok(entry):
        return False
    src = os.path.join(TRASH_DIR, entry)
    if not os.path.isdir(src):
        return False
    moved = False
    restored_name = ""
    for sub in os.listdir(src):
        if os.path.isfile(os.path.join(src, sub, "minutes.html")):
            dst = os.path.join(work_root(), sub)
            if os.path.exists(dst):
                return False
            shutil.move(os.path.join(src, sub), dst)
            moved = True
            restored_name = sub
    job_file = os.path.join(src, "job.json")
    restored_job = os.path.isfile(job_file)
    if os.path.isfile(job_file):
        try:
            job = read_json(job_file, {})
        except ValueError:
            job = {}
        if job.get("id"):
            # 还原的任务标记为已完成,产物路径指向移回后的位置
            job["status"] = "done"
            job["work"] = os.path.join(work_root(), restored_name) if moved else job.get("work")
            store.add(job)
    # 日志也一起放回
    for f in os.listdir(src):
        if f.endswith(".log"):
            try:
                shutil.move(os.path.join(src, f), os.path.join(LOG_DIR, f))
            except (OSError, shutil.Error):
                pass
    # 还原完成后回收站条目本身要消失,不留空壳(job.json 已消费,残日志随条目清掉)
    shutil.rmtree(src, ignore_errors=True)
    return moved or restored_job


def trash_purge(entry):
    """真删回收站里的某个条目。"""
    if not entry_ok(entry):
        return False
    src = os.path.join(TRASH_DIR, entry)
    if not os.path.isdir(src):
        return False
    shutil.rmtree(src, ignore_errors=True)
    return True


def trash_minutes(name):
    """按纪要文件夹名删除:目录移进回收站,同名任务记录一并清掉。"""
    if not re.fullmatch(r"[^/\\]+", name):
        return False
    src = None
    for root in [work_root()] + alt_roots():
        cand = os.path.join(root, name)
        if os.path.isdir(cand) and os.path.isfile(os.path.join(cand, "minutes.html")):
            src = cand
            break
    if not src:
        return False
    job = next((j for j in store.jobs if (j.get("minutes") or {}).get("name") == name), None)
    job_id = (job or {}).get("id") or name
    trash_job(job_id, src, job)
    if job:
        with store.lock:
            store.jobs = [j for j in store.jobs if j.get("id") != job.get("id")]
            store.save()
    return True


def kill_job(job_id):
    with procs_lock:
        proc = procs.get(job_id)
    if not proc or proc.poll() is not None:
        return False
    # batch.py 会再起 fetch/asr/vlm 子进程,杀进程组才不留孤儿
    try:
        os.killpg(os.getpgid(proc.pid), 15)
    except (ProcessLookupError, PermissionError):
        proc.terminate()
    return True


def reconcile_stale_jobs():
    """启动对账:上一轮进程留下的 queued/running 记录,拿 pid 核实——
    活着且 args 真是 batch.py 就杀进程组(pid 可能已被复用,ps 核对一下),
    无论死活一律标 error,重试/删除通道重新接上。"""
    for job in list(store.jobs):
        if job.get("status") not in ("queued", "running"):
            continue
        pid = job.get("pid")
        if pid:
            try:
                out = subprocess.run(
                    ["ps", "-p", str(pid), "-o", "args="], capture_output=True, text=True, timeout=5
                ).stdout
                if "batch.py" in out:
                    os.killpg(os.getpgid(pid), 15)
            except (subprocess.SubprocessError, OSError, ValueError):
                pass
        store.update(
            job["id"],
            status="error",
            message="服务重启过,任务被对账停掉,可重试或删除",
            finished_at=time.time(),
            pid=None,
        )


def inside(root, path):
    """目录穿越防护:规范化后必须仍在 root 之内。"""
    root = os.path.realpath(root)
    path = os.path.realpath(path)
    return path == root or path.startswith(root + os.sep)


def probe(work):
    """按工作目录里落盘的产物推阶段进度(流水线每阶段都是先落盘再算完成)。"""
    done = []
    if os.path.isfile(os.path.join(work, "video.json")):
        done.append("fetch")
    if os.path.isfile(os.path.join(work, "frames", "frames.json")):
        done.append("frames")
    if os.path.isfile(os.path.join(work, "asr.json")):
        done.append("asr")
    seg_dir = os.path.join(work, "segments")
    if os.path.isdir(seg_dir) and glob_count(seg_dir, "seg_*.json") > 0:
        done.append("vlm")
    if os.path.isfile(os.path.join(work, "minutes.md")):
        done.append("report")
    return done


def glob_count(directory, pattern):
    # 之前用 re.fullmatch 配 "seg_*.json":re 的 * 不是通配符,永远数出 0,
    # 导致插件里「视觉」进度格从不亮
    return len([n for n in os.listdir(directory) if fnmatch.fnmatch(n, pattern)])


def resolve_work(root, vid):
    """按 video.json 里登记的 id 找回流水线真正建的工作目录。

    目录名来自视频标题,而标题要等 fetch 跑完才有,所以不能提前算;
    预算一次然后盯着它看会永远看不到产物。
    """
    if not vid:
        return None
    try:
        names = os.listdir(root)
    except OSError:
        return None
    for name in names:
        path = os.path.join(root, name)
        meta = os.path.join(path, "video.json")
        if not os.path.isdir(path) or not os.path.isfile(meta):
            continue
        data = read_json(meta, {})
        if str(data.get("id") or "") == str(vid):
            return path
    return None


def minutes_of(work, root=None):
    """终稿与视频同在工作目录下:<work>/minutes.md 与 minutes.html。"""
    name = os.path.basename(work)
    md = os.path.join(work, "minutes.md")
    html = os.path.join(work, "minutes.html")
    return {"name": name, "md": md if os.path.isfile(md) else None, "html": html if os.path.isfile(html) else None}


def list_minutes(limit=60):
    rows, seen = [], set()
    for root in [work_root()] + alt_roots():
        if not os.path.isdir(root):
            continue
        for name in os.listdir(root):
            path = os.path.join(root, name)
            html = os.path.join(path, "minutes.html")
            if not os.path.isdir(path) or not os.path.isfile(html) or name in seen:
                continue
            seen.add(name)
            rows.append({"name": name, "mtime": os.path.getmtime(html), "size": os.path.getsize(html)})
    rows.sort(key=lambda r: -r["mtime"])
    return rows[:limit]


def supersede_dupes(job_id, vid, created_at):
    """同视频 URL 变体重复提交的对账:归一化拦不住的变体(p=、短链、m 站)
    在这里兜底——还有 queued/running 的同 video_id 记录且 created_at 更早,
    就是被后到的顶替对象,杀进程标 canceled。判定方向固定"老的让新的",
    两条 worker 同时过检查也不会互杀(只杀比自己早的)。"""
    if not vid:
        return
    for other in list(store.jobs):
        if (
            other["id"] != job_id
            and other.get("video_id") == vid
            and other.get("status") in ("queued", "running")
            and other.get("created_at", 0) < created_at
        ):
            kill_job(other["id"])
            store.update(other["id"], status="canceled", message="同视频重复提交,已被后一次顶替", finished_at=time.time())


def fetch_meta(url):
    """yt-dlp 元数据抓取:cookie 与超时口径和 fetch.py/batch.py 对齐。"""
    pre = ["yt-dlp", "-j", "--no-playlist"]
    if env("VM_COOKIES"):
        pre += ["--cookies", env("VM_COOKIES")]
    return json.loads(sh(pre + [url], timeout=60).stdout.decode())


def worker(job):
    url = job["url"]
    job_id = job["id"]
    # 刚入队就被取消的:worker 线程可能还没跑到 Popen
    if (store.get(job_id) or {}).get("status") == "canceled":
        return
    store.update(job_id, status="running", message="取元数据…", started_at=time.time())
    try:
        meta = fetch_meta(url)
    except SystemExit as err:
        store.update(job_id, status="error", message=f"取元数据失败: {err}")
        return
    vid = str(meta.get("id") or "")
    supersede_dupes(job_id, vid, job["created_at"])
    # 目录中途被改也不影响本任务的进度探测与终稿定位
    root = work_root()
    store.update(
        job_id,
        title=meta.get("title") or url,
        duration=meta.get("duration"),
        channel=meta.get("uploader") or meta.get("uploader_id"),
        site=meta.get("extractor_key"),
        video_id=vid,
    )

    # 抓到的元数据递给 batch/fetch 复用,同一条视频不再抓三遍
    os.makedirs(META_DIR, exist_ok=True)
    meta_path = os.path.join(META_DIR, job_id + ".json")
    write_json(meta_path, meta)
    if (store.get(job_id) or {}).get("status") == "canceled":
        return
    cmd = [sys.executable, os.path.join(HERE, "batch.py"), url, "--meta", meta_path]
    env_extra = {k: str(v) for k, v in (store.config.get("overrides") or {}).items() if v}
    merged = dict(os.environ)
    # launchd/nohup 起的裸环境 PATH 很窄,补上常见工具落点(yt-dlp 在 ~/.local/bin)
    paths = merged.get("PATH", "")
    for extra in (os.path.expanduser("~/.local/bin"), "/opt/homebrew/bin", "/usr/local/bin"):
        if extra not in paths:
            paths = f"{paths}:{extra}"
    merged["PATH"] = paths
    merged.update(env_extra)
    proc = subprocess.Popen(
        cmd, cwd=HERE, env=merged, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True
    )
    with procs_lock:
        procs[job_id] = proc
    store.update(job_id, pid=proc.pid)

    # 跑的过程中也要能看日志:后台线程持续收输出,环形缓冲只留最近 30 行
    lines = []
    lines_lock = threading.Lock()
    # 全量日志落盘,环形缓冲只服务运行中的实时预览
    os.makedirs(LOG_DIR, exist_ok=True)
    log_path = os.path.join(LOG_DIR, job_id + ".log")
    log_fh = open(log_path, "a", encoding="utf-8", errors="replace")

    def drain():
        # 二进制逐行读+容错解码:子任务日志里混进坏字节不能把日志线程炸掉
        for raw in iter(proc.stdout.readline, b""):
            line = raw.decode("utf-8", errors="replace").rstrip("\n")
            if not line.strip():
                continue
            log_fh.write(line + "\n")
            log_fh.flush()
            with lines_lock:
                lines.append(line)
                del lines[:-30]

    threading.Thread(target=drain, daemon=True).start()

    last_save = 0.0
    work = None
    while proc.poll() is None:
        time.sleep(2)
        if (store.get(job_id) or {}).get("status") == "canceled":
            kill_job(job_id)
            break
        work = resolve_work(root, vid)
        elapsed = time.time() - job["started_at"]
        if time.time() - last_save > 1.5:
            done = probe(work) if work else []
            with lines_lock:
                tail_lines = "\n".join(lines[-12:])
            store.update(
                job_id,
                work=work,
                stages={s: (s in done) for s in STAGES},
                elapsed_s=round(elapsed),
                minutes=minutes_of(work, root) if work else {},
                log_tail=tail_lines,
            )
            last_save = time.time()

    with procs_lock:
        procs.pop(job_id, None)
    log_fh.close()
    try:
        os.remove(meta_path)
    except OSError:
        pass
    if (store.get(job_id) or {}).get("status") == "canceled":
        return

    work = resolve_work(root, vid)
    done = probe(work) if work else []
    elapsed = round(time.time() - job["started_at"])
    code = proc.returncode
    ok = code == 0 and "report" in done
    missing = [s for s in STAGES if s not in done]
    minutes = minutes_of(work, root) if work else {}
    store.update(
        job_id,
        status="done" if ok else "error",
        work=work,
        stages={s: (s in done) for s in STAGES},
        elapsed_s=elapsed,
        minutes=minutes,
        exit_code=code,
        message="纪要已生成" if ok else f"停在{'/'.join(STAGE_CN[s] for s in missing) or '未知环节'}(退出码 {code})",
        finished_at=time.time(),
    )


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "video-minutes/1.0"

    def log_message(self, fmt, *args):
        pass

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "content-type")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS, DELETE")
        self.send_header("Cache-Control", "no-store")

    def _send(self, code, body=b"", ctype="application/json; charset=utf-8", extra=None):
        self.send_response(code)
        self._cors()
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8"))
        except ValueError:
            return {}

    def do_OPTIONS(self):
        self._send(204)

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        route, query = parsed.path, urllib.parse.parse_qs(parsed.query)

        if route in ("/ping", "/health"):
            self._json({"ok": True, "work_root": work_root(), "python": sys.version.split()[0], "repo": HERE})
            return
        if route == "/config":
            ov = store.config.get("overrides") or {}
            self._json(
                {
                    "endpoint": env("VM_ENDPOINT"),
                    "model": env("VM_MODEL"),
                    "work_root": work_root(),
                    "overrides": ov,
                    "asr": {"model": env("VM_ASR_MODEL"), "beam": env("VM_ASR_BEAM"), "engine": "whisper.cpp"},
                }
            )
            return
        if route == "/jobs":
            self._json({"jobs": store.jobs})
            return
        if route == "/minutes":
            self._json({"minutes": list_minutes()})
            return
        if route == "/trash":
            self._json({"trash": list_trash()})
            return
        if route.startswith("/file/"):
            return self._serve_minutes_file(route[len("/file/"):])
        if route.startswith("/download/"):
            return self._serve_download(route[len("/download/") :])
        if route.startswith("/jobs/") and route.endswith("/log"):
            job_id = route[len("/jobs/") : -len("/log")]
            if not re.fullmatch(r"[0-9a-f]+", job_id):
                return self._json({"error": "bad job id"}, 400)
            path = os.path.join(LOG_DIR, job_id + ".log")
            if not os.path.isfile(path):
                return self._json({"error": "没有日志"}, 404)
            with open(path, encoding="utf-8", errors="replace") as fh:
                return self._send(200, fh.read().encode("utf-8"), "text/plain; charset=utf-8")
        self._json({"error": "no such route"}, 404)

    def do_POST(self):
        route = urllib.parse.urlparse(self.path).path
        if route == "/jobs":
            return self._post_job()
        if route.startswith("/jobs/") and route.endswith("/retry"):
            return self._post_retry(route[len("/jobs/") : -len("/retry")])
        if route.startswith("/jobs/") and route.endswith("/cancel"):
            return self._post_cancel(route[len("/jobs/") : -len("/cancel")])
        if route == "/config":
            return self._post_config()
        if route.startswith("/trash/") and route.endswith("/restore"):
            entry = urllib.parse.unquote(route[len("/trash/") : -len("/restore")])
            return self._json({"ok": trash_restore(entry)})
        if route.startswith("/trash/"):
            entry = urllib.parse.unquote(route[len("/trash/") :])
            return self._json({"ok": trash_purge(entry)})
        self._json({"error": "no such route"}, 404)

    def do_DELETE(self):
        route = urllib.parse.urlparse(self.path).path
        if route == "/jobs":
            return self._json({"removed": store.clear_finished()})
        if route.startswith("/trash/"):
            entry = urllib.parse.unquote(route[len("/trash/") :])
            return self._json({"ok": trash_purge(entry)})
        if route.startswith("/minutes/"):
            # path 不会自动解 %XX,中文纪要名必须以解码后的形式去匹配目录
            return self._json({"ok": trash_minutes(urllib.parse.unquote(route[len("/minutes/") :]))})
        if not route.startswith("/jobs/"):
            return self._json({"error": "no such route"}, 404)
        job_id = route[len("/jobs/") :]
        if not store.get(job_id):
            return self._json({"error": "没有这个任务"}, 404)
        kill_job(job_id)  # 还在跑的先停进程,再删记录
        store.remove(job_id)
        self._json({"ok": True})

    def _post_config(self):
        # 合并语义:各保存按钮只动自己那几项,传空串等于清除该项
        body = self._body()
        incoming = {k: v for k, v in (body.get("overrides") or {}).items() if re.fullmatch(r"VM_[A-Z0-9_]+", k)}
        ov = store.config.setdefault("overrides", {})
        old_root = work_root()
        for k, v in incoming.items():
            v = (v or "").strip()
            if v:
                ov[k] = v
            else:
                ov.pop(k, None)
        if "VM_WORK_ROOT" in incoming:
            new_root = work_root()
            if new_root != old_root:
                roots = store.config.setdefault("alt_roots", [])
                if old_root not in roots:
                    roots.append(old_root)
            if ov.get("VM_WORK_ROOT"):
                os.makedirs(os.path.expanduser(ov["VM_WORK_ROOT"]), exist_ok=True)
        store.save()
        self._json({"ok": True, "overrides": ov, "work_root": work_root()})

    def _post_job(self):
        body = self._body()
        url = (body.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            return self._json({"error": "需要一个 http/https 视频地址"}, 400)
        # id 按归一化 URL 算:跟踪参数/尾斜杠变体合并成同一条任务
        job_id = hashlib.sha256((clean_url(url) or url).encode("utf-8")).hexdigest()[:16]
        existing = store.get(job_id)
        if existing and existing["status"] in ("queued", "running"):
            return self._json({"id": job_id, "job": existing, "duplicate": True})
        job = {
            "id": job_id,
            "url": url,
            "status": "queued",
            "message": "排队中",
            "title": body.get("title") or url,
            "stages": {s: False for s in STAGES},
            "elapsed_s": 0,
            "created_at": time.time(),
            "started_at": 0.0,
        }
        if existing:
            # 同 id 原地替换,不留第二条记录
            store.replace(job)
        else:
            store.add(job)
        threading.Thread(target=runner_once, args=(job_id,), daemon=True).start()
        self._json({"id": job_id, "job": job})

    def _post_cancel(self, job_id):
        """取消在跑/排队的任务:杀进程、标 canceled,记录与产物目录都留着。
        之后可重试(续跑)也可删除(进回收站)。"""
        job = store.get(job_id)
        if not job:
            return self._json({"error": "没有这个任务"}, 404)
        if job["status"] not in ("queued", "running"):
            return self._json({"error": "这条不在跑"}, 400)
        kill_job(job_id)
        store.update(job_id, status="canceled", message="已取消", finished_at=time.time())
        self._json({"ok": True, "job": store.get(job_id)})

    def _post_retry(self, job_id):
        """失败/已取消的任务原地址重新排队。不删产物:batch.py 按
        "文件在且口径对"续跑,只补缺的部分;补不回来由用户决定删除重生成。"""
        job = store.get(job_id)
        if not job:
            return self._json({"error": "没有这个任务"}, 404)
        if job["status"] in ("queued", "running"):
            return self._json({"error": "这条已经在跑了"}, 400)
        try:
            os.remove(os.path.join(LOG_DIR, job_id + ".log"))
        except OSError:
            pass
        store.reset(job_id)
        threading.Thread(target=runner_once, args=(job_id,), daemon=True).start()
        self._json({"ok": True, "job": store.get(job_id)})

    def _serve_minutes_file(self, rel):
        """当前目录找不到就去历史目录找:换过保存目录后旧纪要的链接不能断。"""
        for root in [work_root()] + alt_roots():
            target = os.path.normpath(os.path.join(root, urllib.parse.unquote(rel)))
            if inside(root, target) and os.path.isfile(target):
                return self._send_bytes(target)
        # 回收站里的纪要也要能预览:扫一遍 .trash 下的条目目录
        rel = urllib.parse.unquote(rel)
        if os.path.isdir(TRASH_DIR):
            for entry in os.listdir(TRASH_DIR):
                target = os.path.normpath(os.path.join(TRASH_DIR, entry, rel))
                if inside(TRASH_DIR, target) and os.path.isfile(target):
                    return self._send_bytes(target)
        return self._json({"error": "文件不存在"}, 404)

    def _serve_download(self, name):
        """把某个视频的整个产物文件夹打成 zip 下载。"""
        name = urllib.parse.unquote(name)
        if not re.fullmatch(r"[^/\\]+", name):
            return self._json({"error": "bad name"}, 400)
        src = None
        for root in [work_root()] + alt_roots():
            cand = os.path.join(root, name)
            if os.path.isdir(cand) and os.path.isfile(os.path.join(cand, "minutes.html")):
                src = cand
                break
        if not src:
            return self._json({"error": "没有这个纪要"}, 404)
        import io
        import zipfile

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for dirpath, _dirs, files in os.walk(src):
                for fn in files:
                    full = os.path.join(dirpath, fn)
                    zf.write(full, os.path.relpath(full, os.path.dirname(src)))
        data = buf.getvalue()
        self._send(
            200,
            data,
            "application/zip",
            extra={
                "Content-Disposition": f'attachment; filename="{urllib.parse.quote(name)}.zip"; filename*=UTF-8\'\'{urllib.parse.quote(name)}.zip',
                "Content-Length": str(len(data)),
            },
        )

    def _send_bytes(self, target):
        ctype = {
            ".html": "text/html; charset=utf-8",
            ".md": "text/markdown; charset=utf-8",
            ".json": "application/json; charset=utf-8",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".png": "image/png",
            ".webp": "image/webp",
        }.get(os.path.splitext(target)[1].lower(), "application/octet-stream")
        with open(target, "rb") as fh:
            data = fh.read()
        self._send(200, data, ctype)


def runner_once(job_id):
    """每条任务单独一个线程,批量并发交给 batch.py 自己的闸。"""
    job = store.get(job_id)
    if not job:
        return
    try:
        worker(job)
    except Exception as err:
        store.update(job_id, status="error", message=f"服务内部错误: {type(err).__name__} {err}")


def main():
    load_env()
    ap = argparse.ArgumentParser(description="video-minutes 本地服务(给浏览器插件用)")
    ap.add_argument("--port", type=int, default=int(env("VM_SERVER_PORT", "8790")))
    ap.add_argument("--host", default=env("VM_SERVER_HOST", "127.0.0.1"))
    args = ap.parse_args()

    root = work_root()
    os.makedirs(root, exist_ok=True)
    reconcile_stale_jobs()
    for tool in ("yt-dlp", "ffmpeg"):
        if not shutil.which(tool):
            print(f"警告: 找不到 {tool},先跑 install.sh 或手动安装", flush=True)

    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"video-minutes 服务: http://{args.host}:{args.port}  产物目录 {root}", flush=True)
    print("插件在扩展设置里填这个地址即可;Ctrl-C 退出", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已退出", flush=True)


if __name__ == "__main__":
    main()