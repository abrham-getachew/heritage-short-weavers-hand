"""Music stage: the film's score.

Primary:   ACE-Step 1.5 candidates generated on Kaggle (notebooks/ace_step_kaggle.ipynb), imported into
           outputs/music/candidates/<seed_N>.wav. You listen, then set storyboard.music.chosen and
           storyboard.music.chosen_reason ("why this one") - the choice is part of the contract.
Fallback:  a procedural placeholder (numpy, tizita-like pentatonic pad + plucks at the storyboard BPM),
           used for the radio cut and whenever no candidate is chosen. Clearly labelled as a placeholder.

Usage:  python -m pipeline.music            # ensure placeholder, list candidates and the current choice
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np

from pipeline import media, utils

log = logging.getLogger("pipeline.music")
STAGE = "music"
CAND_DIR = utils.MUSIC_DIR / "candidates"
PLACEHOLDER = utils.MUSIC_DIR / "placeholder.wav"
SR = 48000


def music_job(sb: dict, film_s: float) -> dict:
    """What the ACE-Step notebook must generate (also the cache inputs of each candidate, minus the seed)."""
    m = sb["music"]
    return {"model": m["model"], "caption": m["caption"], "lyrics": m.get("lyrics", "[Instrumental]"),
            "bpm": m["bpm"], "keyscale": m.get("keyscale", ""), "duration": round(film_s + 2.0),
            "seeds": m["seeds"][: m["candidates"]]}


def candidate_inputs(job: dict, seed: int) -> dict:
    return {k: v for k, v in job.items() if k != "seeds"} | {"seed": seed}


def placeholder_inputs(sb: dict, film_s: float) -> dict:
    return {"kind": "procedural-placeholder", "version": 1, "bpm": sb["music"]["bpm"],
            "duration": round(film_s + 2.0, 1), "seed": sb["music"]["seeds"][0]}


def _hz(midi: float) -> float:
    return 440.0 * 2 ** ((midi - 69) / 12)


def synth_placeholder(bpm: int, duration: float, seed: int, sr: int = SR) -> np.ndarray:
    """A calm, beat-aligned placeholder bed. Not a substitute for the real score."""
    rng = np.random.default_rng(seed)
    n = int(duration * sr)
    out = np.zeros((n, 2), dtype=np.float64)
    beat, bar = 60.0 / bpm, 240.0 / bpm
    scale = [60, 62, 64, 67, 69]                                   # C D E G A (tizita-like major pentatonic)
    chords = [[48, 55, 64], [45, 52, 60], [43, 50, 59], [48, 55, 62]]
    chord_len, xf = 2 * bar, 1.5

    for i, start in enumerate(np.arange(0.0, duration, chord_len)):   # pad
        s0, s1 = int(start * sr), min(n, int((start + chord_len + xf) * sr))
        tt = np.arange(s1 - s0) / sr
        env = np.minimum(1, tt / xf) * np.clip((chord_len + xf - tt) / xf, 0, 1)
        sig = sum(np.sin(2 * np.pi * _hz(m) * tt) + 0.5 * np.sin(2 * np.pi * _hz(m) * 1.004 * tt)
                  + 0.2 * np.sin(2 * np.pi * _hz(m + 12) * tt) for m in chords[i % len(chords)])
        out[s0:s1, 0] += sig * env * 0.045
        out[s0:s1, 1] += sig * env * 0.045

    idx = 4
    for start in np.arange(2 * bar, duration - 2.0, beat):        # krar-like plucks on the beat grid
        if rng.random() < 0.35:
            continue
        idx = int(np.clip(idx + rng.choice([-2, -1, 1, 2]), 0, 9))
        f = _hz(scale[idx % 5] + 12 * (idx // 5) - 12)
        s0 = int(start * sr)
        s1 = min(n, s0 + int(1.8 * sr))
        tt = np.arange(s1 - s0) / sr
        sig = (np.sin(2 * np.pi * f * tt) * np.exp(-3 * tt) + 0.5 * np.sin(4 * np.pi * f * tt) * np.exp(-5 * tt)
               + 0.25 * np.sin(6 * np.pi * f * tt) * np.exp(-8 * tt)) * np.minimum(1, tt / 0.005) * 0.11
        pan = rng.uniform(0.3, 0.7)
        out[s0:s1, 0] += sig * (1 - pan)
        out[s0:s1, 1] += sig * pan

    for start in np.arange(0.0, duration - 3.0, 2 * beat):         # breathy flute-like long notes
        if 0.35 * duration < start < 0.6 * duration or rng.random() < 0.3:
            continue
        f = _hz(scale[int(rng.integers(0, 5))] + 12)
        length = 2 * beat * 1.05
        s0 = int(start * sr)
        s1 = min(n, s0 + int(length * sr))
        tt = np.arange(s1 - s0) / sr
        phase = 2 * np.pi * f * np.cumsum(1 + 0.004 * np.sin(2 * np.pi * 5 * tt)) / sr
        env = np.minimum(1, tt / 0.2) * np.clip((length - tt) / 0.35, 0, 1)
        sig = (np.sin(phase) + 0.15 * np.sin(2 * phase)) * env * 0.05
        out[s0:s1, 0] += sig
        out[s0:s1, 1] += sig

    fade = np.minimum(1, np.arange(n) / (2.0 * sr)) * np.clip((n - np.arange(n)) / (3.0 * sr), 0, 1)
    out *= fade[:, None]
    return (out / (np.max(np.abs(out)) + 1e-9) * 0.5).astype(np.float32)


def ensure_placeholder(sb: dict, film_s: float, force: bool = False) -> tuple[Path, bool]:
    inputs = placeholder_inputs(sb, film_s)
    if not force and utils.is_fresh(PLACEHOLDER, inputs):
        return PLACEHOLDER, False
    with utils.Stopwatch() as sw:
        media.write_wav(PLACEHOLDER, synth_placeholder(inputs["bpm"], inputs["duration"], inputs["seed"]), SR)
    utils.write_meta(PLACEHOLDER, inputs, model_used="procedural-placeholder")
    utils.log_run(stage=STAGE, provider="local-numpy", model="procedural-placeholder", shot_id="placeholder",
                  parameters=inputs, seed=inputs["seed"], latency_s=sw.elapsed, cost_usd=0.0,
                  cost_basis="local CPU", output_path=PLACEHOLDER)
    return PLACEHOLDER, True


def candidates() -> list[str]:
    return sorted(p.stem for p in CAND_DIR.glob("*.wav")) if CAND_DIR.exists() else []


def resolve_score(sb: dict, film_s: float) -> tuple[Path, str, list[str]]:
    """Return (score path, label for credits, warnings)."""
    warnings: list[str] = []
    chosen = sb["music"].get("chosen")
    if chosen:
        path = CAND_DIR / f"{chosen}.wav"
        if path.exists():
            meta = utils.read_meta(path) or {}
            job = music_job(sb, film_s)
            current = candidate_inputs(job, meta.get("inputs", {}).get("seed", -1))
            if meta.get("inputs_hash") != utils.inputs_hash(current):
                warnings.append(f"chosen score '{chosen}' was generated from different music settings or a "
                                f"different film length; re-run the ACE-Step notebook if it no longer fits")
            return path, "ACE-Step 1.5", warnings
        warnings.append(f"music.chosen is '{chosen}' but {path.name} is not in outputs/music/candidates/")
    path, _ = ensure_placeholder(sb, film_s)
    warnings.append("using the PLACEHOLDER score; import ACE-Step candidates and set music.chosen")
    return path, "placeholder score (procedural)", warnings


def run(sb: dict, *, force: bool = False, **_: object) -> utils.StageReport:
    report = utils.StageReport(STAGE)
    film_s = utils.film_runtime(sb)
    _, generated = ensure_placeholder(sb, film_s, force=force)
    (report.generated if generated else report.cached).append("placeholder")
    cands, chosen = candidates(), sb["music"].get("chosen")
    report.notes.append(f"ACE-Step candidates: {', '.join(cands) if cands else 'none imported yet'}; "
                        f"chosen: {chosen or 'none'}")
    if not (chosen and chosen in cands):
        report.fallback.append("score")
    return report


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    p = argparse.ArgumentParser(prog="python -m pipeline.music")
    p.add_argument("--force", action="store_true")
    args = p.parse_args(argv)
    try:
        sb = utils.load_storyboard()
    except utils.StoryboardError as exc:
        log.error("%s", exc)
        return 2
    report = run(sb, force=args.force)
    print(report.summary())
    for note in report.notes:
        print("  note:", note)
    return 0


if __name__ == "__main__":
    sys.exit(main())
