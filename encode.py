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
    "480p":  {"height": 480,  "default_mb": 700,  "audio_kbps": 96},
    "700mb": {"height": 480,  "default_mb": 700,  "audio_kbps": 96},
    "400mb": {"height": 480,  "default_mb": 400,  "audio_kbps": 96},
    "250mb": {"height": 360,  "default_mb": 250,  "audio_kbps": 64},
}

DEFAULT_FONTS = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
]


def is_http_url(source: str) -> bool:
    return source.strip().lower().startswith(("http://", "https://"))


def resolve_input_source(source: str) -> str:
    src = source.strip()
    if is_http_url(src):
        return src
    expanded = os.path.abspath(os.path.expanduser(src))
    if not os.path.exists(expanded):
        sys.exit(f"Input file not found: {expanded}")
    return expanded


def probe_media(source: str) -> tuple[float, list[dict]]:
    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration:stream=index,codec_type,codec_name,channels:stream_tags=language,title",
        "-of", "json", source,
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    data = json.loads(res.stdout)

    dur = float(data.get("format", {}).get("duration", 0) or 0)
    if dur <= 0:
        raise ValueError("Invalid duration from ffprobe")

    audio_streams = []
    audio_idx = 0
    for s in data.get("streams", []):
        if s.get("codec_type") == "audio":
            tags = s.get("tags") or {}
            audio_streams.append({
                "audio_idx": audio_idx,
                "stream_index": s.get("index"),
                "codec": s.get("codec_name", "unknown"),
                "channels": s.get("channels", "?"),
                "lang": tags.get("language", "und"),
                "title": tags.get("title", ""),
            })
            audio_idx += 1

    return dur, audio_streams


def calc_video_kbps(target_mb: float, duration_sec: float, audio_total_kbps: float) -> int:
    total_kbps = (target_mb * 8192.0) / duration_sec
    video_kbps = int(total_kbps - audio_total_kbps)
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
            f"drawtext=text='{escaped_text}'{font_part}"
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


def prompt_str(label: str, default: str | None = None) -> str:
    suffix = f" [{default}]" if default is not None and default != "" else ""
    val = input(f"{label}{suffix}: ").strip()
    return val if val else (default or "")


def run_wizard(args, audio_streams: list[dict], duration: float):
    print("\n--- Interactive Encode Setup ---")
    print(f"Detected duration: {duration:.1f}s ({duration/60:.1f} min)")
    if audio_streams:
        print("Audio tracks found:")
        for a in audio_streams:
            print(f"  [{a['audio_idx']}] lang={a['lang']} codec={a['codec']} ch={a['channels']} {a['title']}")
    else:
        print("Audio tracks found: none")

    q_in = prompt_str("Quality (1080p/720p/480p/700mb/400mb/250mb)", args.quality).lower()
    if q_in in PRESETS:
        args.quality = q_in

    default_mb = args.size_mb if args.size_mb else PRESETS[args.quality]["default_mb"]
    size_in = prompt_str("Target size in MB", str(int(default_mb)))
    args.size_mb = float(size_in)

    preset_choices = ["ultrafast", "superfast", "veryfast", "faster", "fast", "medium"]
    p_in = prompt_str("Preset (ultrafast/superfast/veryfast/faster/fast/medium)", args.preset).lower()
    if p_in in preset_choices:
        args.preset = p_in

    if audio_streams:
        audio_mode = prompt_str("Audio mode (all/copy/first/select/none)", args.audio_mode).lower()
        if audio_mode in {"all", "copy", "first", "select", "none"}:
            args.audio_mode = audio_mode

        if args.audio_mode == "select":
            tracks_in = prompt_str("Audio track indices (comma separated, e.g. 0,1)", args.audio_tracks or "0")
            args.audio_tracks = tracks_in

        if args.audio_mode in {"all", "first", "select"}:
            a_bitrate_default = str(args.audio_bitrate or PRESETS[args.quality]["audio_kbps"])
            a_in = prompt_str("Audio bitrate kbps per track", a_bitrate_default)
            args.audio_bitrate = int(a_in)
    else:
        args.audio_mode = "none"

    wm_in = prompt_str("Watermark text (leave empty for none)", args.watermark or "TG - @VC_Movie")
    args.watermark = wm_in if wm_in else None
    if args.watermark:
        pos_in = prompt_str("Watermark pos (bottom-right/bottom-left/top-right/top-left/random)", args.wm_pos).lower()
        if pos_in in {"bottom-right", "bottom-left", "top-right", "top-left", "random"}:
            args.wm_pos = pos_in
        args.wm_min_dur = float(prompt_str("WM min duration (sec)", str(args.wm_min_dur)))
        args.wm_max_dur = float(prompt_str("WM max duration (sec)", str(args.wm_max_dur)))

    default_out = args.output or f"out_{args.quality}_{int(args.size_mb)}mb.mp4"
    args.output = prompt_str("Output file path", default_out)

    token_current = args.gofile_token or os.getenv("GOFILE_TOKEN") or ""
    up_default = "gofile" if (args.uploader == "gofile" or token_current) else "none"
    up_in = prompt_str("Uploader (gofile/none)", up_default).lower()
    args.uploader = up_in if up_in in {"gofile", "none"} else "none"

    if args.uploader == "gofile":
        tok_in = prompt_str("Gofile token", token_current)
        if tok_in:
            args.gofile_token = tok_in
        args.gofile_folder_name = prompt_str(
            "Gofile folder name (auto-created)",
            args.gofile_folder_name or f"{args.quality}_{int(args.size_mb)}mb",
        )
        del_in = prompt_str("Delete local file after upload? (y/n)", "y" if args.delete_after else "n").lower()
        args.delete_after = del_in in {"y", "yes", "true", "1"}


