"""Reproducible experiments whose results go into EXPERIMENTS.md.

    python -m pipeline.experiments duck-sweep      # ducking depth for several compressor settings
    python -m pipeline.experiments loudness        # measured loudness/true peak of the current films
    python -m pipeline.experiments snap-ab         # E11: 9:16 previews with cuts on the beat (A) and not (B)

duck-sweep reuses the loudness-matched voice and score from the last assembly
(outputs/_work/assemble/audio/), so run `python run.py` first.
"""

from __future__ import annotations

import argparse
import copy
import json
import shutil
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pipeline import assemble, media, utils

SWEEP = [(0.02, 6), (0.02, 3), (0.035, 4), (0.04, 4), (0.04, 5), (0.05, 4), (0.05, 3), (0.08, 4), (0.1, 3)]


def duck_sweep(sb: dict) -> list[dict]:
    audio = utils.WORK_DIR / "assemble" / "audio"
    music, voice = audio / "music.wav", audio / "voice.wav"
    if not (music.exists() and voice.exists()):
        raise SystemExit("run `python run.py` first: the sweep reuses the last assembly's voice and score")
    dk = sb["mix"]["duck"]
    rows = []
    for thr, ratio in SWEEP:
        out = audio / f"sweep_{thr}_{ratio}.wav"
        media.run_ffmpeg(["-i", music, "-i", voice, "-filter_complex",
                          f"[0:a][1:a]sidechaincompress=threshold={thr}:ratio={ratio}:attack={dk['attack_ms']}"
                          f":release={dk['release_ms']}:makeup=1:detection=rms[d]", "-map", "[d]",
                          "-c:a", "pcm_s16le", out], "duck sweep")
        rows.append({"threshold": thr, "ratio": ratio, "duck_depth_db": assemble.duck_depth(music, out, voice),
                     "current": thr == dk["threshold"] and ratio == dk["ratio"]})
        out.unlink()
    return rows


def snap_ab(sb: dict, out_dir: Path) -> list[dict]:
    """E11: the same 9:16 preview twice, cuts snapped to the beat (A) and at the planned times (B).
    storyboard.json is not edited, and the committed assembly report is restored afterwards."""
    report_path = utils.OUTPUTS_DIR / "assembly_report.json"
    saved = report_path.read_bytes() if report_path.exists() else None
    rows = []
    try:
        for label, snap in (("A", True), ("B", False)):
            variant = copy.deepcopy(sb)
            variant["output"]["snap_cuts_to_beat"] = snap
            rep = assemble.run(variant, aspects=["9x16"], preview=True)
            if not rep.ok:
                raise SystemExit(f"assembly failed: {rep.failed}")
            dst = out_dir / f"e11_{label}_9x16_preview.mp4"
            shutil.move(str(utils.OUTPUTS_DIR / "film_9x16_preview.mp4"), dst)
            timeline = json.loads(report_path.read_text(encoding="utf-8"))["timeline"]
            rows.append({"version": label, "snap_cuts_to_beat": snap, "file": utils.rel(dst),
                         "duration_s": round(media.duration(dst), 2),
                         "cuts_s": [round(t["end"], 2) for t in timeline]})
    finally:
        if saved is not None:
            report_path.write_bytes(saved)
        (utils.OUTPUTS_DIR / "end_card_9x16_preview.png").unlink(missing_ok=True)
    return rows


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m pipeline.experiments")
    p.add_argument("name", choices=["duck-sweep", "loudness", "snap-ab"])
    args = p.parse_args(argv)
    sb = utils.load_storyboard()
    out_dir = utils.OUTPUTS_DIR / "experiments"
    out_dir.mkdir(parents=True, exist_ok=True)
    if args.name == "duck-sweep":
        rows = duck_sweep(sb)
        print("| threshold | ratio | music change under voice (dB) |\n|---:|---:|---:|")
        for r in rows:
            print(f"| {r['threshold']} | {r['ratio']} | {r['duck_depth_db']}{'  (current)' if r['current'] else ''} |")
    elif args.name == "snap-ab":
        rows = snap_ab(sb, out_dir)
        for r in rows:
            print(f"{r['version']} (snap {r['snap_cuts_to_beat']}): {r['file']}, {r['duration_s']}s, "
                  f"cuts at {r['cuts_s']}")
    else:
        rows = []
        for f in sorted(utils.OUTPUTS_DIR.glob("film_*.mp4")):
            m = media.measure_loudness(f)
            rows.append({"file": f.name, **m, "duration_s": round(media.duration(f), 2)})
            print(f"{f.name}: {m['lufs']:.1f} LUFS, true peak {m['true_peak_db']:.1f} dBTP, "
                  f"LRA {m['lra']:.1f} LU, {rows[-1]['duration_s']}s")
    (out_dir / f"{args.name}.json").write_text(json.dumps(rows, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
