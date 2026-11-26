"""Phase 1 smoke test: call each remote provider once and log its latency to runs.jsonl.

    python -m pipeline.smoke_test

Tells you in under a minute whether Gemini TTS and Cloudflare Workers AI work from this machine
(keys, quota, corporate proxy) before you spend time on the real run.
"""

from __future__ import annotations

import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import requests

from pipeline import providers, utils

STAGE = "smoke_test"


def main() -> int:
    utils.load_env()
    out_dir = utils.WORK_DIR / "smoke"
    out_dir.mkdir(parents=True, exist_ok=True)
    session = requests.Session()
    results = []

    def attempt(name: str, fn) -> None:
        try:
            detail = fn()
            results.append((name, "OK", detail))
        except (providers.ApiError, utils.MissingCredentials) as exc:
            results.append((name, "FAIL", str(exc)[:160]))

    def tts() -> str:
        wav, latency, _, params = providers.gemini_tts(session, text="ሰላም።", model="gemini-3.8-flash-tts",
                                                        voice="Sulafat", style="warm", shot_id="smoke", stage=STAGE)
        path = out_dir / "tts.wav"
        path.write_bytes(wav)
        utils.log_run(stage=STAGE, provider="google-gemini-api", model="gemini-3.8-flash-tts", shot_id="smoke",
                      parameters=params, latency_s=latency, cost_usd=None, cost_basis="free tier", output_path=path)
        return f"{latency:.2f}s"

    def image(model_key: str):
        def go() -> str:
            res = providers.generate_image(session, model_key=model_key, prompt="a woven red and gold tibeb border",
                                           width=256, height=256, seed=1 if model_key != "flux-1-schnell" else None,
                                           references=[], stage=STAGE, shot_id="smoke")
            path = out_dir / f"{model_key}.jpg"
            path.write_bytes(res.data)
            utils.log_run(stage=STAGE, provider="cloudflare-workers-ai", model=res.model, shot_id="smoke",
                          parameters=res.parameters, seed=res.seed_sent, latency_s=res.latency_s,
                          cost_usd=res.cost_usd, cost_basis=res.cost_basis, output_path=path,
                          extra={"width": res.width, "height": res.height})
            return f"{res.latency_s:.2f}s, {res.width}x{res.height}"
        return go

    attempt("Gemini 3.8 Flash TTS", tts)
    attempt("FLUX.2 klein 4B", image("flux-2-klein-4b"))
    attempt("FLUX.1 schnell", image("flux-1-schnell"))
    for name, status, detail in results:
        print(f"{status:<5} {name:<22} {detail}")
    return 0 if all(s == "OK" for _, s, _ in results) else 1


if __name__ == "__main__":
    sys.exit(main())