def build_audio_args(args, audio_streams: list[dict], default_kbps: int) -> tuple[list[str], float]:
    if not audio_streams or args.audio_mode == "none":
        return ["-an"], 0.0

    selected_indices: list[int] = []
    if args.audio_mode == "all":
        selected_indices = [a["audio_idx"] for a in audio_streams]
    elif args.audio_mode == "first":
        selected_indices = [audio_streams[0]["audio_idx"]]
    elif args.audio_mode == "select":
        raw = (args.audio_tracks or "0").split(",")
        for part in raw:
            part = part.strip()
            if part.isdigit():
                idx = int(part)
                if 0 <= idx < len(audio_streams) and idx not in selected_indices:
                    selected_indices.append(idx)
        if not selected_indices:
            selected_indices = [audio_streams[0]["audio_idx"]]

    map_args: list[str] = []
    for idx in selected_indices:
        map_args.extend(["-map", f"0:a:{idx}?"])

    if args.audio_mode == "copy":
        # Conservative estimate (~192k per copied track) so video bitrate doesn't get starved
        return map_args + ["-c:a", "copy"], float(len(selected_indices) * 192)

    kbps = args.audio_bitrate or default_kbps
    return map_args + ["-c:a", "aac", "-b:a", f"{kbps}k"], float(len(selected_indices) * kbps)


def main():
    parser = argparse.ArgumentParser(
        description="Encode a direct video URL or local file interactively or via CLI flags."
    )
    parser.add_argument("url", help="Direct HTTP/HTTPS video URL or local file path")
    parser.add_argument("gofile_token_pos", nargs="?", help="Optional Gofile token as 2nd positional arg")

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

    # Audio options
    parser.add_argument("--audio-mode", choices=["all", "copy", "first", "select", "none"], default="all")
    parser.add_argument("--audio-tracks", help="Comma-separated audio indices for --audio-mode select")
    parser.add_argument("--audio-bitrate", type=int, help="Audio bitrate in kbps per track (AAC modes)")

    # Watermark options
    parser.add_argument("--watermark", help="Watermark text (e.g. 'TG - @VC_Movie')")
    parser.add_argument("--wm-start", type=float, help="Fixed start time in seconds (omit for random)")
    parser.add_argument("--wm-duration", type=float, help="Fixed duration in seconds (omit for random)")
    parser.add_argument("--wm-min-dur", type=float, default=15.0)
    parser.add_argument("--wm-max-dur", type=float, default=45.0)
    parser.add_argument(
        "--wm-pos",
        choices=["bottom-right", "bottom-left", "top-right", "top-left", "random"],
        default="bottom-right",
    )
    parser.add_argument("--wm-font", help="Path to .ttf font file")
    parser.add_argument("--wm-seed", type=int, help="Optional random seed")

    # Upload options
    parser.add_argument("--uploader", choices=["none", "gofile"], default="none")
    parser.add_argument("--gofile-token", help="Gofile API token (overrides GOFILE_TOKEN env)")
    parser.add_argument("--gofile-folder-name", help="Custom folder name to create on Gofile")
    parser.add_argument("--no-auto-folder", action="store_true")
    parser.add_argument("--delete-after", action="store_true")
    parser.add_argument("--non-interactive", action="store_true", help="Skip interactive prompts")

    args = parser.parse_args()

    if args.gofile_token_pos and not args.gofile_token:
        args.gofile_token = args.gofile_token_pos
        if args.uploader == "none":
            args.uploader = "gofile"

    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        sys.exit("ffmpeg / ffprobe not found in PATH")

    input_source = resolve_input_source(args.url)
    remote_input = is_http_url(input_source)

    probed_duration, audio_streams = probe_media(input_source)
    duration = args.duration if args.duration else probed_duration

    if not args.non_interactive:
        run_wizard(args, audio_streams, duration)

    prof = PRESETS[args.quality]
    target_mb = args.size_mb if args.size_mb else prof["default_mb"]
    height = prof["height"]

    audio_args, audio_total_kbps = build_audio_args(args, audio_streams, prof["audio_kbps"])
    v_kbps = calc_video_kbps(target_mb, duration, audio_total_kbps)
    maxrate = int(v_kbps * 1.15)
    bufsize = int(v_kbps * 2.0)

    out_file = os.path.abspath(os.path.expanduser(args.output or f"out_{args.quality}_{int(target_mb)}mb.mp4"))
    out_dir = os.path.dirname(out_file)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)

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

    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "warning", "-stats"]
    if remote_input:
        cmd.extend(["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5"])
    cmd.extend([
        "-i", input_source,
        "-map", "0:v:0",
        "-vf", vf,
        "-c:v", "libx264",
        "-preset", args.preset,
        "-b:v", f"{v_kbps}k",
        "-maxrate", f"{maxrate}k",
        "-bufsize", f"{bufsize}k",
        "-pix_fmt", "yuv420p",
        *audio_args,
        "-movflags", "+faststart",
        "-y", out_file,
    ])
    if args.threads > 0:
        cmd.extend(["-threads", str(args.threads)])

    print(
        f"[INFO] Source={'URL' if remote_input else 'FILE'} | Quality={args.quality} | Target={target_mb}MB | "
        f"Duration={duration:.1f}s | V={v_kbps}k | AudioBudget={audio_total_kbps:.0f}k | Preset={args.preset}"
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
