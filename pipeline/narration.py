"""Narration stage: one WAV per narrated shot -> outputs/narration/<id>.wav

Primary:  Gemini 3.8 Flash TTS (Interactions API), voice + style from storyboard.narration.
Fallback: gTTS (Google Translate voice) when Gemini fails after retries (quota, 403/503, no key).
Cache:    regenerated only when the text, voice, style, model or language changes.

Usage:  python -m pipeline.narration [--shots s03] [--force] [--offline] [--retry-fallbacks]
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

from pipeline import media, providers, utils

log = logging.getLogger("pipeline.narration")
STAGE = "narration"


def narration_path(shot_id: str) -> Path:
    return utils.NARRATION_DIR / f"{shot_id}.wav"


def shot_inputs(sb: dict, shot: dict) -> dict:
    n = sb["narration"]
    return {"text": shot["narration"].strip(), "provider": n["provider"], "model": n["model"],
            "voice": n["voice"], "style": n.get("style"), "fallback": n["fallback"],
            "language_code": sb["story"]["language_code"]}


def gtts_to_wav(text: str, lang: str, out_wav: Path, shot_id: str) -> float:
    """Synthesize with gTTS, convert to 24 kHz mono WAV, log the call. Returns latency."""
    from gtts import gTTS  # imported lazily: only needed as a fallback

    tmp = utils.WORK_DIR / f"{shot_id}.gtts.mp3"
    tmp.parent.mkdir(parents=True, exist_ok=True)
    params = {"lang": lang, "slow": False, "text": text, "text_chars": len(text)}
    with utils.Stopwatch() as sw:
        try:
            gTTS(text=text, lang=lang, slow=False).save(str(tmp))
            error = None
        except Exception as exc:  # noqa: BLE001 - gTTSError, network errors
            error = exc
    if error:
        utils.log_run(stage=STAGE, provider="google-translate", model="gtts", shot_id=shot_id, parameters=params,
                      latency_s=sw.elapsed, status="error", cost_usd=None, cost_basis="failed request",
                      error=str(error))
        raise providers.ApiError(f"gTTS failed: {error}")
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    media.to_wav(tmp, out_wav, sample_rate=24000, channels=1)
    tmp.unlink(missing_ok=True)
    utils.log_run(stage=STAGE, provider="google-translate", model="gtts", shot_id=shot_id, parameters=params,
                  latency_s=sw.elapsed, cost_usd=0.0, cost_basis=utils.PRICES["gtts"]["basis"],
                  output_path=out_wav, extra={"audio_s": round(media.duration(out_wav), 3)})
    return sw.elapsed


def synthesize(session: requests.Session, sb: dict, shot: dict, inputs: dict, out: Path,
               sleep: Callable[[float], None]) -> bool:
    """Write the narration WAV + meta. Returns True if the fallback voice was used."""
    sid = shot["id"]
    if inputs["provider"] == "gemini":
        try:
            wav, latency, attempt, params = providers.gemini_tts(
                session, text=inputs["text"], model=inputs["model"], voice=inputs["voice"],
                style=inputs["style"], shot_id=sid, sleep=sleep)
            raw = utils.WORK_DIR / f"{sid}.gemini.wav"
            utils.atomic_write_bytes(raw, wav)
            out.parent.mkdir(parents=True, exist_ok=True)
            media.to_wav(raw, out, sample_rate=24000, channels=1)  # rewrite header (streamed WAVs can have none)
            raw.unlink(missing_ok=True)
            utils.log_run(stage=STAGE, provider="google-gemini-api", model=inputs["model"], shot_id=sid,
                          parameters=params, latency_s=latency, cost_usd=None,
                          cost_basis=utils.PRICES["gemini-tts"]["basis"], output_path=out,
                          extra={"attempt": attempt, "audio_s": round(media.duration(out), 3)})
            utils.write_meta(out, inputs, model_used=inputs["model"], fallback=False)
            log.info("%s: Gemini TTS %.1fs audio in %.1fs", sid, media.duration(out), latency)
            return False
        except (providers.ApiError, utils.MissingCredentials) as exc:
            if inputs["fallback"] != "gtts":
                raise
            log.warning("%s: Gemini TTS failed (%s); falling back to gTTS", sid, exc)
    gtts_to_wav(inputs["text"], inputs["language_code"], out, sid)
    utils.write_meta(out, inputs, model_used="gtts", fallback=inputs["provider"] != "gtts")
    log.info("%s: gTTS %.1fs audio", sid, media.duration(out))
    return inputs["provider"] != "gtts"


def run(sb: dict, *, shots: list[str] | None = None, force: bool = False, offline: bool = False,
        retry_fallbacks: bool = False, session: requests.Session | None = None,
        sleep: Callable[[float], None] = time.sleep) -> utils.StageReport:
    report = utils.StageReport(STAGE)
    session = session or requests.Session()
    for shot in utils.select_shots(sb, shots):
        sid = shot["id"]
        if not shot["narration"].strip():
            continue  # silent shot
        out, inputs = narration_path(sid), shot_inputs(sb, shot)
        meta = utils.read_meta(out)
        if not force and utils.is_fresh(out, inputs) and not (retry_fallbacks and meta and meta.get("fallback")):
            report.cached.append(sid)
            continue
        if offline:
            report.failed[sid] = "missing or stale, and --offline"
            continue
        try:
            if synthesize(session, sb, shot, inputs, out, sleep):
                report.fallback.append(sid)
            report.generated.append(sid)
        except (providers.ApiError, utils.MissingCredentials, media.MediaError) as exc:
            report.failed[sid] = str(exc)
            log.error("%s: FAILED: %s", sid, exc)
    return report


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    p = argparse.ArgumentParser(prog="python -m pipeline.narration")
    p.add_argument("--shots", nargs="+", metavar="ID")
    p.add_argument("--force", action="store_true")
    p.add_argument("--offline", action="store_true")
    p.add_argument("--retry-fallbacks", action="store_true", help="retry Gemini for lines made by gTTS")
    args = p.parse_args(argv)
    utils.load_env()
    try:
        sb = utils.load_storyboard()
    except utils.StoryboardError as exc:
        log.error("%s", exc)
        return 2
    report = run(sb, shots=args.shots, force=args.force, offline=args.offline, retry_fallbacks=args.retry_fallbacks)
    print(report.summary())
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
