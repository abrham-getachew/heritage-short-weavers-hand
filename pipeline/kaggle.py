"""Bridge to the GPU stages that run on Kaggle (Wan 2.2 moving shots, ACE-Step 1.5 music).

pack:    python -m pipeline.kaggle pack
         -> outputs/kaggle_bundle.zip  (manifest.json + storyboard.json + only the keyframes whose Wan
            clip is missing or stale). Upload it as a Kaggle Dataset named `heritage-bundle`.
import:  python -m pipeline.kaggle import path/to/kaggle_output.zip   (or an extracted folder)
         -> copies fresh clips to outputs/clips/wan/, candidates to outputs/music/candidates/,
            and appends the notebook's runs.jsonl lines (GPU latency, seeds, params) to runs.jsonl.

The manifest carries the exact cache inputs of each job, and the notebooks echo them back, so an
imported clip is accepted only if it still matches the current storyboard and keyframe.
"""

from __future__ import annotations

import argparse
import json
import logging
import shutil
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pipeline import keyframes, media, moving_shots, music, utils

log = logging.getLogger("pipeline.kaggle")
BUNDLE = utils.OUTPUTS_DIR / "kaggle_bundle.zip"


def pack(sb: dict, *, all_shots: bool = False, out: Path = BUNDLE) -> tuple[Path, dict]:
    film_s = utils.film_runtime(sb)
    wan_jobs = []
    for shot in sb["shots"]:
        if moving_shots.backend_for(sb, shot) != "wan":
            continue                                  # Ken Burns chosen for this shot (motion_backend)
        inputs = moving_shots.wan_inputs(sb, shot)
        if inputs is None:
            log.warning("%s: no keyframe yet, not packed", shot["id"])
            continue
        if all_shots or not utils.is_fresh(moving_shots.wan_path(shot["id"]), inputs):
            wan_jobs.append({"shot_id": shot["id"], "keyframe": f"keyframes/{shot['id']}.jpg", "inputs": inputs})
    job = music.music_job(sb, film_s)
    have = {c for c in music.candidates()
            if (m := utils.read_meta(music.CAND_DIR / f"{c}.wav"))
            and m.get("inputs_hash") == utils.inputs_hash(music.candidate_inputs(job, m["inputs"]["seed"]))}
    seeds_needed = [s for s in job["seeds"] if f"seed_{s}" not in have]
    manifest = {"created": datetime.now(timezone.utc).isoformat(timespec="seconds"), "pack_run_id": utils.RUN_ID,
                "title": sb["story"]["title"], "wan_jobs": wan_jobs,
                "music_job": {**job, "seeds": seeds_needed} if seeds_needed else None}
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        z.write(utils.STORYBOARD_PATH, "storyboard.json")
        for j in wan_jobs:
            z.write(keyframes.keyframe_path(j["shot_id"]), j["keyframe"])
    return out, manifest


def _append_runs(lines: list[dict]) -> int:
    existing = {(r.get("run_id"), r.get("timestamp"), r.get("shot_id"), r.get("stage")) for r in utils.read_runs()}
    added = 0
    with open(utils.RUNS_LOG_PATH, "a", encoding="utf-8") as fh:
        for r in lines:
            key = (r.get("run_id"), r.get("timestamp"), r.get("shot_id"), r.get("stage"))
            if key in existing:
                continue
            r = {**r, "imported": True}
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
            existing.add(key)
            added += 1
    return added


def _read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


class KaggleImportError(Exception):
    """The given Kaggle output is missing or is not a Kaggle output."""


