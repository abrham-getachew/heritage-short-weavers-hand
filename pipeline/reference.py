"""Reference stage: one portrait + one reference sheet per character, generated BEFORE any keyframe.

outputs/reference/<char>_portrait.jpg  front-facing portrait, used to condition every keyframe the
                                        character appears in (FLUX.2 klein input_image_N)
outputs/reference/<char>_sheet.jpg     three-view character sheet, conditioned on the portrait,
                                        kept for design review and DESIGN.md

Usage:  python -m pipeline.reference [--force] [--offline]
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

from pipeline import providers, utils

log = logging.getLogger("pipeline.reference")
STAGE = "reference"
PORTRAIT_SIZE = (768, 1024)
SHEET_SIZE = (1536, 768)


def portrait_path(char_id: str) -> Path:
    return utils.REFERENCE_DIR / f"{char_id}_portrait.jpg"


def sheet_path(char_id: str) -> Path:
    return utils.REFERENCE_DIR / f"{char_id}_sheet.jpg"


def char_seed(sb: dict, char: dict) -> int:
    return int(char["seed"]) if "seed" in char else utils.derive_seed(sb["keyframes"]["base_seed"], f"ref:{char['id']}")


def portrait_inputs(sb: dict, char: dict) -> dict:
    kf = sb["keyframes"]
    prompt = ("Head-and-shoulders portrait photograph, front view, looking at the camera, plain warm-grey "
              f"background, soft even light. {char['description']}. {sb['style']['block']}.")
    return {"model": kf["model"], "prompt": prompt, "width": PORTRAIT_SIZE[0], "height": PORTRAIT_SIZE[1],
            "seed": char_seed(sb, char), "guidance": kf.get("guidance")}


def sheet_inputs(sb: dict, char: dict) -> dict:
    kf = sb["keyframes"]
    portrait = portrait_path(char["id"])
    prompt = (f"{char['reference_prompt']} It is the same person as in reference image 0, identical face. "
              f"{sb['style']['block']}.")
    return {"model": kf["model"], "prompt": prompt, "width": SHEET_SIZE[0], "height": SHEET_SIZE[1],
            "seed": char_seed(sb, char) + 1, "guidance": kf.get("guidance"),
            "references": [utils.file_sha256(portrait)] if portrait.exists() else []}


def generate_with_fallback(session: requests.Session, sb: dict, *, inputs: dict, references: list[bytes],
                           stage: str, shot_id: str, out_path: Path, text_only_prompt: str,
                           sleep: Callable[[float], None] = time.sleep) -> bool:
    """Generate one image with the storyboard's model, falling back to FLUX.1 schnell if it fails.
    Writes the JPEG + meta, logs the success line. Returns True if the fallback model was used."""
    kf = sb["keyframes"]
    attempts = [(inputs["model"], inputs["prompt"], references, inputs["seed"])]
    if kf.get("fallback_model", "flux-1-schnell") not in ("none", inputs["model"]):
        attempts.append((kf["fallback_model"], text_only_prompt, [], None))
    last_error: Exception | None = None
    for i, (model_key, prompt, refs, seed) in enumerate(attempts):
        try:
            res = providers.generate_image(session, model_key=model_key, prompt=prompt, width=inputs["width"],
                                           height=inputs["height"], seed=seed, references=refs, stage=stage,
                                           shot_id=shot_id, guidance=inputs.get("guidance"), sleep=sleep)
        except providers.ApiError as exc:
            last_error = exc
            if i + 1 < len(attempts):
                log.warning("%s: %s failed (%s); falling back to %s", shot_id, model_key, exc, attempts[i + 1][0])
            continue
        utils.atomic_write_bytes(out_path, res.data)
        utils.write_meta(out_path, inputs, model_used=res.model, fallback=i > 0, width=res.width,
                         height=res.height, seed_sent=res.seed_sent)
        utils.log_run(stage=stage, provider="cloudflare-workers-ai", model=res.model, shot_id=shot_id,
                      parameters=res.parameters, seed=res.seed_sent, latency_s=res.latency_s,
                      cost_usd=res.cost_usd, cost_basis=res.cost_basis, output_path=out_path,
                      extra={"attempt": res.attempt, "width": res.width, "height": res.height,
                             "fallback": i > 0, "inputs_hash": utils.inputs_hash(inputs)})
        logging.getLogger(f"pipeline.{stage}").info("%s: %s %dx%d in %.1fs%s", shot_id, res.model.split("/")[-1], res.width, res.height,
                 res.latency_s, " (FALLBACK)" if i else "")
        return i > 0
    raise last_error or RuntimeError("no image model configured")


def run(sb: dict, *, force: bool = False, offline: bool = False, retry_fallbacks: bool = False,
        session: requests.Session | None = None, sleep: Callable[[float], None] = time.sleep) -> utils.StageReport:
    report = utils.StageReport(STAGE)
    session = session or requests.Session()
    for char in sb["characters"]:
        cid = char["id"]
        # Portrait first: the sheet is conditioned on it, and keyframes are conditioned on the portrait.
        for kind, path, inputs_fn in (("portrait", portrait_path(cid), portrait_inputs),
                                      ("sheet", sheet_path(cid), sheet_inputs)):
            key = f"{cid}_{kind}"
            inputs = inputs_fn(sb, char)
            meta = utils.read_meta(path)
            if not force and utils.is_fresh(path, inputs) and not (retry_fallbacks and meta and meta.get("fallback")):
                report.cached.append(key)
                continue
            if offline:
                report.failed[key] = "missing or stale, and --offline"
                continue
            refs = [providers.reference_bytes(portrait_path(cid))] if kind == "sheet" and portrait_path(cid).exists() else []
            text_only = f"{char['reference_prompt']} {sb['style']['block']}." if kind == "sheet" else inputs["prompt"]
            try:
                used_fallback = generate_with_fallback(session, sb, inputs=inputs, references=refs, stage=STAGE,
                                                       shot_id=key, out_path=path, text_only_prompt=text_only,
                                                       sleep=sleep)
            except (providers.ApiError, utils.MissingCredentials) as exc:
                report.failed[key] = str(exc)
                log.error("%s: FAILED: %s", key, exc)
                continue
            report.generated.append(key)
            if used_fallback:
                report.fallback.append(key)
    return report


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    p = argparse.ArgumentParser(prog="python -m pipeline.reference")
    p.add_argument("--force", action="store_true")
    p.add_argument("--offline", action="store_true")
    p.add_argument("--retry-fallbacks", action="store_true")
    args = p.parse_args(argv)
    utils.load_env()
    try:
        sb = utils.load_storyboard()
    except utils.StoryboardError as exc:
        log.error("%s", exc)
        return 2
    report = run(sb, force=args.force, offline=args.offline, retry_fallbacks=args.retry_fallbacks)
    print(report.summary())
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
