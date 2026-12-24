"""第一步:yt-dlp 抓元数据并下载视频(默认 480p 以内,够抽帧看板书/幻灯片)。"""
import json
import os
import re
import sys

from common import HERE, env, load_env, read_json, sh, work_dir_name, write_json


def main():
    load_env()
    args = sys.argv[1:]
    meta_file = None
    if "--meta" in args:
        i = args.index("--meta")
        meta_file = args[i + 1]
        args = args[:i] + args[i + 2 :]
    if not args:
        raise SystemExit("用法: fetch.py <视频地址> [工作目录根] [--meta yt-dlp元数据文件]")
    url = args[0]
    root = args[1] if len(args) > 1 else os.path.join(HERE, "out")
    height = env("VM_MAX_HEIGHT", "480")

    pre = ["yt-dlp", "--no-playlist"]
    if env("VM_COOKIES"):
        pre += ["--cookies", env("VM_COOKIES")]

    if meta_file and os.path.isfile(meta_file):
        meta = read_json(meta_file, {})
    else:
        meta = json.loads(sh(pre + ["-j", url], timeout=60).stdout.decode())
    vid = str(meta.get("id") or "video")
    work = work_dir_name(root, meta, url)
    os.makedirs(work, exist_ok=True)

    record = {
        "id": vid,
        "url": meta.get("webpage_url") or url,
        "title": meta.get("title"),
        "channel": meta.get("uploader") or meta.get("channel") or meta.get("uploader_id"),
        "duration_s": meta.get("duration"),
        "duration_clock": None,
        "resolution": meta.get("resolution"),
        "fps": meta.get("fps"),
        "view_count": meta.get("view_count"),
        "upload_date": meta.get("upload_date"),
        "max_height": height,
        "source_site": meta.get("extractor_key"),
        "fetched_at": __import__("time").strftime("%Y-%m-%d %H:%M:%S"),
    }
    dur = meta.get("duration")
    if dur:
        from common import clock

        record["duration_clock"] = clock(dur, short=True)

    dl = sh(
        pre
        + [
            "-f",
            f"bv*[height<={height}]+ba/b[height<={height}]/bv*+ba/b",
            "-o",
            os.path.join(work, "video.%(ext)s"),
            "--merge-output-format",
            "mp4",
            "--print",
            "after_move:filepath",
            url,
        ]
    )
    # sh() 现在返回 bytes,--print 的路径要先解码再取最后一行
    out = (dl.stdout or b"").decode("utf-8", errors="replace").strip()
    record["video_path"] = out.splitlines()[-1] if out else None

    audio = os.path.join(work, "audio_16k.wav")
    if record.get("video_path") and os.path.isfile(record["video_path"]):
        sh(["ffmpeg", "-y", "-loglevel", "error", "-i", record["video_path"], "-vn", "-ac", "1", "-ar", "16000", audio])
        record["audio_path"] = audio
        probe = json.loads(sh(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", audio]).stdout.decode())
        record["audio_duration_s"] = probe.get("format", {}).get("duration")
        video_probe = json.loads(
            sh(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-select_streams",
                    "v:0",
                    "-show_entries",
                    "stream=width,height,r_frame_rate,nb_frames",
                    "-of",
                    "json",
                    record["video_path"],
                ]
            ).stdout.decode()
        )
        record["video_stream"] = (video_probe.get("streams") or [{}])[0]
    write_json(os.path.join(work, "video.json"), record)

    print(f"标题: {record['title']}")
    print(f"作者: {record['channel']}   时长: {record['duration_clock']} ({record['duration_s']}s)   分辨率: {record['resolution']}")
    print(f"视频文件: {record.get('video_path')}")
    print(f"音轨已抽出: {record.get('audio_path')}  ({os.path.getsize(audio) / 1e6:.1f} MB)" if record.get("audio_path") else "音轨抽取失败")
    print(f"元数据: {os.path.join(work, 'video.json')}")


if __name__ == "__main__":
    main()
