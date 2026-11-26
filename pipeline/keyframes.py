"""Keyframes stage: one still per shot, conditioned on the character reference portraits.

Model:  FLUX.2 [klein] 4B on Cloudflare Workers AI (seeded, sized, up to 4 reference images),
        falling back to FLUX.1 [schnell] (text only, no seed) if klein fails.
Cache:  outputs/keyframes/<id>.jpg is regenerated only when its inputs change: the composed
        prompt, size, seed, model, or the hash of a reference portrait it uses.

Usage:  python -m pipeline.keyframes [--shots s03 s07] [--force] [--offline] [--retry-fallbacks]
"""

from __future__ import annotations

import argparse
import logging
import sys
import time
from pathlib import Path
from typing import Callable

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import requests

from pipeline import providers, reference, utils

log = logging.getLogger("pipeline.keyframes")
STAGE = "keyframes"


def keyframe_path(shot_id: str) -> Path:
    return utils.KEYFRAMES_DIR / f"{shot_id}.jpg"


def shot_seed(sb: dict, shot: dict) -> int:
    return int(shot["seed"]) if "seed" in shot else utils.derive_seed(sb["keyframes"]["base_seed"], shot["id"])


def compose_prompt(sb: dict, shot: dict, with_references: bool) -> str:
    chars = utils.characters_by_id(sb)
    parts = [shot["image_prompt"].rstrip(". ") + "."]
    cast = [chars[c] for c in shot.get("characters", [])]
    if cast and with_references:
        for i, c in enumerate(cast):
            parts.append(f"{c['name']} is the person in reference image {i}: {c['description']}.")
        parts.append("Keep each person's face, age, skin tone, hair and clothing exactly as in their reference image.")
    else:
        parts += [f"{c['description']}." for c in cast]
    parts.append(sb["style"]["block"].rstrip(". ") + ".")
    return " ".join(parts)


def shot_inputs(sb: dict, shot: dict) -> dict:
    kf = sb["keyframes"]
    refs = []
    for cid in shot.get("characters", []):
        p = reference.portrait_path(cid)
        refs.append({"character": cid, "sha256": utils.file_sha256(p) if p.exists() else None})
    return {"model": kf["model"], "prompt": compose_prompt(sb, shot, with_references=True),
            "width": kf["width"], "height": kf["height"], "seed": shot_seed(sb, shot),
            "guidance": kf.get("guidance"), "references": refs}


def run(sb: dict, *, shots: list[str] | None = None, force: bool = False, offline: bool = False,
        retry_fallbacks: bool = False, session: requests.Session | None = None,
        sleep: Callable[[float], None] = time.sleep) -> utils.StageReport:
    report = utils.StageReport(STAGE)
    session = session or requests.Session()
    for shot in utils.select_shots(sb, shots):
        sid, out = shot["id"], keyframe_path(shot["id"])
        inputs = shot_inputs(sb, shot)
        missing_refs = [r["character"] for r in inputs["references"] if r["sha256"] is None]
        meta = utils.read_meta(out)
        if not force and utils.is_fresh(out, inputs) and not (retry_fallbacks and meta and meta.get("fallback")):
            report.cached.append(sid)
            continue
        if missing_refs:
            report.failed[sid] = f"reference portrait missing for {missing_refs}; run the reference stage first"
            continue
        if offline:
            report.failed[sid] = "missing or stale, and --offline"
            continue
        refs = [providers.reference_bytes(reference.portrait_path(c)) for c in shot.get("characters", [])]
        try:
            used_fallback = reference.generate_with_fallback(
                session, sb, inputs=inputs, references=refs, stage=STAGE, shot_id=sid, out_path=out,
                text_only_prompt=compose_prompt(sb, shot, with_references=False), sleep=sleep)
        except (providers.ApiError, utils.MissingCredentials) as exc:
            report.failed[sid] = str(exc)
            log.error("%s: FAILED: %s", sid, exc)
            continue
        report.generated.append(sid)
        if used_fallback:
            report.fallback.append(sid)
    return report


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    p = argparse.ArgumentParser(prog="python -m pipeline.keyframes")
    p.add_argument("--shots", nargs="+", metavar="ID")
    p.add_argument("--force", action="store_true", help="regenerate even if inputs are unchanged")
    p.add_argument("--offline", action="store_true", help="never call the API; fail on missing/stale")
    p.add_argument("--retry-fallbacks", action="store_true", help="retry the main model for shots made by the fallback")
    p.add_argument("--dry-run", action="store_true", help="print composed prompts and seeds, no API calls")
    args = p.parse_args(argv)
    utils.load_env()
    try:
        sb = utils.load_storyboard()
        shots = utils.select_shots(sb, args.shots)
    except utils.StoryboardError as exc:
        log.error("%s", exc)
        return 2
    if args.dry_run:
        for shot in shots:
            inp = shot_inputs(sb, shot)
            state = "fresh" if utils.is_fresh(keyframe_path(shot["id"]), inp) else "WILL GENERATE"
            print(f"{shot['id']} [{state}] seed={inp['seed']} refs={[r['character'] for r in inp['references']]}\n"
                  f"   {inp['prompt']}\n")
        return 0
    report = run(sb, shots=args.shots, force=args.force, offline=args.offline, retry_fallbacks=args.retry_fallbacks)
    print(report.summary())
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
