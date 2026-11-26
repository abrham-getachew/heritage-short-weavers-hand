"""One command to make the film from storyboard.json:

    python run.py                       # every stage; only what changed is regenerated
    python run.py --offline             # never call an API (clean clone with committed outputs)
    python run.py --shots s03           # limit per-shot stages to s03 (assembly still renders the film)
    python run.py --radio-cut           # narration + score over black, for the first audience test
    python run.py --pack                # also write outputs/kaggle_bundle.zip for the Wan/ACE-Step notebooks
    python run.py --import-kaggle X.zip # import Kaggle results, then assemble
    python run.py --preview             # half-resolution films for quick review

Stages: reference -> keyframes -> narration -> moving_shots -> music -> assemble
At the end it prints every model call this run made, so "only the changed shot regenerated" is visible.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from pipeline import assemble, kaggle, keyframes, moving_shots, music, narration, reference, utils  # noqa: E402

STAGES = {"reference": reference, "keyframes": keyframes, "narration": narration,
          "moving_shots": moving_shots, "music": music, "assemble": assemble}
ORDER = list(STAGES)
MODEL_STAGES = {"reference", "keyframes", "narration", "smoke_test"}


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    p = argparse.ArgumentParser(prog="python run.py", description=__doc__.split("\n")[0])
    p.add_argument("--only", nargs="+", choices=ORDER, help="run only these stages")
    p.add_argument("--from", dest="from_stage", choices=ORDER, help="start at this stage")
    p.add_argument("--shots", nargs="+", metavar="ID", help="limit per-shot stages to these shots")
    p.add_argument("--force", action="store_true", help="regenerate even if inputs are unchanged")
    p.add_argument("--offline", action="store_true", help="never call a remote API")
    p.add_argument("--retry-fallbacks", action="store_true", help="retry main models for outputs made by a fallback")
    p.add_argument("--preview", action="store_true", help="half-resolution films")
    p.add_argument("--aspect", choices=list(assemble.ASPECTS), action="append")
    p.add_argument("--radio-cut", action="store_true", help="narration + score over black (Phase 1 test)")
    p.add_argument("--pack", action="store_true", help="write outputs/kaggle_bundle.zip after keyframes")
    p.add_argument("--import-kaggle", type=Path, metavar="ZIP_OR_DIR", help="import Kaggle notebook output first")
    args = p.parse_args(argv)

    utils.load_env()
    try:
        sb = utils.load_storyboard()
    except utils.StoryboardError as exc:
        print(f"Storyboard invalid, nothing was run.\n{exc}", file=sys.stderr)
        return 2
    print(f"run {utils.RUN_ID}: '{sb['story']['title']}', {len(sb['shots'])} shots, "
          f"{utils.film_runtime(sb):g}s planned")

    if args.import_kaggle:
        try:
            s = kaggle.import_results(sb, args.import_kaggle)
        except kaggle.KaggleImportError as exc:
            print(f"Kaggle import failed, nothing was run.\n{exc}", file=sys.stderr)
            return 2
        print(f"kaggle import: wan {s['wan_imported']}, stale {s['wan_stale']}, music {s['music_imported']}")

    if args.only:
        stages = [s for s in ORDER if s in args.only]
    elif args.from_stage:
        stages = ORDER[ORDER.index(args.from_stage):]
    else:
        stages = list(ORDER)
    if args.radio_cut:
        stages = [s for s in stages if s in ("narration", "music", "assemble")]
    common = {"shots": args.shots, "force": args.force, "offline": args.offline,
              "retry_fallbacks": args.retry_fallbacks}
    reports: list[utils.StageReport] = []
    for name in stages:
        mod = STAGES[name]
        if name == "assemble":
            blocking = {k: v for r in reports for k, v in r.failed.items()}
            if blocking:
                print(f"\nNot assembling: {len(blocking)} upstream failure(s): {', '.join(blocking)}")
                break
            report = mod.run(sb, aspects=args.aspect, preview=args.preview, radio_cut=args.radio_cut)
        elif name in ("reference", "music"):
            report = mod.run(sb, **{k: v for k, v in common.items() if k != "shots"})
        else:
            report = mod.run(sb, **common)
        reports.append(report)
        print(report.summary())
        for n in report.notes:
            print("   note:", n)
        for k, v in report.failed.items():
            print(f"   FAILED {k}: {v}")
        if name == "keyframes" and args.pack:
            out, manifest = kaggle.pack(sb)
            print(f"   packed {utils.rel(out)}: {len(manifest['wan_jobs'])} Wan job(s), "
                  f"music: {manifest['music_job']['seeds'] if manifest['music_job'] else 'up to date'}")

    calls = [r for r in utils.read_runs() if r.get("run_id") == utils.RUN_ID and r.get("stage") in MODEL_STAGES]
    print(f"\nThis run made {len(calls)} model call(s):")
    for r in calls:
        print(f"   {r['stage']:<10} {r.get('shot_id') or '':<12} {r['model']:<42} {r['status']:<8} {r['latency_s']:>7.2f}s")
    return 0 if all(r.ok for r in reports) else 1


if __name__ == "__main__":
    sys.exit(main())