def import_results(sb: dict, src: Path) -> dict:
    """Import Wan clips and ACE-Step candidates from a Kaggle output zip or folder."""
    src = Path(src)
    if not src.exists():                     # a wrong path used to import nothing, silently (FAILURES.md F24)
        raise KaggleImportError(f"{src} does not exist. Give the full path, e.g. $HOME\\Downloads\\wan_out.zip")
    given = src
    if src.is_file() and src.suffix == ".zip":
        dest = utils.WORK_DIR / "kaggle_import" / datetime.now().strftime("%Y%m%d_%H%M%S")
        dest.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(src) as z:
            z.extractall(dest)
        src = dest
    summary = {"wan_imported": [], "wan_stale": [], "music_imported": [], "log_lines": 0}
    shots = {s["id"]: s for s in sb["shots"]}

    for runs_file in src.rglob("wan_runs.jsonl"):
        lines = _read_jsonl(runs_file)
        summary["log_lines"] += _append_runs(lines)
        for r in lines:
            sid = r.get("shot_id")
            clip = runs_file.parent / "clips" / f"{sid}.mp4"
            if r.get("status") != "success" or sid not in shots or not clip.exists():
                continue
            current = moving_shots.wan_inputs(sb, shots[sid])
            if not current or utils.inputs_hash(current) != utils.inputs_hash(r.get("inputs", {})):
                summary["wan_stale"].append(sid)
                continue
            dst = moving_shots.wan_path(sid)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(clip, dst)
            utils.write_meta(dst, current, model_used=r.get("model"), imported_from="kaggle",
                             gpu=r.get("gpu"), gpu_seconds=r.get("latency_s"), seed_sent=r.get("seed"))
            summary["wan_imported"].append(sid)

    for runs_file in src.rglob("music_runs.jsonl"):
        lines = _read_jsonl(runs_file)
        summary["log_lines"] += _append_runs(lines)
        for r in lines:
            if r.get("status") != "success":
                continue
            audio = runs_file.parent / Path(r.get("output_file", "")).name
            if not audio.exists():
                continue
            dst = music.CAND_DIR / f"seed_{r['seed']}.wav"
            dst.parent.mkdir(parents=True, exist_ok=True)
            media.to_wav(audio, dst, sample_rate=48000, channels=2)
            utils.write_meta(dst, r.get("inputs", {}), model_used=r.get("model"), imported_from="kaggle",
                             gpu=r.get("gpu"), gpu_seconds=r.get("latency_s"))
            summary["music_imported"].append(dst.stem)
    if not any(src.rglob("wan_runs.jsonl")) and not any(src.rglob("music_runs.jsonl")):
        raise KaggleImportError(f"No wan_runs.jsonl or music_runs.jsonl inside {given}: is this the Kaggle output?")
    return summary


def import_music_file(sb: dict, src: Path, *, seed: int, seconds: float, where: str) -> Path:
    """Fallback when the notebook fails: import a score you generated by hand (ACE-Step Gradio UI,
    acemusic.ai) with the storyboard's caption/BPM, and log it with the generation time you measured."""
    job = music.music_job(sb, utils.film_runtime(sb))
    inputs = music.candidate_inputs(job, seed)
    dst = music.CAND_DIR / f"seed_{seed}.wav"
    dst.parent.mkdir(parents=True, exist_ok=True)
    media.to_wav(src, dst, sample_rate=48000, channels=2)
    utils.write_meta(dst, inputs, model_used=sb["music"]["model"], imported_from=where, manual=True)
    utils.log_run(stage="music", provider=where, model=sb["music"]["model"], shot_id=dst.stem, seed=seed,
                  parameters={k: inputs[k] for k in ("caption", "bpm", "keyscale", "duration")},
                  latency_s=seconds, cost_usd=0.0, cost_basis=f"{where} (free)", output_path=dst,
                  extra={"manual": True, "latency_source": "measured by hand"})
    return dst


