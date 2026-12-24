"""档二:端到端冒烟。

素材不用真视频——ffmpeg 合成 300 秒 testsrc2;ASR 预置假 asr.json(batch 见到就跳);
视觉端点用 http.server 线程当 mock。整条 batch.py 真跑:抽帧→去重→分段视觉→缩略图→总述→md/html。
按文件内顺序执行(后一个测试吃前一个的产物)。
"""
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VENV_PY = os.path.join(REPO, ".venv", "bin", "python")
PYTHON = VENV_PY if os.path.exists(VENV_PY) else sys.executable

TITLE = "端到端测试视频"
VID = "testvid123"
DUR = 300
URL = "https://example.com/watch?v=testvid123"


# ---------- mock 端点 ----------

def seg_json(rng):
    start, end = rng
    at = f"{start // 60:02d}:{start % 60:02d}"
    return {
        "topic": f"主题{start}-{end}",
        "points": [{"at_s": start + d, "at": at, "text": f"要点{start}之一{d}"} for d in (10, 30, 60)],
        "visual": [{"at_s": start, "at": at, "text": f"画面{start}"}],
        "terms": ["术语A"],
        "unclear": [],
    }


SUMMARY = {"overview": "总述内容。" * 20, "takeaways": ["结论一", "结论二"], "glossary": [{"term": "术语A", "note": "说明"}]}


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        body = json.loads(raw)
        parts = body["messages"][0]["content"]
        text = "".join(p.get("text", "") for p in parts if isinstance(p, dict))
        m = re.search(r"本段绝对时间范围 (\d+)s 到 (\d+)s", text)
        if m:
            rng = (int(m.group(1)), int(m.group(2)))
            self.server.calls.append(("seg", rng))
            content = json.dumps(seg_json(rng), ensure_ascii=False)
        else:
            self.server.calls.append(("summary", None))
            content = json.dumps(SUMMARY, ensure_ascii=False)
        resp = json.dumps(
            {"choices": [{"message": {"content": content}, "finish_reason": "stop"}],
             "usage": {"prompt_tokens": 100, "completion_tokens": 50}},
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(resp)))
        self.end_headers()
        self.wfile.write(resp)


