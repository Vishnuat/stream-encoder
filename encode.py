#!/usr/bin/env python3
import argparse
import json
import os
import random
import shutil
import subprocess
import sys
import urllib.request
from urllib.error import URLError

from upload import upload_gofile

PRESETS = {
    "1080p": {"height": 1080, "default_mb": 3000, "audio_kbps": 192},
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


def probe_remote_size_bytes(url: str, timeout: int = 20) -> int | None:
    headers = {"User-Agent": "Mozilla/5.0"}
    # Try HEAD first
    try:
        req = urllib.request.Request(url, method="HEAD", headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            cl = resp.headers.get("Content-Length")
            if cl and cl.isdigit() and int(cl) > 0:
                return int(cl)
    except Exception:
        pass

    # Fallback: Range GET to read Content-Range or Content-Length
    try:
        range_headers = {**headers, "Range": "bytes=0-0"}
        req = urllib.request.Request(url, method="GET", headers=range_headers)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            cr = resp.headers.get("Content-Range")
            if cr and "/" in cr:
                total = cr.split("/")[-1].strip()
                if total.isdigit() and int(total) > 0:
                    return int(total)
            cl = resp.headers.get("Content-Length")
            if cl and cl.isdigit() and int(cl) > 1:
                return int(cl)
    except Exception:
        pass
    return None


def download_file(url: str, dest_path: str, timeout: int = 60) -> bool:
    os.makedirs(os.path.dirname(os.path.abspath(dest_path)), exist_ok=True)
    headers = {"User-Agent": "Mozilla/5.0"}

    # Prefer curl/aria2c if installed for reliability, otherwise urllib
    if shutil.which("curl"):
        cmd = ["curl", "-L", "--fail", "--retry", "3", "--retry-delay", "3", "-A", headers["User-Agent"], "-o", dest_path, url]
        try:
            subprocess.run(cmd, check=True)
            return os.path.exists(dest_path) and os.path.getsize(dest_path) > 0
        except subprocess.CalledProcessError:
            return False

    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as resp, open(dest_path, "wb") as f:
            shutil.copyfileobj(resp, f, length=1024 * 1024)
        return os.path.exists(dest_path) and os.path.getsize(dest_path) > 0
    except (URLError, OSError):
        return False


def free_disk_bytes(path: str) -> int:
    target = path if os.path.exists(path) else os.path.dirname(os.path.abspath(path)) or "/data/home"
    return shutil.disk_usage(target).free


def probe_media(source: str) -> tuple[float, list[dict], list[dict]]:
    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration:stream=index,codec_type,codec_name,channels,width,height:stream_tags=language,title",
        "-of", "json", source,
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    data = json.loads(res.stdout)

    dur = float(data.get("format", {}).get("duration", 0) or 0)
    if dur <= 0:
        raise ValueError("Invalid duration from ffprobe")

    audio_streams = []
    subtitle_streams = []
    audio_idx = 0
    sub_idx = 0
    for s in data.get("streams", []):
        ctype = s.get("codec_type")
        tags = s.get("tags") or {}
        if ctype == "audio":
            audio_streams.append({
                "audio_idx": audio_idx,
                "stream_index": s.get("index"),
                "codec": s.get("codec_name", "unknown"),
                "channels": s.get("channels", 2),
                "lang": tags.get("language", "und"),
                "title": tags.get("title", ""),
            })
            audio_idx += 1
        elif ctype == "subtitle":
            subtitle_streams.append({
                "sub_idx": sub_idx,
                "stream_index": s.get("index"),
                "codec": s.get("codec_name", "unknown"),
                "lang": tags.get("language", "und"),
                "title": tags.get("title", ""),
            })
            sub_idx += 1

    return dur, audio_streams, subtitle_streams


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


def pick_random_window(duration: float, min_dur: float, max_dur: float, seed: int | None = None) -> tuple[float, float]:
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
    vcodec: str = "h264",
    crop: str | None = None,
    vf_extra: str | None = None,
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
    filters: list[str] = []

    if crop:
        filters.append(f"crop={crop}")

    if vcodec != "copy":
        filters.append(f"scale=-2:{height}:flags=lanczos")

    if vf_extra:
        filters.append(vf_extra)

    wm_meta = None
    if watermark and vcodec != "copy":
        rng = random.Random(wm_seed) if wm_seed is not None else random
        chosen_pos = wm_pos
        if wm_pos == "random":
            chosen_pos = rng.choice(["bottom-right", "bottom-left", "top-right", "top-left"])

        if wm_start is not None:
            start_t = float(wm_start)
            dur_t = float(wm_duration) if wm_duration is not None else rng.uniform(wm_min_dur, wm_max_dur)
            end_t = start_t + dur_t
        else:
            start_t, end_t = pick_random_window(duration=video_duration, min_dur=wm_min_dur, max_dur=wm_max_dur, seed=wm_seed)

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
        wm_meta = {"text": watermark, "pos": chosen_pos, "start": start_t, "end": end_t, "font": font_path or "system-default"}

    return (",".join(filters) if filters else "null"), wm_meta


def prompt_str(label: str, default: str | None = None) -> str:
    suffix = f" [{default}]" if default is not None and default != "" else ""
    val = input(f"{label}{suffix}: ").strip()
    return val if val else (default or "")


def run_wizard(args, audio_streams: list[dict], subtitle_streams: list[dict], duration: float):
    print("\n--- Full FFmpeg Encode Setup ---")
    print(f"Duration: {duration:.1f}s ({duration/60:.1f} min) | Audio tracks: {len(audio_streams)} | Subs: {len(subtitle_streams)}")
    for a in audio_streams:
        print(f"  [a:{a['audio_idx']}] lang={a['lang']} codec={a['codec']} ch={a['channels']} {a['title']}")

    q_in = prompt_str("Quality (1080p/720p/480p/700mb/400mb/250mb)", args.quality).lower()
    if q_in in PRESETS:
        args.quality = q_in

    vc_in = prompt_str("Video codec (h264/hevc10/hevc8/copy)", args.vcodec).lower()
    if vc_in in {"h264", "hevc10", "hevc8", "copy"}:
        args.vcodec = vc_in

    rate_in = prompt_str("Rate mode (bitrate/crf)", args.rate_mode).lower()
    if rate_in in {"bitrate", "crf"}:
        args.rate_mode = rate_in

    if args.rate_mode == "crf":
        args.crf = int(prompt_str("CRF value (16-32)", str(args.crf)))
    else:
        default_mb = args.size_mb if args.size_mb else PRESETS[args.quality]["default_mb"]
        args.size_mb = float(prompt_str("Target size in MB", str(int(default_mb))))

    p_in = prompt_str("Preset (ultrafast/superfast/veryfast/faster/fast/medium/slow)", args.preset).lower()
    if p_in in {"ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow"}:
        args.preset = p_in

    if audio_streams:
        am_in = prompt_str("Audio mode (all/first/select/none)", args.audio_mode).lower()
        if am_in in {"all", "first", "select", "none"}:
            args.audio_mode = am_in
        if args.audio_mode == "select":
            args.audio_tracks = prompt_str("Audio track indices (e.g. 0,1)", args.audio_tracks or "0")
        if args.audio_mode != "none":
            ac_in = prompt_str("Audio codec (aac/opus/ac3/eac3/copy)", args.acodec).lower()
            if ac_in in {"aac", "opus", "ac3", "eac3", "copy"}:
                args.acodec = ac_in
            if args.acodec != "copy":
                ch_in = prompt_str("Audio channels (auto/2/6/1)", str(args.audio_channels)).lower()
                if ch_in in {"auto", "2", "6", "1"}:
                    args.audio_channels = ch_in
                default_kbps = args.audio_bitrate or PRESETS[args.quality]["audio_kbps"]
                args.audio_bitrate = int(prompt_str("Audio bitrate kbps per track", str(default_kbps)))
    else:
        args.audio_mode = "none"

    if subtitle_streams:
        args.map_subs = prompt_str("Map subtitles? (y/n)", "y" if args.map_subs else "n").lower() in {"y", "yes", "1"}

    args.crop = prompt_str("Crop filter (optional, e.g. iw:ih-160:0:80)", args.crop or "") or None
    args.vf_extra = prompt_str("Extra -vf filter (optional)", args.vf_extra or "") or None
    args.af_extra = prompt_str("Extra -af filter (optional)", args.af_extra or "") or None
    args.start = prompt_str("Trim start sec (optional)", args.start or "") or None
    args.duration_clip = prompt_str("Trim duration sec (optional)", args.duration_clip or "") or None

    wm_in = prompt_str("Watermark text (empty = none)", args.watermark or "")
    args.watermark = wm_in if wm_in else None
    if args.watermark:
        pos_in = prompt_str("Watermark pos (bottom-right/bottom-left/top-right/top-left/random)", args.wm_pos).lower()
        if pos_in in {"bottom-right", "bottom-left", "top-right", "top-left", "random"}:
            args.wm_pos = pos_in

    ext_default = ".mkv" if args.vcodec in {"hevc10", "hevc8", "copy"} else ".mp4"
    default_out = args.output or f"/data/home/out_{args.quality}_{args.vcodec}{ext_default}"
    args.output = prompt_str("Output file path", default_out)

    token_current = args.gofile_token or os.getenv("GOFILE_TOKEN") or ""
    up_default = "gofile" if (args.uploader == "gofile" or token_current) else "none"
    up_in = prompt_str("Uploader (gofile/none)", up_default).lower()
    args.uploader = up_in if up_in in {"gofile", "none"} else "none"
    if args.uploader == "gofile":
        tok_in = prompt_str("Gofile token", token_current)
        if tok_in:
            args.gofile_token = tok_in
        args.gofile_folder_name = prompt_str("Gofile folder name", args.gofile_folder_name or f"{args.quality}_{args.vcodec}")
        args.delete_after = prompt_str("Delete output after upload? (y/n)", "y" if args.delete_after else "n").lower() in {"y", "yes", "1"}


def build_video_args(args, height: int, target_mb: float, duration: float, audio_total_kbps: float, vf: str) -> list[str]:
    vcodec = args.vcodec
    if vcodec == "copy":
        return ["-map", "0:v:0", "-c:v", "copy"]

    base = ["-map", "0:v:0", "-vf", vf]
    if vcodec == "hevc10":
        base.extend(["-c:v", "libx265", "-preset", args.preset, "-pix_fmt", "yuv420p10le", "-x265-params", "profile=main10"])
    elif vcodec == "hevc8":
        base.extend(["-c:v", "libx265", "-preset", args.preset, "-pix_fmt", "yuv420p"])
    else:
        base.extend(["-c:v", "libx264", "-preset", args.preset, "-pix_fmt", "yuv420p"])

    if args.rate_mode == "crf":
        base.extend(["-crf", str(args.crf)])
    else:
        v_kbps = calc_video_kbps(target_mb, duration, audio_total_kbps)
        maxrate = int(v_kbps * 1.15)
        bufsize = int(v_kbps * 2.0)
        base.extend(["-b:v", f"{v_kbps}k", "-maxrate", f"{maxrate}k", "-bufsize", f"{bufsize}k"])
        print(f"[BITRATE] Video={v_kbps}k (max={maxrate}k, buf={bufsize}k)")
    return base


def build_audio_args(args, audio_streams: list[dict], default_kbps: int) -> tuple[list[str], float]:
    if not audio_streams or args.audio_mode == "none":
        return ["-an"], 0.0

    selected_indices: list[int] = []
    if args.audio_mode == "all":
        selected_indices = [a["audio_idx"] for a in audio_streams]
    elif args.audio_mode == "first":
        selected_indices = [audio_streams[0]["audio_idx"]]
    elif args.audio_mode == "select":
        for part in (args.audio_tracks or "0").split(","):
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

    acodec = args.acodec
    if acodec == "copy":
        return map_args + ["-c:a", "copy"], float(len(selected_indices) * 256)

    kbps = args.audio_bitrate or default_kbps
    codec_map = {"aac": "aac", "opus": "libopus", "ac3": "ac3", "eac3": "eac3"}
    ff_acodec = codec_map.get(acodec, "aac")

    cmd_a = map_args + ["-c:a", ff_acodec]
    if args.audio_channels != "auto":
        cmd_a.extend(["-ac", str(args.audio_channels)])
    if args.af_extra:
        cmd_a.extend(["-af", args.af_extra])
    cmd_a.extend(["-b:a", f"{kbps}k"])
    return cmd_a, float(len(selected_indices) * kbps)


def main():
    parser = argparse.ArgumentParser(description="Full FFmpeg encoder with smart <=5GB download-first logic.")
    parser.add_argument("url", help="Direct HTTP/HTTPS video URL or local file path")
    parser.add_argument("gofile_token_pos", nargs="?", help="Optional Gofile token")

    parser.add_argument("-q", "--quality", choices=list(PRESETS.keys()), default="720p")
    parser.add_argument("--vcodec", choices=["h264", "hevc10", "hevc8", "copy"], default="h264")
    parser.add_argument("--rate-mode", choices=["bitrate", "crf"], default="bitrate")
    parser.add_argument("--crf", type=int, default=22)
    parser.add_argument("-p", "--preset", choices=["ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow"], default="veryfast")
    parser.add_argument("--size-mb", type=float, help="Target size in MB")
    parser.add_argument("--duration", type=float, help="Override media duration in sec")
    parser.add_argument("-o", "--output", help="Output file path")
    parser.add_argument("--threads", type=int, default=0)

    # Smart download threshold
    parser.add_argument("--download-threshold-gb", type=float, default=5.0, help="Download remote URL first if size <= this GB")
    parser.add_argument("--force-stream", action="store_true", help="Always stream remote URL")
    parser.add_argument("--keep-download", action="store_true", help="Keep downloaded source file")

    # Trim / filters
    parser.add_argument("--start", help="Start offset (e.g. 00:01:00 or 60)")
    parser.add_argument("--duration-clip", help="Trim duration in seconds")
    parser.add_argument("--crop", help="FFmpeg crop filter expression")
    parser.add_argument("--vf-extra", help="Additional -vf filter chain")
    parser.add_argument("--af-extra", help="Additional -af filter chain")

    # Audio
    parser.add_argument("--audio-mode", choices=["all", "first", "select", "none"], default="all")
    parser.add_argument("--audio-tracks", help="Comma-separated audio indices")
    parser.add_argument("--acodec", choices=["aac", "opus", "ac3", "eac3", "copy"], default="aac")
    parser.add_argument("--audio-channels", choices=["auto", "2", "6", "1"], default="2")
    parser.add_argument("--audio-bitrate", type=int, help="Audio kbps per track")
    parser.add_argument("--map-subs", action="store_true", help="Copy subtitle streams if supported by container")

    # Watermark
    parser.add_argument("--watermark", help="Watermark text")
    parser.add_argument("--wm-start", type=float)
    parser.add_argument("--wm-duration", type=float)
    parser.add_argument("--wm-min-dur", type=float, default=15.0)
    parser.add_argument("--wm-max-dur", type=float, default=45.0)
    parser.add_argument("--wm-pos", choices=["bottom-right", "bottom-left", "top-right", "top-left", "random"], default="bottom-right")
    parser.add_argument("--wm-font")
    parser.add_argument("--wm-seed", type=int)

    # Upload & UX
    parser.add_argument("--uploader", choices=["none", "gofile"], default="none")
    parser.add_argument("--gofile-token")
    parser.add_argument("--gofile-folder-name")
    parser.add_argument("--no-auto-folder", action="store_true")
    parser.add_argument("--delete-after", action="store_true")
    parser.add_argument("--non-interactive", action="store_true")

    args = parser.parse_args()
    if args.gofile_token_pos and not args.gofile_token:
        args.gofile_token = args.gofile_token_pos
        if args.uploader == "none":
            args.uploader = "gofile"

    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        sys.exit("ffmpeg / ffprobe not found in PATH")

    raw_source = resolve_input_source(args.url)
    remote_input = is_http_url(raw_source)
    input_source = raw_source
    downloaded_temp = None

    if remote_input and not args.force_stream:
        size_bytes = probe_remote_size_bytes(raw_source)
        threshold_bytes = int(args.download_threshold_gb * (1024 ** 3))
        if size_bytes:
            print(f"[PROBE] Remote size: {size_bytes / (1024**3):.2f} GB (threshold: {args.download_threshold_gb:.2f} GB)")
        else:
            print("[PROBE] Remote size unknown; checking free disk before download...")

        can_download = (size_bytes is not None and size_bytes <= threshold_bytes)
        free_bytes = free_disk_bytes("/data/home")
        if can_download and free_bytes > int(size_bytes * 1.4) + (1024 ** 3):
            dl_path = "/data/home/_dl_source.bin"
            print(f"[DOWNLOAD] Downloading to {dl_path}...")
            if download_file(raw_source, dl_path):
                input_source = dl_path
                downloaded_temp = dl_path
                remote_input = False
                print("[DOWNLOAD] Complete. Switching to local encode.")
            else:
                print("[FALLBACK] Download failed. Proceeding with stream encode.")
        else:
            print("[STREAM] Size > threshold or unknown/low disk. Using stream encode.")

    probed_duration, audio_streams, subtitle_streams = probe_media(input_source)
    duration = args.duration if args.duration else probed_duration

    if not args.non_interactive:
        run_wizard(args, audio_streams, subtitle_streams, duration)

    prof = PRESETS[args.quality]
    target_mb = args.size_mb if args.size_mb else prof["default_mb"]
    height = prof["height"]

    audio_args, audio_total_kbps = build_audio_args(args, audio_streams, prof["audio_kbps"])
    vf, wm_meta = build_vf(
        height=height,
        vcodec=args.vcodec,
        crop=args.crop,
        vf_extra=args.vf_extra,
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

    out_ext = ".mkv" if args.vcodec in {"hevc10", "hevc8", "copy"} or args.acodec in {"opus", "eac3"} else ".mp4"
    out_file = os.path.abspath(os.path.expanduser(args.output or f"/data/home/out_{args.quality}_{args.vcodec}{out_ext}"))
    os.makedirs(os.path.dirname(out_file), exist_ok=True)

    video_args = build_video_args(args, height, target_mb, duration, audio_total_kbps, vf)

    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "warning", "-stats"]
    if remote_input:
        cmd.extend(["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5"])
    if args.start:
        cmd.extend(["-ss", str(args.start)])
    cmd.extend(["-i", input_source])
    if args.duration_clip:
        cmd.extend(["-t", str(args.duration_clip)])

    cmd.extend(video_args)
    cmd.extend(audio_args)

    if args.map_subs and subtitle_streams:
        cmd.extend(["-map", "0:s?", "-c:s", "copy"])

    if out_file.lower().endswith(".mp4") and args.vcodec != "copy":
        cmd.extend(["-movflags", "+faststart"])
    if args.threads > 0:
        cmd.extend(["-threads", str(args.threads)])

    cmd.extend(["-y", out_file])

    print(
        f"[INFO] Mode={'STREAM' if remote_input else 'LOCAL'} | Quality={args.quality} | "
        f"VCodec={args.vcodec} | ACodec={args.acodec}({args.audio_channels}ch) | Preset={args.preset}"
    )
    if wm_meta:
        print(f"[WM] '{wm_meta['text']}' | pos={wm_meta['pos']} | {wm_meta['start']}s–{wm_meta['end']}s")

    subprocess.run(cmd, check=True)
    print(f"[DONE] Saved: {out_file}")

    if downloaded_temp and not args.keep_download and os.path.exists(downloaded_temp):
        os.remove(downloaded_temp)
        print(f"[CLEANUP] Removed temp download {downloaded_temp}")

    if args.uploader == "gofile":
        token = args.gofile_token or os.getenv("GOFILE_TOKEN")
        folder_name = args.gofile_folder_name or f"{args.quality}_{args.vcodec}"
        print(f"[UPLOAD] Uploading {out_file} to Gofile...")
        link = upload_gofile(out_file, token=token, auto_create_folder=not args.no_auto_folder, folder_name=folder_name)
        print(f"[LINK] {link}")

        if args.delete_after and os.path.exists(out_file):
            os.remove(out_file)
            print(f"[CLEANUP] Removed {out_file}")


if __name__ == "__main__":
    main()
