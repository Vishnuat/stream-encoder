#!/usr/bin/env python3
import argparse
import json
import os
import shutil
import subprocess
import sys

from upload import upload_gofile

PRESETS = {
    "1080p": {"height": 1080, "default_mb": 3000, "audio_kbps": 128},
    "720p":  {"height": 720,  "default_mb": 1500, "audio_kbps": 128},
    "700mb": {"height": 480,  "default_mb": 700,  "audio_kbps": 96},
    "400mb": {"height": 480,  "default_mb": 400,  "audio_kbps": 96},
    "250mb": {"height": 360,  "default_mb": 250,  "audio_kbps": 64},
}


def probe_duration(url: str) -> float:
    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration",
        "-of", "json", url,
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    data = json.loads(res.stdout)
    dur = float(data["format"]["duration"])
    if dur <= 0:
        raise ValueError("Invalid duration from ffprobe")
    return dur


def calc_video_kbps(target_mb: float, duration_sec: float, audio_kbps: int) -> int:
    total_kbps = (target_mb * 8192.0) / duration_sec
    video_kbps = int(total_kbps - audio_kbps)
    return max(video_kbps, 150)


def main():
    parser = argparse.ArgumentParser(
        description="Stream-encode a direct video URL one quality at a time and upload."
    )
    parser.add_argument("url", help="Direct HTTP/HTTPS video URL")
    parser.add_argument("-q", "--quality", choices=list(PRESETS.keys()), default="720p")
    parser.add_argument(
        "-p", "--preset",
        choices=["ultrafast", "superfast", "veryfast", "faster", "fast", "medium"],
        default="veryfast",
    )
    parser.add_argument("--size-mb", type=float, help="Override target size in MB")
    parser.add_argument("--duration", type=float, help="Override duration in seconds (skip ffprobe)")
    parser.add_argument("-o", "--output", help="Output filename")
    parser.add_argument("--threads", type=int, default=0, help="Limit ffmpeg threads (0 = auto)")

    parser.add_argument("--uploader", choices=["none", "gofile"], default="none")
    parser.add_argument("--gofile-token", help="Gofile API token (overrides GOFILE_TOKEN env)")
    parser.add_argument("--gofile-folder-name", help="Custom folder name to create on Gofile")
    parser.add_argument("--no-auto-folder", action="store_true", help="Do not create a new folder before upload")
    parser.add_argument("--delete-after", action="store_true", help="Delete local output after upload succeeds")

    args = parser.parse_args()

    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        sys.exit("ffmpeg / ffprobe not found in PATH")

    prof = PRESETS[args.quality]
    target_mb = args.size_mb if args.size_mb else prof["default_mb"]
    audio_kbps = prof["audio_kbps"]
    height = prof["height"]

    duration = args.duration if args.duration else probe_duration(args.url)
    v_kbps = calc_video_kbps(target_mb, duration, audio_kbps)
    maxrate = int(v_kbps * 1.15)
    bufsize = int(v_kbps * 2.0)

    out_file = args.output or f"out_{args.quality}_{int(target_mb)}mb.mp4"

    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "warning", "-stats",
        "-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5",
        "-i", args.url,
        "-vf", f"scale=-2:{height}:flags=lanczos",
        "-c:v", "libx264",
        "-preset", args.preset,
        "-b:v", f"{v_kbps}k",
        "-maxrate", f"{maxrate}k",
        "-bufsize", f"{bufsize}k",
        "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", f"{audio_kbps}k",
        "-movflags", "+faststart",
        "-y", out_file,
    ]
    if args.threads > 0:
        cmd.extend(["-threads", str(args.threads)])

    print(
        f"[INFO] Quality={args.quality} | Target={target_mb}MB | "
        f"Duration={duration:.1f}s | V={v_kbps}k A={audio_kbps}k | Preset={args.preset}"
    )
    subprocess.run(cmd, check=True)
    print(f"[DONE] Saved: {out_file}")

    if args.uploader == "gofile":
        token = args.gofile_token or os.getenv("GOFILE_TOKEN")
        folder_name = args.gofile_folder_name or f"{args.quality}_{int(target_mb)}mb"

        print(f"[UPLOAD] Uploading {out_file} to Gofile...")
        link = upload_gofile(
            out_file,
            token=token,
            auto_create_folder=not args.no_auto_folder,
            folder_name=folder_name,
        )
        print(f"[LINK] {link}")

        if args.delete_after and os.path.exists(out_file):
            os.remove(out_file)
            print(f"[CLEANUP] Removed {out_file}")


if __name__ == "__main__":
    main()
