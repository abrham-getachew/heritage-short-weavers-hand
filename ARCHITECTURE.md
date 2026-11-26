# Architecture

## Principles

1. **One contract.** `storyboard.json` is the only input a person edits. Every prompt, seed, voice, music cue,
   mix setting and output rule lives there, not in code. `schema/storyboard_schema.json` validates it before any
   stage runs, and `pipeline/utils.py` adds the checks JSON Schema cannot express: unique ids, character
   references that exist, a total runtime of 60–90 s, and a consent record for any real person.
2. **Stages are pure functions of their inputs.** Each stage reads the storyboard and upstream files and writes
   its outputs. Next to every output it writes `<name>.meta.json`, which records the hash of everything that
   produced it.
3. **Never block the film.** Every GPU or remote model has a local or free fallback, so a quota or a queue
   degrades the film instead of stopping it, and the fallback is visible in logs, reports and credits.
4. **Log every call.** Every attempt to call a model, successful or not, is one line in `runs.jsonl`.

```mermaid
flowchart LR
  SB[storyboard.json] -->|validate| REF[reference<br/>portrait + sheet per character]
  REF -->|portrait sha256| KF[keyframes<br/>FLUX.2 klein + refs]
  SB --> NAR[narration<br/>Gemini TTS / gTTS]
  KF -->|keyframe sha256| MS[moving shots<br/>Wan 2.2 on Kaggle / Ken Burns]
  SB --> MUS[music<br/>ACE-Step 1.5 on Kaggle / placeholder]
  MS --> ASM[assemble<br/>FFmpeg]
  NAR --> ASM
  MUS --> ASM
  ASM --> OUT[film_9x16.mp4<br/>film_16x9.mp4<br/>subtitles_en.srt]
```

## Stages and contracts

| Stage | Reads | Writes | Cache key (inputs hash) | Model / fallback | Runs on |
|---|---|---|---|---|---|
| reference | `characters[]`, `style`, `keyframes` | `outputs/reference/<c>_portrait.jpg`, `<c>_sheet.jpg` | prompt, size, seed, model (+ portrait hash for the sheet) | FLUX.2 klein 4B / FLUX.1 schnell | Cloudflare Workers AI |
| keyframes | shot `image_prompt`, `characters`, `seed`; `style`; portraits | `outputs/keyframes/<id>.jpg` | composed prompt, size, seed, model, **portrait hashes** | FLUX.2 klein 4B with up to 4 reference images / FLUX.1 schnell (text only) | Cloudflare Workers AI |
| narration | shot `narration`, `narration` block | `outputs/narration/<id>.wav` | text, voice, style, model, language | Gemini 3.8 Flash TTS / gTTS | Gemini API |
| moving_shots | keyframe, `motion_prompt`, `moving_shots` block, shot `motion_backend` | `outputs/clips/wan/<id>.mp4`, `outputs/clips/kenburns/<id>.mp4` | **keyframe hash**, prompt, Wan settings, seed | Wan 2.2 TI2V-5B / FFmpeg pan-and-zoom (also chosen per shot with `motion_backend`) | Kaggle 2×T4 / local |
| music | `music` block, film length | `outputs/music/candidates/seed_<n>.wav`, `placeholder.wav` | caption, lyrics, BPM, key, duration, seed | ACE-Step 1.5 turbo / procedural placeholder | Kaggle T4 / local |
| assemble | everything above, `mix`, `output` | `outputs/film_*.mp4`, `subtitles_en.srt`, `assembly_report.json` | always re-rendered (local, about 1–2 min) | FFmpeg | local |

`pipeline/providers.py` holds every remote API call (Cloudflare multipart and JSON, Gemini Interactions API),
so the stages hold only the policy: when to call, what to cache, which fallback to use.

## Caching

`utils.is_fresh(output, inputs)` is true only if the output exists, its meta records the same inputs hash, and
the file's own sha256 still matches. That last check means a file edited by hand counts as stale.

Hashes chain downstream. A reference portrait's hash is part of every keyframe it conditions, and a keyframe's
hash is part of its clip's inputs. Regenerating Emebet's portrait therefore regenerates exactly the shots she
appears in, and their clips. Changing one narration line regenerates one WAV. `run.py` ends by listing the model
calls of this run, which is the evidence for the walkthrough's "only that shot regenerated".

Kaggle stages keep the same guarantee across machines. `python run.py --pack` puts each job's exact inputs into
`manifest.json`, the notebooks echo them back in their log lines, and `--import-kaggle` accepts a clip only if
those inputs still equal the current ones. If a shot is edited after packing, its old Wan clip is ignored and the
Ken Burns version is used until the notebook runs again. Shots set to `motion_backend: "kenburns"` are not packed.

