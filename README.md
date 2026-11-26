# The Weaver's Hand: a Heritage Short pipeline

A 73-second short film about a granddaughter, her grandmother and a weaving craft, narrated in Amharic with
English subtitles and an original score. It is made entirely in code from one file, `storyboard.json`.
This repository is the studio: one command turns the storyboard into a vertical (9:16) and a horizontal
(16:9) film, logging every model call it makes.

```
storyboard.json ──► reference ──► keyframes ──► moving shots ──► music ──► assemble ──► outputs/film_9x16.mp4
 (schema-checked)   portraits +    FLUX.2 klein   Wan 2.2 (Kaggle)   ACE-Step 1.5          outputs/film_16x9.mp4
                    char. sheets   + references   or Ken Burns       (Kaggle) or           outputs/subtitles_en.srt
                         narration: Gemini 3.8 Flash TTS (gTTS fallback) ──────┘ placeholder
```

## Run it

```bash
git clone <this repo> && cd <repo>
python -m venv .venv && .venv\Scripts\activate        # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
copy .env.example .env                                  # macOS/Linux: cp; then fill in your keys
python -m pipeline.smoke_test                           # one call per provider, latency logged
python run.py                                           # the whole film (or: make film)
```

`python run.py` validates the storyboard, then runs every stage. Each stage regenerates **only** outputs whose
inputs changed (prompt, voice line, seed, settings, or an upstream file), so a second run makes zero model
calls and just re-assembles. From a clean clone, the committed outputs and their `*.meta.json` cache records
mean `python run.py --offline` rebuilds both films without any API key.

| Command | What it does |
|---|---|
| `python run.py` | Full pipeline; prints every model call made by this run |
| `python run.py --offline` | Never calls an API; uses cached outputs |
| `python run.py --radio-cut` | Narration + score over black (`outputs/radio_cut.mp4`) for the first audience test |
| `python run.py --preview` | Half-resolution films for quick review |
| `python run.py --pack` | Also writes `outputs/kaggle_bundle.zip` for the GPU notebooks |
| `python run.py --import-kaggle <full path>\wan_out.zip` | Imports Wan clips / ACE-Step candidates, then assembles (stops if the path is wrong) |
| `python -m pipeline.kaggle import-wan-clip FILE --shot s04 --seconds N [--estimated]` | Imports one downloaded Wan clip when the notebook's log was lost |
| `python run.py --retry-fallbacks` | Retries the main model for outputs a fallback made (e.g. gTTS lines) |
| `python -m pipeline.keyframes --dry-run` | Shows each composed prompt, seed, references and cache state |
| `python -m pipeline.report --write` | Rebuilds the measured cost/latency table in COSTS.md from `runs.jsonl` |
| `python -m pipeline.experiments snap-ab` | E11: the same preview with cuts on the beat (A) and at the planned times (B) |
| `python -m pipeline.experiments duck-sweep` | E2: ducking depth for several compressor settings |
| `python -m pytest -q` | 29 tests, no network or keys needed |

## The GPU stages (Kaggle)

Wan 2.2 and ACE-Step 1.5 need a GPU, so they run on a free Kaggle T4 and come back through a zip:

1. `python run.py --pack` writes `outputs/kaggle_bundle.zip`: the storyboard, a manifest, and only the keyframes
   whose Wan clip is missing or stale.
2. On Kaggle, create a Dataset from that zip. Open `notebooks/wan22_ti2v_kaggle.ipynb` and
   `notebooks/ace_step_kaggle.ipynb`, attach the dataset, set GPU **T4 x2** and Internet on, then
   *Save Version → Save & Run All (Commit)*, which runs in the background so a closed tab cannot kill it.
   On a T4 the Wan notebook runs the transformer in float16, the text encoder in bfloat16 and the VAE in float16
   (about 13.5 min per 5 s clip; FAILURES.md F16–F23).
3. Download `wan_out.zip` / `music_out.zip` and run `python run.py --import-kaggle <zip>`. The notebooks'
   logs (seed, steps, GPU, latency) are appended to `runs.jsonl`.
4. Listen to `outputs/music/candidates/`, set `music.chosen` and `music.chosen_reason` in `storyboard.json`.
5. Watch every Wan clip in the film. If one drifts (extra limbs, a changing face), set `"motion_backend":
   "kenburns"` and a `motion_note` on that shot; it then uses the Ken Burns move and is no longer packed
   (this film: 6 shots Wan, 4 Ken Burns; FAILURES.md F25).

Until a fresh Wan clip exists, a shot uses a Ken Burns move over its keyframe, and until a score is chosen the
film uses a clearly labelled procedural placeholder. The film never blocks on the GPU queue.

## Regenerate one shot (the walkthrough demo)

Change one narration line (or one `image_prompt`) in `storyboard.json`, then run `python run.py`. The stage reports
show `1 generated, N cached` and the run ends with, for example:

```
This run made 1 model call(s):
   narration  s03          gemini-3.8-flash-tts                       success     3.10s
```

## Outputs

| Path | Content |
|---|---|
| `outputs/film_9x16.mp4`, `outputs/film_16x9.mp4` | The film, 1080×1920 and 1920×1080, 24 fps, about -14 LUFS |
| `outputs/subtitles_en.srt` | English subtitles (also burned into both films) |
| `outputs/assembly_report.json` | Timeline, source of each shot, measured loudness, ducking depth, credits |
| `outputs/reference/` | Character portraits (conditioning) and reference sheets |
| `outputs/keyframes/`, `outputs/narration/`, `outputs/clips/{wan,kenburns}/`, `outputs/music/` | Stage outputs, each with a `.meta.json` cache record |
| `runs.jsonl` | One line per model call: model, parameters, seed, latency, cost, status, output hash |

## What it costs

All providers were used on free tiers, so the billed cost is $0. `COSTS.md` gives measured latency per stage and a
list-price equivalent, regenerated from `runs.jsonl` with `python -m pipeline.report --write`.

## Repository

```
storyboard.json          the contract: story, characters, shots, prompts, narration, music, mix, output
schema/                  JSON Schema, validated (plus runtime and reference checks) before every run
run.py                   one command for the whole pipeline
pipeline/                one module per stage, plus providers.py (API calls), media.py (FFmpeg), utils.py
notebooks/               Kaggle notebooks for Wan 2.2 TI2V-5B and ACE-Step 1.5
tests/                   pytest suite (mocked APIs, real FFmpeg)
DESIGN.md ARCHITECTURE.md EXPERIMENTS.md FAILURES.md COSTS.md ETHICS.md
```

## Configuration

`.env` (never committed) holds `GEMINI_API_KEY`, `CLOUDFLARE_ACCOUNT_ID` and `CLOUDFLARE_API_TOKEN`.
On a network behind an SSL-inspecting proxy, set `SSL_VERIFY=/path/to/corporate-ca.pem`. `SSL_VERIFY=false`
also works, but it turns certificate checks off. FFmpeg is provided by the `imageio-ffmpeg` wheel; set
`FFMPEG_BINARY` to use another.
