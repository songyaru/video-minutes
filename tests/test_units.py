"""档一:纯函数单测,不需要视频、不需要端点。"""
import json
import os

import pytest

from asr import drop_invalid_utf8
from common import clean_url, clock, parse_json, short_dir_name, sh, work_dir_name, write_json
from report import _at_sec, digest_blocks, frame_sentences, merge_glossary, read_json_from_text, seg_flow


# ---------- short_dir_name ----------

def test_short_dir_name_strips_channel_suffix():
    assert short_dir_name("从Transformer到注意力机制 - 硬核讲义", "硬核讲义") == "从Transformer到注意力机制"


def test_short_dir_name_strips_channel_suffix_pipe():
    assert short_dir_name("标题一 | 某频道", "某频道") == "标题一"


def test_short_dir_name_truncates_cjk_by_width():
    title = "字" * 100
    out = short_dir_name(title)
    assert out.endswith("…")
    # 截断点取"超过 48 列的第一个字",所以头部最多 50 列,加省略号上限 51
    width = sum(2 if ord(c) > 0x2E7F else 1 for c in out)
    assert width <= 51


def test_short_dir_name_empty_title():
    assert short_dir_name("") == ""
    assert short_dir_name(None) == ""


def test_short_dir_name_strips_edge_dots_and_spaces():
    assert short_dir_name("  标题. ") == "标题"


# ---------- work_dir_name ----------

def test_work_dir_name_reuses_by_id(tmp_path):
    old = tmp_path / "旧目录名"
    old.mkdir()
    write_json(str(old / "video.json"), {"id": "v1"})
    got = work_dir_name(str(tmp_path), {"id": "v1", "title": "新标题"}, "https://e/1")
    assert got == str(old)


def test_work_dir_name_fresh_uses_title(tmp_path):
    got = work_dir_name(str(tmp_path), {"id": "v2", "title": "新标题"}, "https://e/2")
    assert got == str(tmp_path / "新标题")


def test_work_dir_name_collision_appends_id(tmp_path):
    other = tmp_path / "新标题"
    other.mkdir()
    write_json(str(other / "video.json"), {"id": "别的视频"})
    got = work_dir_name(str(tmp_path), {"id": "abcdefgh1234", "title": "新标题"}, "https://e/3")
    assert got == str(tmp_path / "新标题_abcdefgh")


def test_work_dir_name_empty_title_falls_back_to_id(tmp_path):
    got = work_dir_name(str(tmp_path), {"id": "abcdefgh1234", "title": ""}, "https://e/4")
    assert got == str(tmp_path / "abcdefgh1234")


# ---------- clock ----------

def test_clock_formats():
    assert clock(3661.5) == "1:01:01.50"
    assert clock(65.0, short=True) == "01:05"
    assert clock(5.0, short=True) == "00:05"


# ---------- parse_json / 修复 ----------

def test_parse_json_plain():
    assert parse_json('{"a": 1}') == {"a": 1}


def test_parse_json_with_preamble():
    assert parse_json('好,输出如下:\n{"a": 1}\n完毕') == {"a": 1}


def test_parse_json_repairs_trailing_comma():
    assert parse_json('{"a": 1, "b": [1, 2,]}') == {"a": 1, "b": [1, 2]}


def test_parse_json_repairs_bare_quote_in_string():
    got = parse_json('{"a": "he said "hi" ok"}')
    assert got["a"] == 'he said "hi" ok'


# ---------- drop_invalid_utf8 ----------

def test_drop_invalid_utf8_passthrough():
    raw = "中文abc".encode("utf-8")
    assert drop_invalid_utf8(raw) == "中文abc"


def test_drop_invalid_utf8_truncated_tail():
    raw = "中".encode("utf-8")[:2] + b"x"
    assert drop_invalid_utf8(raw) == "x"


def test_drop_invalid_utf8_bad_continuation():
    # 坏序列只吃首字节,后续 <0x80 的字节按原样保留(NUL 也保留,只挡残尾)
    raw = b"\xe4\x00\x00abc"
    assert drop_invalid_utf8(raw) == "\x00\x00abc"


def test_drop_invalid_utf8_surrogate():
    raw = b"\xed\xa0\x80abc"
    assert drop_invalid_utf8(raw) == "abc"


# ---------- write_json 原子性 ----------

def test_write_json_atomic_no_tmp_left(tmp_path):
    p = str(tmp_path / "a.json")
    write_json(p, {"k": "值"})
    assert json.loads(open(p, encoding="utf-8").read()) == {"k": "值"}
    assert not os.path.exists(p + ".tmp")


# ---------- sh 超时 ----------

def test_sh_timeout_raises_system_exit():
    with pytest.raises(SystemExit):
        sh(["sleep", "2"], timeout=1)


# ---------- report 辅助 ----------

def test_at_sec_precedence_and_parse():
    assert _at_sec({"at_s": 12.5}) == 12.5
    assert _at_sec({"at": "01:02"}) == 62.0
    assert _at_sec({"at": "乱码"}) == 0.0


def test_clean_url_strips_trackers():
    got = clean_url("https://b.com/v?trackid=x&spm_id_from=a.b&v=1")
    assert "trackid" not in got and "spm" not in got and "v=1" in got


def test_clean_url_merges_entry_variants():
    a = clean_url("https://b.com/video/BV1/?spm_id_from=333.788&trackid=x&vd_source=y")
    b = clean_url("https://b.com/video/BV1")
    assert a == b


def test_seg_flow_order_and_upper():
    seg = {
        "range": {"start_s": 0, "end_s": 10},
        "points": [{"at_s": 6, "text": "p"}],
        "visual": [{"at_s": 3, "text": "v"}],
    }
    frames = {"frames": [
        {"file": "f1.jpg", "t_s": 0, "keep": True},
        {"file": "f2.jpg", "t_s": 5, "keep": True},
        {"file": "f3.jpg", "t_s": 7, "keep": False},
    ]}
    events, upper = seg_flow(seg, frames)
    kinds = [(e[0], e[1]) for e in events]
    assert kinds == [(0, 0), (3, 2), (5, 0), (6, 1)]
    assert upper["f1.jpg"] == 5 and upper["f2.jpg"] == 10


def test_frame_sentences_range():
    segs = [{"start": 0, "end": 4, "text": "甲"}, {"start": 5, "end": 9, "text": "乙"}]
    assert frame_sentences(0, 5, segs) == ["00:00 甲"]
    assert frame_sentences(5, 10, segs) == ["00:05 乙"]


def test_digest_blocks_budget_trims():
    big = [{"range": {"clock": f"{i}:00"}, "topic": f"主题{i}",
            "points": [{"at_s": i * 100 + k, "text": "要点" * 30} for k in range(14)],
            "visual": [{"at_s": i * 100, "text": "画面" * 30} for _ in range(12)]} for i in range(6)]
    full = digest_blocks(big, 10**9)
    assert "画面" in full and full.count("- ") >= 6 * 26
    trimmed = digest_blocks(big, 800)
    assert len(trimmed) < 1000
    assert ("裁剪" in trimmed) or ("前部" in trimmed) or ("硬截断" in trimmed)


def test_merge_glossary_summary_wins():
    segs = [{"terms": ["术语A", "术语B"]}]
    got = merge_glossary(segs, [{"term": "术语A", "note": "总述给的"}])
    assert got == {"术语A": "总述给的", "术语B": ""}


def test_read_json_from_text_fallback():
    assert read_json_from_text('{"overview": "x"}') == {"overview": "x"}
    got = read_json_from_text("纯文本总述")
    assert got["overview"] == "纯文本总述" and got["takeaways"] == []