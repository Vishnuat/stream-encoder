#!/usr/bin/env python3
import argparse
import json
import os
import random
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

DEFAULT_FONTS = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
]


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


def find_font(custom_font: str | None) -> str | None:
    if custom_font and os.path.exists(custom_font):
        return custom_font
    for path in DEFAULT_FONTS:
        if os.path.exists(path):
            return path
    return None


def pick_random_window(
    duration: float,
    min_dur: float,
    max_dur: float,
    seed: int | None = None,
) -> tuple[float, float]:
    rng = random.Random(seed) if seed is not None else random
    safe_min = max(5.0, min(min_dur, duration * 0.05 if duration > 0 else min_dur))
    safe_max = max(safe_min, min(max_dur, duration * 0.2 if duration > 0 else max_dur))
    wm_dur = round(rng.uniform(safe_min, safe_max), 2)

    # Keep away from the very beginning and very end (middle 10% to 85% window)
    start_low = max(10.0, duration * 0.10)
    start_high = max(start_low + 1.0, duration * 0.85 - wm_dur)
    if start_high <= start_low:
        start_low = 0.0
        start_high = max(0.0, duration - wm_dur)

    start_t = round(rng.uniform(start_low, start_high), 2)
    end_t = round(min(duration, start_t + wm_dur), 2)
    return start_t, end_t


def escape_drawtext(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace(":", "\\:")
        .replace("'", "\\'")
        .replace("%", "\\%")
    )


def build_vf(
    height: int,
    watermark: str | None = None,
    wm_start: float | None = None,
    wm_duration: float | None = None,
    wm_min_dur: float = 15.0,
    wm_max_dur: float = 45.0,
    wm_pos: str = "bottom-right",
    wm_font: str | None = None,
    wm_seed: int | None = None,
    video_duration: float = 0.0,
) -> tuple[str, dict | None]:
    filters = [f"scale=-2:{height}:flags=lanczos"]
    wm_meta = None

    if watermark:
        rng = random.Random(wm_seed) if wm_seed is not None else random
        chosen_pos = wm_pos
        if wm_pos == "random":
            chosen_pos = rng.choice(["bottom-right", "bottom-left", "top-right", "top-left"])

        if wm_start is not None:
            start_t = float(wm_start)
            dur_t = float(wm_duration) if wm_duration is not None else rng.uniform(wm_min_dur, wm_max_dur)
            end_t = start_t + dur_t
        else:
            start_t, end_t = pick_random_window(
                duration=video_duration,
                min_dur=wm_min_dur,
                max_dur=wm_max_dur,
                seed=wm_seed,
            )

        pos_map = {
            "bottom-right": "x=w-tw-24:y=h-th-24",
            "bottom-left":  "x=24:y=h-th-24",
            "top-right":    "x=w-tw-24:y=24",
            "top-left":     "x=24:y=24",
        }
        xy = pos_map.get(chosen_pos, pos_map["bottom-right"])

        font_path = find_font(wm_font)
        font_part = f":fontfile='{escape_drawtext(font_path)}'" if font_path else ""
        fontsize = max(16, int(height * 0.025))
        escaped_text = escape_drawtext(watermark)

        dt = (
            f"drawtext={escaped_text}"
            if False
            else f"drawtext=text='{escaped_text}'{font_part}"
            f":{xy}"
            f":fontsize={fontsize}"
            f":fontcolor=white@0.65"
            f":box=1:boxcolor=black@0.35:boxborderw=8"
            f":enable='between(t,{start_t},{end_t})'"
        )
        filters.append(dt)
        wm_meta = {
            "text": watermark,
            "pos": chosen_pos,
            "start": start_t,
            "end": end_t,
            "font": font_path or "system-default",
        }

    return ",".join(filters), wm_meta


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

    # Watermark options
    parser.add_argument("--watermark", help="Watermark text (e.g. 'TG - @VC_Movie')")
    parser.add_argument("--wm-start", type=float, help="Fixed start time in seconds (omit for random)")
    parser.add_argument("--wm-duration", type=float, help="Fixed duration in seconds (omit for random)")
    parser.add_argument("--wm-min-dur", type=float, default=15.0, help="Min random watermark duration (sec)")
    parser.add_argument("--wm-max-dur", type=float, default=45.0, help="Max random watermark duration (sec)")
    parser.add_argument(
        "--wm-pos",
        choices=["bottom-right", "bottom-left", "top-right", "top-left", "random"],
        default="bottom-right",
    )
    parser.add_argument("--wm-font", help="Path to .ttf font file")
    parser.add_argument("--wm-seed", type=int, help="Optional random seed for reproducibility")

    # Upload options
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

    vf, wm_meta = build_vf(
        height=height,
        watermark=args.watermark,
        wm_start=args.wm_start,
        wm_duration=args.wm_duration,
        wm_min_dur=args.wm_min_dur,
        wm_max_dur=args.wm_max_dur,
        wm_pos=args.wm_pos,
        wm_font=args.wm_font,
        wm_seed=args.wm_seed,
        video_duration=duration,
    )

    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "warning", "-stats",
        "-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5",
        "-i", args.url,
        "-vf", vf,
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
    if wm_meta:
        print(
            f"[WM] '{wm_meta['text']}' | pos={wm_meta['pos']} | "
            f"window={wm_meta['start']}s–{wm_meta['end']}s | font={wm_meta['font']}"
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
