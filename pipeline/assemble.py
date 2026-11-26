"""Assembly stage: clips + narration + score -> outputs/film_9x16.mp4 and outputs/film_16x9.mp4

Everything is driven by storyboard.json and done in FFmpeg (no moviepy):
  * timeline   shot durations rounded to whole frames; cuts snapped to the score's beat grid
               (output.snap_cuts_to_beat); a shot is lengthened if its narration would be cut off
  * picture    each shot's best clip (fresh Wan clip, else Ken Burns), reframed to 9:16 and 16:9
               around the shot's `focus` point (crop, or blurred fill when a crop would lose too much)
  * subtitles  English, burned in (rendered with Pillow, overlaid by FFmpeg), at most 2 lines per cue
               and N characters per line; also written to outputs/subtitles_en.srt
  * sound      narration placed at each shot's offset; voice and score loudness-matched first;
               score ducked under the voice with sidechaincompress; final mix two-pass
               normalised to mix.target_lufs (about -14 LUFS) with a true-peak ceiling
  * end card   "Made with AI" + the models actually used, read from the outputs' metadata
Measured loudness, true peak and ducking depth are logged to runs.jsonl and outputs/assembly_report.json.

Usage:  python -m pipeline.assemble [--aspect 9x16|16x9] [--preview] [--radio-cut]
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import shutil
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np

from pipeline import media, moving_shots, music, narration, utils

log = logging.getLogger("pipeline.assemble")
STAGE = "assemble"
FPS = utils.FPS
ASPECTS = {"9x16": (1080, 1920), "16x9": (1920, 1080)}
NARRATION_TAIL_S = 0.35       # silence kept after the last word before a cut
SUB_HOLD_S = 0.4              # subtitle stays this long after the voice stops
CROP_MIN_KEEP = 0.5           # crop if it keeps >= 50% of the frame width/height, else blurred fill
AAC_TP_MARGIN_DB = 0.7       # headroom for peaks added by AAC encoding
MAX_STRETCH = 1.5             # slow a short clip down at most this much, then hold the last frame

PRETTY = {
    "@cf/black-forest-labs/flux-2-klein-4b": "FLUX.2 [klein] 4B",
    "@cf/black-forest-labs/flux-1-schnell": "FLUX.1 [schnell]",
    "gtts": "Google Translate TTS (gTTS)",
    "wan": "Wan 2.2 TI2V-5B",
    "kenburns": "FFmpeg pan and zoom",
}


# ---------------------------------------------------------------------------
# Timeline
# ---------------------------------------------------------------------------

def build_timeline(shots: list[dict], narr_durations: dict[str, float], *, default_offset: float,
                   bpm: int | None = None, snap: bool = False) -> tuple[list[dict], list[str]]:
    """Frame-exact cut points. Cuts snap to the nearest beat; a shot grows if its voice needs more time,
    pushing later shots back (snapping never accumulates drift: each cut snaps near its ideal time)."""
    beat = 60.0 / bpm if (snap and bpm) else None
    timeline, warnings = [], []
    start_f, ideal, shift = 0, 0.0, 0.0
    for shot in shots:
        sid = shot["id"]
        ideal += float(shot["duration"])
        start = start_f / FPS
        offset = float(shot.get("narration_offset_s", default_offset))
        nd = narr_durations.get(sid)
        required = offset + nd + NARRATION_TAIL_S if nd else 1.0
        end = max(ideal + shift, start + required)
        if end > ideal + shift + 1e-6:
            warnings.append(f"{sid}: narration needs {required:.2f}s; shot lengthened by "
                            f"{end - (ideal + shift):.2f}s (shorten the line or raise its duration)")
            shift = end - ideal
        if beat:
            snapped = round(end / beat) * beat
            if snapped < start + required - 1e-6:
                snapped = math.ceil((start + required) / beat) * beat
            end = snapped
        end_f = max(start_f + FPS, int(round(end * FPS)))
        timeline.append({"id": sid, "start_f": start_f, "end_f": end_f, "frames": end_f - start_f,
                         "start": start_f / FPS, "end": end_f / FPS,
                         "narr_start": start + offset if nd else None, "narr_dur": nd})
        start_f = end_f
    return timeline, warnings


# ---------------------------------------------------------------------------
# Subtitles
# ---------------------------------------------------------------------------

def wrap_words(text: str, max_chars: int) -> list[str]:
    lines, cur = [], ""
    for word in text.split():
        if cur and len(cur) + 1 + len(word) > max_chars:
            lines.append(cur)
            cur = word
        else:
            cur = f"{cur} {word}".strip()
    if cur:
        lines.append(cur)
    return lines


def subtitle_cues(text: str, start: float, end: float, max_chars: int, max_lines: int = 2) -> list[tuple[float, float, list[str]]]:
    """Split a subtitle into cues of <= max_lines lines, timed in proportion to their length."""
    lines = wrap_words(text, max_chars)
    groups = [lines[i:i + max_lines] for i in range(0, len(lines), max_lines)]
    weights = [len(" ".join(g)) for g in groups]
    total = sum(weights) or 1
    cues, t = [], start
    for g, w in zip(groups, weights):
        d = (end - start) * w / total
        cues.append((t, t + d, g))
        t += d
    return cues


def _srt_time(t: float) -> str:
    ms = int(round(t * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def write_srt(path: Path, cues: list[tuple[float, float, list[str]]]) -> None:
    blocks = [f"{i}\n{_srt_time(a)} --> {_srt_time(b)}\n" + "\n".join(lines) + "\n"
              for i, (a, b, lines) in enumerate(cues, 1)]
    path.write_text("\n".join(blocks), encoding="utf-8")


# ---------------------------------------------------------------------------
# Fonts and cards (Pillow)
# ---------------------------------------------------------------------------

_FONTS = {
    "regular": ["C:/Windows/Fonts/segoeui.ttf", "C:/Windows/Fonts/arial.ttf",
                "/System/Library/Fonts/Supplemental/Arial.ttf", "/Library/Fonts/Arial.ttf",
                "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"],
    "bold": ["C:/Windows/Fonts/segoeuib.ttf", "C:/Windows/Fonts/arialbd.ttf",
             "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
             "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
             "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"],
    "ethiopic": ["C:/Windows/Fonts/nyala.ttf", "C:/Windows/Fonts/ebrima.ttf",
                 "/usr/share/fonts/truetype/noto/NotoSansEthiopic-Regular.ttf",
                 "/usr/share/fonts/opentype/noto/NotoSansEthiopic-Regular.ttf",
                 "/usr/share/fonts/truetype/abyssinica/AbyssinicaSIL-Regular.ttf"],
}


def find_font(kind: str) -> str | None:
    """Font file for 'regular', 'bold' or 'ethiopic': env override, then assets/fonts/, then system fonts."""
    import os
    candidates = [os.environ.get({"regular": "SUBTITLE_FONT", "bold": "TITLE_FONT", "ethiopic": "ETHIOPIC_FONT"}[kind], "")]
    local_dir = utils.ROOT_DIR / "assets" / "fonts"
    if local_dir.exists():
        for p in sorted(local_dir.glob("*.tt[fc]")):
            if (kind == "ethiopic") == ("ethiopic" in p.name.lower()):
                candidates.append(str(p))
    for cand in candidates + _FONTS[kind]:
        if cand and Path(cand).exists():
            return cand
    return None


def load_font(kind: str, size: int):
    from PIL import ImageFont
    path = find_font(kind) or (find_font("regular") if kind == "bold" else None)
    if path:
        return ImageFont.truetype(path, size)
    if kind == "ethiopic":
        return None
    return ImageFont.load_default(size=size)


def render_subtitle_png(lines: list[str], W: int, H: int, out: Path, vertical: bool) -> None:
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    size = int((0.030 if vertical else 0.048) * H)
    while True:  # shrink until the widest line fits in 92% of the frame (fonts differ per OS)
        font = load_font("bold", size)
        widths = [d.textlength(line, font=font) for line in lines]
        pad_x, pad_y = int(size * 0.6), int(size * 0.35)
        if max(widths) + 2 * pad_x <= 0.92 * W or size <= 12:
            break
        size = int(size * 0.94)
    line_h = int(size * 1.25)
    box_w, box_h = int(max(widths)) + 2 * pad_x, line_h * len(lines) + 2 * pad_y
    bottom = int(H * (0.80 if vertical else 0.92))          # keep clear of TikTok/Reels UI at the bottom
    x0, y0 = (W - box_w) // 2, bottom - box_h
    d.rounded_rectangle([x0, y0, x0 + box_w, bottom], radius=int(size * 0.4), fill=(0, 0, 0, 150))
    for i, (line, w) in enumerate(zip(lines, widths)):
        d.text(((W - w) / 2, y0 + pad_y + i * line_h), line, font=font, fill=(255, 255, 255, 255),
               stroke_width=max(1, size // 22), stroke_fill=(0, 0, 0, 255))
    img.save(out)


def render_end_card(sb: dict, credits: list[str], W: int, H: int, out: Path) -> None:
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (W, H), (18, 14, 11))
    d = ImageDraw.Draw(img)
    unit = min(W, H)
    max_w = int(W * 0.84)
    blocks: list[tuple[str, object, tuple[int, int, int], float]] = []

    def add(text: str, kind: str, rel: float, color: tuple[int, int, int], gap: float = 0.5) -> None:
        font = load_font(kind, max(12, int(unit * rel)))
        if font is None:
            return
        for line in _wrap_px(d, text, font, max_w):
            blocks.append((line, font, color, gap))

    add(sb["story"]["title"], "bold", 0.075, (245, 236, 220), 0.9)
    if sb["story"].get("title_local"):
        add(sb["story"]["title_local"], "ethiopic", 0.055, (245, 236, 220), 0.9)
    add("MADE WITH AI", "bold", 0.050, (214, 168, 74), 1.2)
    real = [c["name"] for c in sb["characters"] if c["real_person"]]
    disclosure = ("Real people shown or voiced appear with their recorded consent."
                  if real else "The people in this film are AI-generated and do not depict real individuals.")
    add(disclosure, "regular", 0.032, (225, 218, 205), 0.7)
    for c in credits:
        add(c, "regular", 0.027, (190, 182, 170), 0.5)
    for line in sb["output"].get("end_card_lines", []):
        add(line, "regular", 0.032, (225, 218, 205), 0.9)
    if sb["story"].get("director"):
        add(f"A film by {sb['story']['director']}", "regular", 0.032, (225, 218, 205), 0.9)

    heights = [int(f.size * (1.25 + g)) for _, f, _, g in blocks]
    y = (H - sum(heights)) // 2
    for (text, font, color, _), h in zip(blocks, heights):
        w = d.textlength(text, font=font)
        d.text(((W - w) / 2, y), text, font=font, fill=color)
        y += h
    img.save(out)


def _wrap_px(d, text: str, font, max_w: int) -> list[str]:
    lines, cur = [], ""
    for word in text.split():
        trial = f"{cur} {word}".strip()
        if cur and d.textlength(trial, font=font) > max_w:
            lines.append(cur)
            cur = word
        else:
            cur = trial
    return lines + ([cur] if cur else [])


# ---------------------------------------------------------------------------
# Picture
# ---------------------------------------------------------------------------

def _even(x: float) -> int:
    return max(2, int(round(x / 2)) * 2)


def fit_filter(src_w: int, src_h: int, W: int, H: int, focus: tuple[float, float]) -> tuple[str, str]:
    """Filtergraph fragment [pre] -> [fit] reframing the source to W x H. Returns (fragment, mode)."""
    src_ar, tgt_ar = src_w / src_h, W / H
    keep = min(src_ar / tgt_ar, tgt_ar / src_ar)
    if keep >= CROP_MIN_KEEP:
        if src_ar > tgt_ar:
            sw, sh = _even(src_w * H / src_h), H
        else:
            sw, sh = W, _even(src_h * W / src_w)
        x = min(max(int((sw - W) * focus[0]), 0), sw - W)
        y = min(max(int((sh - H) * focus[1]), 0), sh - H)
        return f"[pre]scale={sw}:{sh}:flags=lanczos,crop={W}:{H}:{x}:{y},setsar=1[fit]", "crop"
    fw, fh = (W, _even(src_h * W / src_w)) if src_ar > tgt_ar else (_even(src_w * H / src_h), H)
    bw, bh = _even(W / 4), _even(H / 4)
    return (f"[pre]split=2[pa][pb];[pa]scale={bw}:{bh}:force_original_aspect_ratio=increase,crop={bw}:{bh},"
            f"boxblur=8:2,scale={W}:{H},eq=brightness=-0.08[bg];[pb]scale={fw}:{fh}:flags=lanczos[fg];"
            f"[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1[fit]"), "blur-fill"


def render_segment(clip: Path, frames: int, W: int, H: int, focus: tuple[float, float],
                   cues: list[tuple[float, float, Path]], out: Path, fade_in: bool) -> str:
    src_w, src_h = media.video_size(clip)
    target = frames / FPS
    src_dur = media.duration(clip)
    stretch = 1.0 if src_dur >= target else min(target / src_dur, MAX_STRETCH)
    fit, mode = fit_filter(src_w, src_h, W, H, focus)
    graph = [f"[0:v]setpts={stretch:.5f}*PTS,fps={FPS}[pre]", fit,
             f"[fit]tpad=stop_mode=clone:stop_duration={target:.3f},trim=end_frame={frames},setpts=PTS-STARTPTS"
             + (",fade=t=in:st=0:d=0.8" if fade_in else "") + "[v0]"]
    args: list = ["-i", clip]
    for i, (a, b, png) in enumerate(cues):
        args += ["-i", png]
        graph.append(f"[v{i}][{i + 1}:v]overlay=0:0:enable='between(t,{a:.3f},{b:.3f})'[v{i + 1}]")
    # Every segment leaves as limited ("tv") range. Keyframes are JPEGs (full range) while Wan clips are limited
    # range; concatenating mixed ranges with -c copy makes some shots look washed out or crushed.
    graph.append(f"[v{len(cues)}]scale=out_range=tv,format=yuv420p[vout]")
    args += ["-filter_complex", ";".join(graph), "-map", "[vout]", "-frames:v", frames, "-r", FPS,
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-color_range", "tv",
             "-an", out]
    media.run_ffmpeg(args, f"segment {out.stem}")
    return mode + (f", slowed x{stretch:.2f}" if stretch > 1.0 else "")


def render_card_segment(png: Path, seconds: float, out: Path) -> None:
    frames = int(round(seconds * FPS))
    media.run_ffmpeg(["-loop", "1", "-i", png, "-vf",
                      f"fps={FPS},fade=t=in:st=0:d=0.6,scale=out_range=tv,format=yuv420p",
                      "-frames:v", frames, "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                      "-tune", "stillimage", "-color_range", "tv", "-an", out], "end card")


# ---------------------------------------------------------------------------
# Sound
# ---------------------------------------------------------------------------

def build_audio(sb: dict, timeline: list[dict], score: Path, total_s: float, work: Path) -> dict:
    mix = sb["mix"]
    work.mkdir(parents=True, exist_ok=True)
    voice_raw, voice = work / "voice_raw.wav", work / "voice.wav"
    music_raw, music_n = work / "music_raw.wav", work / "music.wav"
    ducked, mixed, final = work / "music_ducked.wav", work / "mix.wav", work / "final_audio.wav"

    narrated = [t for t in timeline if t["narr_dur"]]
    if narrated:
        args, chains = [], []
        for i, t in enumerate(narrated):
            args += ["-i", narration.narration_path(t["id"])]
            ms = int(round(t["narr_start"] * 1000))
            chains.append(f"[{i}:a]aresample=48000,aformat=channel_layouts=stereo,adelay={ms}|{ms}[a{i}]")
        labels = "".join(f"[a{i}]" for i in range(len(narrated)))
        chains.append(f"{labels}amix=inputs={len(narrated)}:normalize=0:duration=longest,"
                      f"apad=whole_dur={total_s:.3f},atrim=0:{total_s:.3f}[v]")
        media.run_ffmpeg(args + ["-filter_complex", ";".join(chains), "-map", "[v]", "-c:a", "pcm_f32le",
                                 voice_raw], "voice track")
        voice_m = media.loudnorm_two_pass(voice_raw, voice, mix["voice_lufs"], -2.0)
    else:
        media.run_ffmpeg(["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", f"{total_s:.3f}",
                          "-c:a", "pcm_f32le", voice], "silent voice track")
        voice_m = {"lufs": None}

    fade_out = min(3.5, total_s / 4)
    media.run_ffmpeg(["-i", score, "-af",
                      f"aresample=48000,aformat=channel_layouts=stereo,apad=whole_dur={total_s:.3f},"
                      f"atrim=0:{total_s:.3f},afade=t=in:st=0:d=1.0,afade=t=out:st={total_s - fade_out:.3f}:d={fade_out:.3f}",
                      "-c:a", "pcm_f32le", music_raw], "score prep")
    music_m = media.loudnorm_two_pass(music_raw, music_n, mix["music_lufs"], -3.0)

    dk = mix["duck"]
    # sidechaincompress can end a few thousand samples early, and the length varied between identical runs
    # (FAILURES.md F27), so both outputs are padded and trimmed to the exact film length.
    exact = f"apad=whole_dur={total_s:.3f},atrim=0:{total_s:.3f}"
    graph = (f"[1:a]asplit=2[sc][vo];[0:a][sc]sidechaincompress=threshold={dk['threshold']}:ratio={dk['ratio']}"
             f":attack={dk['attack_ms']}:release={dk['release_ms']}:makeup=1:detection=rms,{exact},asplit=2[d1][d2];"
             f"[d1][vo]amix=inputs=2:normalize=0:duration=longest,{exact}[mix]")
    media.run_ffmpeg(["-i", music_n, "-i", voice, "-filter_complex", graph,
                      "-map", "[mix]", "-c:a", "pcm_f32le", mixed, "-map", "[d2]", "-c:a", "pcm_f32le", ducked],
                     "duck and mix")
    # Aim the WAV slightly under the ceiling, then encode once to AAC with a measured true-peak guard:
    # AAC adds inter-sample overshoot to dense, limited audio (EXPERIMENTS.md E3).
    final_m = media.loudnorm_two_pass(mixed, final, mix["target_lufs"], mix["true_peak_db"] - AAC_TP_MARGIN_DB)
    aac = media.encode_aac_guarded(final, work / "final_audio.m4a", mix["true_peak_db"])
    if aac["correction_db"] < -1.5:
        log.warning("AAC true-peak guard had to lower the soundtrack by %.1f dB; check outputs/_work/assemble/audio",
                    -aac["correction_db"])
    stages = {name: media.measure_loudness(path) for name, path in
              (("voice", voice), ("music", music_n), ("mix", mixed), ("final_wav", final))}
    return {"final": work / "final_audio.m4a", "voice_lufs": voice_m["lufs"], "music_lufs": music_m["lufs"],
            "mix_lufs": final_m["lufs"], "final_loudnorm": final_m, "aac": aac, "stages": stages,
            "duck_depth_db": duck_depth(music_n, ducked, voice)}


def duck_depth(music_before: Path, music_after: Path, voice: Path, win_s: float = 0.05) -> float | None:
    """Mean gain change of the score (dB) in windows where the voice is speaking."""
    sr = 48000
    a, b, v = (media.read_audio_mono(p, sr) for p in (music_before, music_after, voice))
    n = int(win_s * sr)
    k = min(len(a), len(b), len(v)) // n
    if k == 0:
        return None

    def win_db(x: np.ndarray) -> np.ndarray:
        x = x[: k * n].reshape(k, n)
        return 20 * np.log10(np.sqrt(np.mean(x ** 2, axis=1)) + 1e-9)

    da, db, dv = win_db(a), win_db(b), win_db(v)
    active = (dv > -40) & (da > -60)
    return round(float(np.mean(db[active] - da[active])), 2) if active.any() else None


# ---------------------------------------------------------------------------
# Credits from the outputs' metadata (so the end card names what was really used)
# ---------------------------------------------------------------------------

def credits_lines(sb: dict, sources: dict[str, str], score_label: str) -> tuple[list[str], dict]:
    from pipeline import keyframes
    img_models = sorted({(utils.read_meta(keyframes.keyframe_path(s["id"])) or {}).get("model_used", "unknown")
                         for s in sb["shots"]})
    voices = sorted({(utils.read_meta(narration.narration_path(s["id"])) or {}).get("model_used", "unknown")
                     for s in sb["shots"] if s["narration"].strip()})
    motion: dict[str, int] = {}
    for kind in sources.values():
        motion[kind] = motion.get(kind, 0) + 1
    voice_names = ["Gemini TTS" if v.startswith("gemini") else PRETTY.get(v, v) for v in voices]
    lines = [
        "Images: " + ", ".join(PRETTY.get(m, m) for m in img_models),
        "Motion: " + ", ".join(f"{PRETTY[k]} ({n} shots)" for k, n in sorted(motion.items())),
        "Voice: " + ", ".join(voice_names) + " | Music: " + score_label,
    ]
    return lines, {"image_models": img_models, "voice_models": voices, "motion": motion, "score": score_label}


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------

def run(sb: dict, *, aspects: list[str] | None = None, preview: bool = False, radio_cut: bool = False,
        **_: object) -> utils.StageReport:
    report = utils.StageReport(STAGE)
    aspects = aspects or list(ASPECTS)
    work = utils.WORK_DIR / "assemble"
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)

    # Inputs: narration durations, clips, score.
    narr: dict[str, float] = {}
    for s in sb["shots"]:
        if s["narration"].strip():
            p = narration.narration_path(s["id"])
            if not p.exists():
                report.failed[s["id"]] = "narration missing; run the narration stage"
                continue
            narr[s["id"]] = media.duration(p)
    clips: dict[str, Path] = {}
    sources: dict[str, str] = {}
    if not radio_cut:
        for s in sb["shots"]:
            clip, kind = moving_shots.best_clip(sb, s)
            if clip is None:
                try:
                    clip, _ = moving_shots.ensure_kenburns(sb, s)
                    kind = "kenburns"
                except (FileNotFoundError, media.MediaError) as exc:
                    report.failed[s["id"]] = str(exc)
                    continue
            clips[s["id"]], sources[s["id"]] = clip, kind
    if report.failed:
        return report

    out_cfg = sb["output"]
    timeline, warnings = build_timeline(sb["shots"], narr, default_offset=sb["narration"]["offset_s"],
                                        bpm=sb["music"]["bpm"], snap=bool(out_cfg.get("snap_cuts_to_beat")))
    shots_s = timeline[-1]["end"]
    card_s = float(out_cfg["end_card_s"])
    total_s = shots_s + card_s
    score, score_label, score_warn = music.resolve_score(sb, utils.film_runtime(sb))  # planned length = cache key
    warnings += score_warn
    if not utils.MIN_FILM_S <= total_s <= utils.MAX_FILM_S:
        warnings.append(f"film is {total_s:.1f}s; the brief asks for {utils.MIN_FILM_S:g}-{utils.MAX_FILM_S:g}s")
    for w in warnings:
        log.warning(w)
    report.notes += warnings

    with utils.Stopwatch() as audio_sw:
        audio = build_audio(sb, timeline, score, total_s, work / "audio")
    shots_by_id = {s["id"]: s for s in sb["shots"]}

    # Subtitle cues (absolute times) per aspect; SRT from the 16:9 layout.
    def cues_for(max_chars: int) -> dict[str, list[tuple[float, float, list[str]]]]:
        res = {}
        for t in timeline:
            s = shots_by_id[t["id"]]
            if t["narr_dur"] and s.get("subtitle", "").strip():
                a = t["narr_start"]
                b = min(a + t["narr_dur"] + SUB_HOLD_S, t["end"] - 0.05)
                res[t["id"]] = subtitle_cues(s["subtitle"], a, b, max_chars)
        return res

    srt_cues = [c for cl in cues_for(out_cfg.get("subtitle_max_chars_16x9", 42)).values() for c in cl]
    srt_path = utils.OUTPUTS_DIR / "subtitles_en.srt"
    write_srt(srt_path, srt_cues)

    credits, credit_info = credits_lines(sb, sources, score_label)
    results: dict[str, dict] = {}

    if radio_cut:
        out = utils.OUTPUTS_DIR / "radio_cut.mp4"
        with utils.Stopwatch() as sw:
            media.run_ffmpeg(["-f", "lavfi", "-i", f"color=c=black:s=1280x720:r={FPS}", "-i", audio["final"],
                              "-map", "0:v", "-map", "1:a", "-shortest", "-c:v", "libx264", "-tune", "stillimage",
                              "-pix_fmt", "yuv420p", "-c:a", "copy", "-movflags", "+faststart", out],
                             "radio cut")
        results["radio"] = _finish(out, sw.elapsed + audio_sw.elapsed, "radio", audio, sources, score_label, sb)
        report.generated.append("radio_cut")
    else:
        for aspect in aspects:
            W, H = ASPECTS[aspect]
            if preview:
                W, H = _even(W / 2), _even(H / 2)
            vertical = H > W
            max_chars = out_cfg.get("subtitle_max_chars_9x16" if vertical else "subtitle_max_chars_16x9", 42)
            cues = cues_for(max_chars)
            seg_dir = work / aspect
            seg_dir.mkdir(parents=True)
            with utils.Stopwatch() as sw:
                seg_files, modes = [], {}
                for i, t in enumerate(timeline):
                    shot = shots_by_id[t["id"]]
                    pngs = []
                    for j, (a, b, lines) in enumerate(cues.get(t["id"], [])):
                        png = seg_dir / f"{t['id']}_sub{j}.png"
                        render_subtitle_png(lines, W, H, png, vertical)
                        pngs.append((a - t["start"], b - t["start"], png))
                    seg = seg_dir / f"seg_{i:02d}.mp4"
                    modes[t["id"]] = render_segment(clips[t["id"]], t["frames"], W, H,
                                                    tuple(shot.get("focus", [0.5, 0.5])), pngs, seg, fade_in=i == 0)
                    seg_files.append(seg)
                card_png, card_mp4 = seg_dir / "end_card.png", seg_dir / "seg_99_end_card.mp4"
                render_end_card(sb, credits, W, H, card_png)
                render_card_segment(card_png, card_s, card_mp4)
                seg_files.append(card_mp4)
                (seg_dir / "list.txt").write_text("".join(f"file '{p.name}'\n" for p in seg_files), encoding="utf-8")
                video_only = seg_dir / "video.mp4"
                media.run_ffmpeg(["-f", "concat", "-safe", "0", "-i", seg_dir / "list.txt", "-c", "copy", video_only],
                                 "concat")
                suffix = "_preview" if preview else ""
                out = utils.OUTPUTS_DIR / f"film_{aspect}{suffix}.mp4"
                media.run_ffmpeg(["-i", video_only, "-i", audio["final"], "-map", "0:v:0", "-map", "1:a:0",
                                  "-c:v", "copy", "-c:a", "copy", "-t", f"{total_s:.3f}",   # not -shortest (F27)
                                  "-movflags", "+faststart", "-metadata", f"title={sb['story']['title']}",
                                  "-metadata", "comment=Made with AI. " + " / ".join(credits), out], "mux")
                shutil.copy2(card_png, utils.OUTPUTS_DIR / f"end_card_{aspect}{suffix}.png")
            results[aspect] = _finish(out, sw.elapsed + audio_sw.elapsed, aspect, audio, sources, score_label, sb,
                                      extra={"reframe": modes, "size": f"{W}x{H}"})
            report.generated.append(out.name)
            if abs(results[aspect]["duration_s"] - total_s) > 1.5 / FPS:
                msg = (f"{out.name} is {results[aspect]['duration_s']:.2f}s but the timeline is {total_s:.2f}s; "
                       f"check outputs/_work/assemble/audio")
                log.warning(msg)
                warnings.append(msg)
                report.notes.append(msg)

    report_json = {
        "run_id": utils.RUN_ID, "title": sb["story"]["title"], "film_s": round(total_s, 3),
        "timeline": [{**t, "source": sources.get(t["id"]),
                      "clip": utils.rel(clips[t["id"]]) if t["id"] in clips else None} for t in timeline],
        "score": score_label, "audio": {k: v for k, v in audio.items() if k != "final"},
        "credits": credit_info, "outputs": results, "warnings": warnings, "subtitles": utils.rel(srt_path),
    }
    (utils.OUTPUTS_DIR / "assembly_report.json").write_text(json.dumps(report_json, indent=2, ensure_ascii=False),
                                                            encoding="utf-8")
    return report


def _finish(out: Path, latency: float, label: str, audio: dict, sources: dict, score_label: str, sb: dict,
            extra: dict | None = None) -> dict:
    measured = media.measure_loudness(out)
    dur = media.duration(out)
    info = {"file": utils.rel(out), "duration_s": round(dur, 3), "lufs": measured["lufs"],
            "true_peak_db": measured["true_peak_db"], "duck_depth_db": audio["duck_depth_db"],
            "aac_correction_db": audio["aac"]["correction_db"], **(extra or {})}
    utils.log_run(stage=STAGE, provider="local-ffmpeg", model="ffmpeg", shot_id=label,
                  parameters={"output": label, "mix": sb["mix"], "fps": FPS,
                              "snap_cuts_to_beat": sb["output"].get("snap_cuts_to_beat", False)},
                  latency_s=latency, cost_usd=0.0, cost_basis="local CPU", output_path=out,
                  extra={**info, "sources": sources, "score": score_label})
    log.info("%s: %.1fs, %.1f LUFS, true peak %.1f dBTP, music ducked %s dB under voice",
             out.name, dur, measured["lufs"], measured["true_peak_db"], audio["duck_depth_db"])
    return info


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    p = argparse.ArgumentParser(prog="python -m pipeline.assemble")
    p.add_argument("--aspect", choices=list(ASPECTS), action="append", help="render only this aspect (repeatable)")
    p.add_argument("--preview", action="store_true", help="half resolution, writes film_*_preview.mp4")
    p.add_argument("--radio-cut", action="store_true", help="narration + score over black (Phase 1 user test)")
    args = p.parse_args(argv)
    try:
        sb = utils.load_storyboard()
    except utils.StoryboardError as exc:
        log.error("%s", exc)
        return 2
    report = run(sb, aspects=args.aspect, preview=args.preview, radio_cut=args.radio_cut)
    print(report.summary())
    for n in report.notes:
        print("  note:", n)
    for k, v in report.failed.items():
        print(f"  FAILED {k}: {v}")
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
