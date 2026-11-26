"""Moving-shots stage: keyframe -> short clip per shot.

Backends (storyboard.moving_shots.backend):
  wan       Wan 2.2 TI2V-5B image-to-video, run on Kaggle (notebooks/wan22_ti2v_kaggle.ipynb) and
            imported with `python -m pipeline.kaggle import <download>`. Clips live in outputs/clips/wan/.
  kenburns  Local FFmpeg pan/zoom over the keyframe (outputs/clips/kenburns/). Always kept fresh,
            so every shot without a fresh Wan clip still moves: the film never blocks on the GPU queue.

A Wan clip counts as fresh only if it was made from the current keyframe (sha256), motion prompt and
Wan settings, so editing one shot invalidates exactly that shot's clip.

Usage:  python -m pipeline.moving_shots [--shots s03] [--force]
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pipeline import keyframes, media, utils

log = logging.getLogger("pipeline.moving_shots")
STAGE = "moving_shots"
WAN_DIR = utils.CLIPS_DIR / "wan"
KB_DIR = utils.CLIPS_DIR / "kenburns"
KB_SHORT_SIDE = 1080
KB_SPARE_S = 0.5      # render a little longer than the shot so assembly can trim instead of stretch

WAN_DEFAULTS = {"model": "Wan-AI/Wan2.2-TI2V-5B-Diffusers", "max_area": 480 * 832, "num_frames": 121,
                "steps": 30, "guidance": 5.0, "base_seed": 2026}
WAN_NEGATIVE = ("blurry, distorted face, extra fingers, deformed hands, text, subtitles, watermark, "
                "static frame, flicker, oversaturated, low quality")


def wan_path(shot_id: str) -> Path:
    return WAN_DIR / f"{shot_id}.mp4"


def kenburns_path(shot_id: str) -> Path:
    return KB_DIR / f"{shot_id}.mp4"


def wan_settings(sb: dict) -> dict:
    return {**WAN_DEFAULTS, **sb["moving_shots"].get("wan", {})}


def wan_prompt(shot: dict) -> str:
    return f"{shot['motion_prompt'].rstrip('. ')}. {shot['image_prompt'].rstrip('. ')}."


def wan_inputs(sb: dict, shot: dict) -> dict | None:
    kf = keyframes.keyframe_path(shot["id"])
    if not kf.exists():
        return None
    w = wan_settings(sb)
    return {"backend": "wan", "model": w["model"], "keyframe_sha256": utils.file_sha256(kf),
            "prompt": wan_prompt(shot), "negative_prompt": WAN_NEGATIVE, "max_area": w["max_area"],
            "num_frames": w["num_frames"], "steps": w["steps"], "guidance": w["guidance"],
            "seed": utils.derive_seed(w["base_seed"], f"wan:{shot['id']}")}


def kenburns_inputs(sb: dict, shot: dict) -> dict | None:
    kf = keyframes.keyframe_path(shot["id"])
    if not kf.exists():
        return None
    return {"backend": "kenburns", "keyframe_sha256": utils.file_sha256(kf),
            "frames": round((float(shot["duration"]) + KB_SPARE_S) * utils.FPS),
            "direction": shot.get("kenburns", "in"), "zoom": sb["moving_shots"].get("kenburns_zoom", 0.1),
            "short_side": KB_SHORT_SIDE}


def backend_for(sb: dict, shot: dict) -> str:
    """The shot's own motion_backend if set (e.g. kenburns after a bad Wan clip), else the film-wide backend."""
    return shot.get("motion_backend") or sb["moving_shots"]["backend"]


def best_clip(sb: dict, shot: dict) -> tuple[Path | None, str | None]:
    """The clip assembly should use: a fresh Wan clip if the shot's backend is wan, else a fresh Ken Burns clip."""
    if backend_for(sb, shot) == "wan":
        wi = wan_inputs(sb, shot)
        if wi and utils.is_fresh(wan_path(shot["id"]), wi):
            return wan_path(shot["id"]), "wan"
    ki = kenburns_inputs(sb, shot)
    if ki and utils.is_fresh(kenburns_path(shot["id"]), ki):
        return kenburns_path(shot["id"]), "kenburns"
    return None, None


def _even(x: float) -> int:
    return max(2, int(round(x / 2)) * 2)


