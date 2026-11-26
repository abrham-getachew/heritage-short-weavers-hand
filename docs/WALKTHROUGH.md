# Walkthrough video plan (at most 5 minutes)

The brief asks for: the architecture, one hard decision, and one shot regenerated live. Pausing the recording
while a job runs is allowed, and the log showing a single new model call counts as evidence.

| Time | Show | Say (in your own words) |
|---|---|---|
| 0:00–0:30 | The 9:16 film, first 20 s | Who it is for and what they should feel (DESIGN.md §1). |
| 0:30–1:45 | `ARCHITECTURE.md` diagram, then `storyboard.json` | One contract and six stages. Each output has a `.meta.json` with the hash of its inputs, which is why only changed shots regenerate. Fallbacks keep the film moving (Ken Burns, placeholder, gTTS). |
| 1:45–2:45 | `FAILURES.md` F3 + `EXPERIMENTS.md` E1 | **Hard decision:** FLUX.1 schnell rejected seeds (HTTP 400 in the log), so keyframes were not reproducible and characters drifted. Switched to FLUX.2 klein with a seed and reference portraits; schnell stays as a fallback. Alternative: ducking depth (E2), with the measured table. |
| 2:45–4:30 | **Live:** edit one narration line (or one `image_prompt`) in `storyboard.json`; run `python run.py` | Point at the stage report: `narration 1 generated, 5 cached`, and the final list *This run made 1 model call(s)*. Open `runs.jsonl`, last lines: model, seed, latency. Play the changed shot. |
| 4:30–5:00 | `COSTS.md` table | What it cost (list price vs $0 billed), GPU minutes, and what you would build next. |

Before recording: run `python run.py` once so everything is cached. Then the live re-run shows exactly one call.