def import_wan_clip(sb: dict, src: Path, *, shot_id: str, seconds: float, estimated: bool, where: str) -> Path:
    """Fallback when a Kaggle session ended before wan_runs.jsonl was downloaded: import a clip that was made
    from the CURRENT keyframe and Wan settings (the manifest inputs), with an honest log line."""
    shots = {s["id"]: s for s in sb["shots"]}
    if shot_id not in shots:
        raise SystemExit(f"unknown shot id {shot_id}")
    inputs = moving_shots.wan_inputs(sb, shots[shot_id])
    if inputs is None:
        raise SystemExit(f"{shot_id}: no keyframe")
    expected = inputs["num_frames"] / utils.FPS
    dur = media.duration(src)
    if abs(dur - expected) > 0.5:
        raise SystemExit(f"{src.name} is {dur:.2f}s, a Wan clip with {inputs['num_frames']} frames is {expected:.2f}s")
    w, h = media.video_size(src)
    dst = moving_shots.wan_path(shot_id)
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    source = ("estimated, the Kaggle log was lost with the session" if estimated else "measured")
    utils.write_meta(dst, inputs, model_used=inputs["model"], imported_from=f"manual: {where}", manual=True,
                     seed_sent=inputs["seed"])
    utils.log_run(stage="moving_shots", provider="kaggle", model=inputs["model"], shot_id=shot_id,
                  parameters={k: inputs[k] for k in ("prompt", "max_area", "num_frames", "steps", "guidance")},
                  seed=inputs["seed"], latency_s=seconds, cost_usd=None,
                  cost_basis="Kaggle free GPU (list-price equivalent in COSTS.md)", output_path=dst,
                  extra={"manual": True, "gpu": where, "latency_source": source, "width": w, "height": h})
    return dst


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    p = argparse.ArgumentParser(prog="python -m pipeline.kaggle")
    sub = p.add_subparsers(dest="cmd", required=True)
    pk = sub.add_parser("pack")
    pk.add_argument("--all", action="store_true", help="pack every shot, not only stale/missing Wan clips")
    im = sub.add_parser("import")
    im.add_argument("path", type=Path)
    mf = sub.add_parser("import-music-file", help="import a score generated by hand in the ACE-Step UI")
    mf.add_argument("file", type=Path)
    mf.add_argument("--seed", type=int, required=True)
    mf.add_argument("--seconds", type=float, required=True, help="generation time you measured")
    mf.add_argument("--where", default="ACE-Step Gradio UI")
    wc = sub.add_parser("import-wan-clip", help="import a Wan clip whose Kaggle log was lost")
    wc.add_argument("file", type=Path)
    wc.add_argument("--shot", required=True)
    wc.add_argument("--seconds", type=float, required=True, help="generation time per clip")
    wc.add_argument("--estimated", action="store_true", help="the time is an estimate, not a measurement")
    wc.add_argument("--where", default="Kaggle Tesla T4 x2")
    args = p.parse_args(argv)
    try:
        sb = utils.load_storyboard()
    except utils.StoryboardError as exc:
        log.error("%s", exc)
        return 2
    if args.cmd == "import-wan-clip":
        dst = import_wan_clip(sb, args.file, shot_id=args.shot, seconds=args.seconds, estimated=args.estimated,
                              where=args.where)
        print(f"Imported {utils.rel(dst)} for {args.shot}; it is used from the next assembly on.")
        return 0
    if args.cmd == "import-music-file":
        dst = import_music_file(sb, args.file, seed=args.seed, seconds=args.seconds, where=args.where)
        print(f"Imported {utils.rel(dst)}; set music.chosen to '{dst.stem}' to use it.")
        return 0
    if args.cmd == "pack":
        out, manifest = pack(sb, all_shots=args.all)
        mj = manifest["music_job"]
        print(f"Wrote {utils.rel(out)}: {len(manifest['wan_jobs'])} Wan job(s) "
              f"[{', '.join(j['shot_id'] for j in manifest['wan_jobs'])}], "
              f"music seeds needed: {mj['seeds'] if mj else 'none'}")
        print("Upload it to Kaggle as a Dataset, attach it to the notebooks in notebooks/, run, download the output.")
        return 0
    try:
        s = import_results(sb, args.path)
    except KaggleImportError as exc:
        print(exc, file=sys.stderr)
        return 2
    print(f"Imported Wan clips: {s['wan_imported'] or 'none'}; stale (skipped): {s['wan_stale'] or 'none'}; "
          f"music candidates: {s['music_imported'] or 'none'}; runs.jsonl lines added: {s['log_lines']}")
    if s["music_imported"]:
        print("Listen to outputs/music/candidates/*.wav, then set music.chosen and music.chosen_reason in storyboard.json.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
