"""server 层:cancel 路由、启动对账、同 id 原地替换、retry 纯续跑不删产物。

不起真流水线:runner_once 打桩,假 batch.py 是个 sleep 进程。
"""
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

import server


def req(base, path, method="GET", body=None):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(
        base + path, data=data, method=method,
        headers={"content-type": "application/json"} if data else {},
    )
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode() or "{}")


FAKE_BATCH = """
import time
time.sleep(300)
"""


@pytest.fixture()
def srv(tmp_path, monkeypatch):
    fake = tmp_path / "fake"
    fake.mkdir()
    (fake / "batch.py").write_text(FAKE_BATCH)
    monkeypatch.setattr(server, "STATE_FILE", str(tmp_path / "state.json"))
    monkeypatch.setattr(server, "LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setattr(server, "META_DIR", str(tmp_path / "meta"))
    monkeypatch.setattr(server, "TRASH_DIR", str(tmp_path / "trash"))
    monkeypatch.setenv("VM_WORK_ROOT", str(tmp_path / "work"))
    os.makedirs(tmp_path / "work", exist_ok=True)
    server.store = server.Store()
    server.store.jobs = []
    server.store.config = {}
    server.procs.clear()
    monkeypatch.setattr(server, "runner_once", lambda job_id: None)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield {"base": f"http://127.0.0.1:{httpd.server_address[1]}", "tmp": tmp_path, "fake": str(fake / "batch.py")}
    httpd.shutdown()
    for proc in list(server.procs.values()):
        proc.kill()
    server.procs.clear()


def add_job(job_id, status="running", **extra):
    job = {
        "id": job_id, "url": f"https://e/{job_id}", "status": status, "message": "",
        "title": "t", "stages": {s: False for s in server.STAGES}, "elapsed_s": 0,
        "created_at": time.time(), "started_at": 0.0,
    }
    job.update(extra)
    server.store.add(job)
    return job


def spawn(cmd, **kw):
    return subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kw)


def wait_dead(proc, timeout=10):
    for _ in range(timeout * 10):
        if proc.poll() is not None:
            return True
        time.sleep(0.1)
    return False


# ---------- 同 id 原地替换 ----------

def test_duplicate_replace(srv):
    base = srv["base"]
    code, data = req(base, "/jobs", "POST", {"url": "https://e/1"})
    assert code == 200
    job_id = data["id"]
    server.store.update(job_id, status="done")
    code, data = req(base, "/jobs", "POST", {"url": "https://e/1"})
    assert data.get("duplicate") is not True
    assert len(server.store.jobs) == 1
    assert server.store.jobs[0]["id"] == job_id
    assert server.store.jobs[0]["status"] == "queued"


def test_duplicate_running_still_rejected(srv):
    base = srv["base"]
    req(base, "/jobs", "POST", {"url": "https://e/2"})
    code, data = req(base, "/jobs", "POST", {"url": "https://e/2"})
    assert data.get("duplicate") is True
    assert len(server.store.jobs) == 1


# ---------- cancel ----------

def test_cancel_kills_proc_keeps_work(srv):
    base = srv["base"]
    proc = spawn([sys.executable, srv["fake"]], start_new_session=True)
    work = srv["tmp"] / "work" / "某视频"
    work.mkdir()
    (work / "minutes.html").write_text("<html>")
    add_job("canc1", status="running", pid=proc.pid, work=str(work))
    server.procs["canc1"] = proc
    code, data = req(base, "/jobs/canc1/cancel", "POST")
    assert code == 200 and data["ok"] is True
    assert server.store.get("canc1")["status"] == "canceled"
    assert wait_dead(proc)
    assert work.is_dir()  # 产物目录留着,可重试可删除


def test_cancel_not_running_rejected(srv):
    base = srv["base"]
    add_job("canc2", status="done")
    code, _ = req(base, "/jobs/canc2/cancel", "POST")
    assert code == 400


def test_cancel_unknown_job_404(srv):
    code, _ = req(srv["base"], "/jobs/nope/cancel", "POST")
    assert code == 404


# ---------- 启动对账 ----------

def test_reconcile_stale_jobs(srv):
    # 死 pid
    dead = spawn(["sleep", "300"])
    dead.kill()
    dead.wait()
    # 活着的假 batch.py(会被杀)
    fake_batch = spawn([sys.executable, srv["fake"]], start_new_session=True)
    # 活着的普通 sleep:pid 复用场景,args 不含 batch.py,只标错不杀
    plain = spawn(["sleep", "300"])
    try:
        add_job("rec1", status="running", pid=dead.pid)
        add_job("rec2", status="running", pid=fake_batch.pid)
        add_job("rec3", status="running", pid=plain.pid)
        add_job("rec4", status="done", pid=None)
        server.reconcile_stale_jobs()
        for jid in ("rec1", "rec2", "rec3"):
            job = server.store.get(jid)
            assert job["status"] == "error"
            assert "对账" in job["message"]
            assert job["pid"] is None
        assert server.store.get("rec4")["status"] == "done"
        assert wait_dead(fake_batch)
        assert plain.poll() is None  # pid 复用保护:不是 batch.py 就不杀
    finally:
        plain.kill()
        fake_batch.kill()


# ---------- retry 纯续跑 ----------

def test_retry_keeps_work_and_resets(srv):
    base = srv["base"]
    work = srv["tmp"] / "work" / "重试视频"
    (work / "segments").mkdir(parents=True)
    (work / "segments" / "seg_01.json").write_text("{}")
    (work / "minutes.html").write_text("<html>")
    os.makedirs(srv["tmp"] / "logs", exist_ok=True)
    (srv["tmp"] / "logs" / "ret1.log").write_text("旧日志")
    add_job("ret1", status="error", work=str(work))
    code, data = req(base, "/jobs/ret1/retry", "POST")
    assert code == 200
    job = server.store.get("ret1")
    assert job["status"] == "queued"
    assert work.is_dir() and (work / "segments" / "seg_01.json").is_file()  # 不 rmtree
    assert not (srv["tmp"] / "logs" / "ret1.log").exists()  # 只删旧日志


def test_retry_running_rejected(srv):
    base = srv["base"]
    add_job("ret2", status="running")
    code, _ = req(base, "/jobs/ret2/retry", "POST")
    assert code == 400


# ---------- 同视频重复提交 ----------

def test_clean_url_merges_id_variants(srv):
    base = srv["base"]
    code, d1 = req(base, "/jobs", "POST", {"url": "https://www.bilibili.com/video/BV1/?"})
    assert code == 200
    code, d2 = req(base, "/jobs", "POST", {"url": "https://www.bilibili.com/video/BV1?spm_id_from=333.788&trackid=x&vd_source=y"})
    assert d1["id"] == d2["id"]
    assert len(server.store.jobs) == 1


def test_supersede_dupes(srv):
    proc = spawn([sys.executable, srv["fake"]], start_new_session=True)
    try:
        add_job("old1", status="running", pid=proc.pid, video_id="BVdup", created_at=100.0)
        server.procs["old1"] = proc
        add_job("new1", status="running", video_id="BVdup", created_at=200.0)
        add_job("keep1", status="done", video_id="BVdup", created_at=50.0)
        server.supersede_dupes("new1", "BVdup", 200.0)
        old = server.store.get("old1")
        assert old["status"] == "canceled" and "顶替" in old["message"]
        assert wait_dead(proc)
        assert server.store.get("keep1")["status"] == "done"  # 已完成的不动
        assert server.store.get("new1")["status"] == "running"  # 顶替者自己不动
    finally:
        proc.kill()