class MockEndpoint(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.calls = []
        self.port = self.server_address[1]
        threading.Thread(target=self.serve_forever, daemon=True).start()


# ---------- 场景脚手架 ----------

def run_batch(root, extra_env=None, script="batch.py", args=None):
    env = dict(os.environ)
    env.update(
        {
            "VM_ENDPOINT": f"http://127.0.0.1:{MOCK.port}/v1",
            "VM_MODEL": "test",
            "VM_WORK_ROOT": str(root),
            "VM_FRAME_STEP": "3",
            "VM_FRAME_SCALE": "768",
            "VM_VLM_MAX_TOKENS": "200",
            "VM_REPORT_MAX_TOKENS": "200",
            "VM_DISABLE_THINKING": "1",
            "VM_VISION_GATE": "2",
            "VM_ASR_GATE": "1",
            "VM_DISK_FLOOR_GB": "0",
            "VM_KEEP_MEDIA": "1",
            "VM_ASR_LANG": "zh",
        }
    )
    env.update(extra_env or {})
    cmd = [PYTHON, os.path.join(REPO, script)] + (args or [])
    return subprocess.run(cmd, cwd=REPO, env=env, capture_output=True, text=True, timeout=900)


MOCK = None
WORK = None
ROOT = None


@pytest.fixture(scope="module")
def scene(tmp_path_factory):
    global MOCK, WORK, ROOT
    ROOT = tmp_path_factory.mktemp("vmroot")
    # 合成视频:300 秒 testsrc2,持续有画面变化,喂饱抽帧与去重
    video = ROOT / "video.mp4"
    proc = subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
         f"testsrc2=size=320x180:rate=10:duration={DUR}", "-c:v", "libx264",
         "-preset", "ultrafast", "-crf", "30", "-pix_fmt", "yuv420p", str(video)],
        capture_output=True, text=True, timeout=600,
    )
    assert proc.returncode == 0, proc.stderr[-2000:]

    # 工作目录与完成标记:video.json(fetch 跳过)+ asr.json(asr 跳过)
    WORK = ROOT / TITLE
    WORK.mkdir()
    shutil.copy(video, WORK / "video.mp4")
    from common import write_json

    write_json(str(WORK / "video.json"), {
        "id": VID, "url": URL, "title": TITLE, "channel": "", "duration_s": DUR,
        "duration_clock": "5:00", "video_path": str(WORK / "video.mp4"),
    })
    write_json(str(WORK / "asr.json"), {
        "video_id": VID, "language": "zh", "model": "fake", "device": "gpu",
        "segments": [{"start": i * 10.0, "end": i * 10.0 + 8.0, "text": f"第{i}句转写内容"} for i in range(DUR // 10)],
    })
    meta = ROOT / "meta.json"
    write_json(str(meta), {"id": VID, "title": TITLE, "duration": DUR, "webpage_url": URL, "uploader": ""})

    MOCK = MockEndpoint()
    yield {"root": ROOT, "work": WORK, "meta": str(meta), "ep": f"http://127.0.0.1:{MOCK.port}/v1"}
    MOCK.shutdown()


def seg_files(work):
    d = os.path.join(str(work), "segments")
    return sorted(n for n in os.listdir(d) if re.fullmatch(r"seg_\d+\.json", n)) if os.path.isdir(d) else []


# ---------- 用例(按顺序执行) ----------

def test_01_full_run(scene):
    proc = run_batch(scene["root"], {"VM_SEGMENT_SEC": "120"}, args=[URL, "--meta", scene["meta"]])
    assert proc.returncode == 0, proc.stdout[-3000:] + proc.stderr[-2000:]
    work = scene["work"]
    assert (work / "minutes.md").is_file() and (work / "minutes.html").is_file()
    assert seg_files(work) == ["seg_01.json", "seg_02.json", "seg_03.json"]
    for n in ("seg_01.json", "seg_02.json", "seg_03.json"):
        assert json.loads((work / "segments" / n).read_text())["seg_len"] == 120.0
    logs = sorted(os.listdir(work / "vlm_log"))
    assert logs == ["seg_01.json", "seg_02.json", "seg_03.json"]
    mj = json.loads((work / "minutes.json").read_text())
    # 3 段 × mock 端点每次 100 prompt token,分片合账不虚不丢
    assert mj["vision"]["prompt_tokens_total"] == 300
    assert mj["vision"]["endpoint"].endswith(f":{MOCK.port}/v1")
    assert seg_files(scene["work"]) and os.path.isdir(work / "frames" / "thumb")


def test_02_resume_only_missing_seg(scene):
    (scene["work"] / "segments" / "seg_02.json").unlink()
    MOCK.calls.clear()
    proc = run_batch(scene["root"], {"VM_SEGMENT_SEC": "120"}, args=[URL, "--meta", scene["meta"]])
    assert proc.returncode == 0, proc.stdout[-3000:]
    seg_calls = [c for c in MOCK.calls if c[0] == "seg"]
    assert seg_calls == [("seg", (120, 240))]
    assert (scene["work"] / "segments" / "seg_02.json").is_file()


def test_03_seg_len_change_reruns_and_prunes(scene):
    MOCK.calls.clear()
    proc = run_batch(scene["root"], {"VM_SEGMENT_SEC": "240"}, args=[URL, "--meta", scene["meta"]])
    assert proc.returncode == 0, proc.stdout[-3000:]
    # 300s/240 → 2 段;旧 seg_03(120 口径)被清掉,seg_01/02 口径不符重跑
    assert seg_files(scene["work"]) == ["seg_01.json", "seg_02.json"]
    for n in ("seg_01.json", "seg_02.json"):
        assert json.loads((scene["work"] / "segments" / n).read_text())["seg_len"] == 240.0
    assert sorted(c[1] for c in MOCK.calls if c[0] == "seg") == [(0, 240), (240, 300)]
    assert not (scene["work"] / "vlm_log" / "seg_03.json").exists()


def test_04_frames_reuse(scene):
    proc = subprocess.run([PYTHON, os.path.join(REPO, "frames.py"), str(scene["work"])],
                          cwd=REPO, capture_output=True, text=True, timeout=300,
                          env={**os.environ, "VM_FRAME_STEP": "3", "VM_FRAME_SCALE": "768"})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "复用已抽好的帧" in proc.stdout


def test_05_frames_param_change_reruns(scene):
    proc = run_batch(scene["root"], {"VM_SEGMENT_SEC": "240", "VM_FRAME_STEP": "5"},
                     args=[URL, "--meta", scene["meta"]])
    assert proc.returncode == 0, proc.stdout[-3000:]
    fj = json.loads((scene["work"] / "frames" / "frames.json").read_text())
    assert fj["step_sec"] == 5.0


def test_06_run_shell(scene):
    proc = run_batch(scene["root"], {"VM_SEGMENT_SEC": "240"},
                     script="run.py", args=[URL, "--meta", scene["meta"], "--step", "5"])
    assert proc.returncode == 0, proc.stdout[-3000:] + proc.stderr[-1000:]
    assert (scene["work"] / "minutes.html").is_file()


def test_07_run_only_skips_existing(scene):
    proc = run_batch(scene["root"], {}, script="run.py", args=["--only", "1", "--work", str(scene["work"])])
    assert proc.returncode == 0, proc.stdout[-3000:]
    assert "已存在,跳过" in proc.stdout