When a session's log is lost but its clips were downloaded, `python -m pipeline.kaggle import-wan-clip FILE --shot
sXX --seconds N [--estimated]` imports one clip: it checks the length against `num_frames / 24`, writes the meta for
the current inputs, and logs the run with `manual: true` and, if given, the latency marked as estimated.

## Failure handling

| Situation | Behaviour |
|---|---|
| 408/429/5xx, timeouts, connection resets | Up to 3 attempts with exponential backoff (honours `Retry-After`); each failed attempt is logged with `status: "error"` |
| 4xx (bad input, forbidden) | Not retried; goes straight to the stage's fallback |
| FLUX.2 klein fails | FLUX.1 schnell with a text-only prompt; meta `fallback: true`; `--retry-fallbacks` retries klein later |
| Gemini TTS fails (403/503/quota/no key) | gTTS for that line; same retry flag |
| No fresh Wan clip | Ken Burns clip over the keyframe; listed in the moving-shots report as a fallback |
| A Wan clip has artifacts | Set `motion_backend: "kenburns"` and a `motion_note` on that shot (the schema requires both); reported as "Ken Burns by choice" |
| Kaggle import path missing, or not a Kaggle output | Stops with exit code 2 and a message; nothing else runs |
| Kaggle session lost | Run the notebook as a background commit; the generation cell skips finished clips; downloaded clips can be imported one by one with `import-wan-clip` |
| No ACE-Step score chosen | Procedural placeholder (beat-aligned to the storyboard BPM), named as such in the end-card credits |
| TLS error behind a proxy | Clear message pointing to `SSL_VERIFY` (CA bundle preferred) |
| Missing upstream file | Stage reports `FAILED <id>`; `run.py` refuses to assemble and names what is missing |
| Narration longer than its shot | Shot is lengthened (never cuts the voice); later shots move back; a warning names the shot |
| `--offline` | No remote calls; missing or stale outputs are reported as failures |

## Logging (`runs.jsonl`)

One JSON object per line: `run_id`, `timestamp`, `stage`, `shot_id`, `provider`, `model`, `parameters`,
`seed` (the seed actually sent, or `null` if the model takes none), `latency_s`, `cost_usd` (list price),
`cost_basis`, `status`, `error`, `output_path`, `output_sha256`, `code_version` (git SHA), plus stage extras
(`attempt`, `width`/`height`, `fallback`, `audio_s`, `gpu`, `lufs`, `true_peak_db`, `duck_depth_db`). Keys that
look like secrets, and the values of secret environment variables (keys, tokens, account id), are redacted
before writing. Lines from Kaggle are merged on import and marked `"imported": true`.

## Assembly

- **Timeline:** shot durations are rounded to whole frames at 24 fps. With `output.snap_cuts_to_beat`, each cut
  moves to the nearest beat of `music.bpm` (each cut snaps near its planned time, so no drift accumulates).
- **Picture:** each shot uses its best clip (a fresh Wan clip if the shot's backend is `wan`, else Ken Burns), reframed around `focus` to
  1080×1920 and 1920×1080. It is cropped when the crop keeps at least 50% of the frame; otherwise it gets a
  blurred fill. Short clips are slowed up to 1.5× and then hold their last frame.
- **Subtitles:** the shot's English `subtitle` is split into cues of at most 2 lines (42 characters per line
  in 16:9, 26 in 9:16) and timed to the narration. Cues are rendered with Pillow and overlaid by FFmpeg, so
  there is no libass or ImageMagick dependency. They are also written to `subtitles_en.srt`.
- **Sound:** narration is placed at `start + offset`. Voice is normalised to -16 LUFS and the score to -23 LUFS
  (two-pass EBU R128). The score is ducked by `sidechaincompress` keyed by the voice (threshold 0.04, ratio 4:
  about -10 dB, measured in EXPERIMENTS.md). The final mix is normalised to -14 LUFS with true peak at or below
  -1 dBTP after AAC.
- **End card:** "Made with AI", a disclosure that depends on the characters' `real_person` flags, and the models
  actually used (read from each output's meta, so a fallback shows up in the credits).

## GPU notes (Kaggle T4)

The T4 (compute capability 7.5) reports bfloat16 as supported but has no memory-efficient attention kernel for it,
so the Wan notebook runs the transformer in float16, the UMT5 text encoder in bfloat16 and the VAE in float16,
balanced over two T4s (`text_encoder` on GPU 0, `transformer` and `vae` on GPU 1). The load cell stops if a GPU is
less than 90% free or if any component lands on the CPU, and every clip is checked for NaN or black frames before
it is saved (FAILURES.md F16, F17, F23). On an Ampere or newer GPU the notebook uses bfloat16 throughout.

## Known limits

- FLUX.1 schnell cannot be seeded through the REST API, so fallback keyframes are not bit-reproducible.
- GPU kernels on Kaggle are not guaranteed deterministic, even with fixed seeds.
- gTTS is an unofficial endpoint; its voice can change without notice.
- Wan 2.2 TI2V-5B at 480p drifts in the last 1–2 s of some clips, most on long holds on a face and on scenes with
  two people (4 of 10 shots here; FAILURES.md F25). Every clip needs a human check before the cut.