def render_kenburns(keyframe: Path, out: Path, *, frames: int, direction: str, zoom: float) -> None:
    from PIL import Image
    with Image.open(keyframe) as img:
        w, h = img.size
    s = KB_SHORT_SIDE / min(w, h)
    ow, oh = _even(w * s), _even(h * s)
    n = max(frames - 1, 1)
    z = {"in": f"1+{zoom}*on/{n}", "out": f"{1 + zoom}-{zoom}*on/{n}",
         "left": f"{1 + zoom}", "right": f"{1 + zoom}", "none": "1"}[direction]
    x = {"left": f"(iw-iw/zoom)*(1-on/{n})", "right": f"(iw-iw/zoom)*on/{n}"}.get(direction, "iw/2-(iw/zoom/2)")
    y = "ih/2-(ih/zoom/2)"
    # Upscale 2x first so sub-pixel zoom steps do not jitter.
    vf = (f"scale={2 * ow}:{2 * oh}:flags=lanczos,zoompan=z='{z}':x='{x}':y='{y}':d={frames}:s={ow}x{oh}"
          f":fps={utils.FPS},setsar=1,format=yuv420p")
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.stem + ".part.mp4")
    media.run_ffmpeg(["-i", keyframe, "-vf", vf, "-frames:v", frames, "-c:v", "libx264", "-preset", "veryfast",
                      "-crf", "18", "-an", tmp], f"ken burns {out.stem}")
    tmp.replace(out)


def ensure_kenburns(sb: dict, shot: dict, force: bool = False) -> tuple[Path, bool]:
    """Make sure a fresh Ken Burns clip exists. Returns (path, generated_now)."""
    inputs = kenburns_inputs(sb, shot)
    if inputs is None:
        raise FileNotFoundError(f"{shot['id']}: keyframe missing; run the keyframes stage first")
    out = kenburns_path(shot["id"])
    if not force and utils.is_fresh(out, inputs):
        return out, False
    with utils.Stopwatch() as sw:
        render_kenburns(keyframes.keyframe_path(shot["id"]), out, frames=inputs["frames"],
                        direction=inputs["direction"], zoom=inputs["zoom"])
    utils.write_meta(out, inputs, model_used="ffmpeg-zoompan")
    utils.log_run(stage=STAGE, provider="local-ffmpeg", model="ffmpeg-zoompan", shot_id=shot["id"],
                  parameters={k: v for k, v in inputs.items() if k != "keyframe_sha256"}, latency_s=sw.elapsed,
                  cost_usd=0.0, cost_basis="local CPU", output_path=out)
    return out, True


def run(sb: dict, *, shots: list[str] | None = None, force: bool = False, offline: bool = False,
        **_: object) -> utils.StageReport:
    report = utils.StageReport(STAGE)
    need_wan, chosen_kb = [], []
    for shot in utils.select_shots(sb, shots):
        sid = shot["id"]
        use_wan = backend_for(sb, shot) == "wan"
        if not use_wan and sb["moving_shots"]["backend"] == "wan":
            chosen_kb.append(sid)
        if use_wan:
            wi = wan_inputs(sb, shot)
            if wi and utils.is_fresh(wan_path(sid), wi):
                report.cached.append(sid)
                continue
            need_wan.append(sid)
        try:
            _, generated = ensure_kenburns(sb, shot, force=force)
        except (FileNotFoundError, media.MediaError) as exc:
            report.failed[sid] = str(exc)
            continue
        (report.generated if generated else report.cached).append(sid)
        if use_wan:
            report.fallback.append(sid)
    if chosen_kb:
        report.notes.append(f"Ken Burns by choice (motion_backend in storyboard.json): {', '.join(chosen_kb)}")
    if need_wan:
        report.notes.append(f"{len(need_wan)} shot(s) use Ken Burns until a fresh Wan clip is imported: "
                            f"{', '.join(need_wan)}. Run `python run.py --pack` and the Kaggle notebook.")
    return report


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    p = argparse.ArgumentParser(prog="python -m pipeline.moving_shots")
    p.add_argument("--shots", nargs="+", metavar="ID")
    p.add_argument("--force", action="store_true", help="re-render Ken Burns clips")
    args = p.parse_args(argv)
    try:
        sb = utils.load_storyboard()
    except utils.StoryboardError as exc:
        log.error("%s", exc)
        return 2
    report = run(sb, shots=args.shots, force=args.force)
    print(report.summary())
    for note in report.notes:
        print("  note:", note)
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
