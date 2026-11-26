# Experiments

Each entry is **hypothesis → change → result → decision**, with the evidence (a `run_id` in `runs.jsonl`, a
command you can re-run, or a file). Entries marked **TODO (you)** are set up so the measurement is easy. They
still need your run and, where people are involved, your audience.

---

### E1. Can FLUX.1 schnell be seeded for reproducible keyframes?
- **Hypothesis:** sending a fixed `seed` with each FLUX.1 schnell request makes keyframes reproducible.
- **Change:** added `seed` to the JSON body (run `20261125T133357Z-aa1496`).
- **Result:** all 6 requests failed with HTTP 400, *"Additional or unevaluated properties '/seed' … not allowed"*.
  The next run without the seed succeeded (`20261125T133700Z-7d29b9`).
- **Decision:** schnell cannot be seeded over the REST API. Keyframes moved to FLUX.2 [klein] 4B, which accepts
  `seed`, `width`, `height` and reference images. schnell stays as a text-only fallback that logs `seed: null`.

### E2. How strong should the ducking be?
- **Hypothesis:** about -10 dB of score reduction under the voice (the target in DESIGN.md) keeps every word
  clear without the music "pumping".
- **Change:** swept `sidechaincompress` threshold and ratio on the same loudness-matched voice (-16 LUFS) and
  score (-23 LUFS). Re-run with `python -m pipeline.experiments duck-sweep`.
- **Result** (score level change while the voice speaks; development run on stand-in assets, gTTS voice and
  placeholder score):

  | threshold | ratio | change under voice |
  |---:|---:|---:|
  | 0.02 | 6 | -16.4 dB (first setting: too deep, the music disappears) |
  | 0.02 | 3 | -13.1 dB |
  | 0.035 | 4 | -11.2 dB |
  | **0.04** | **4** | **-10.3 dB (chosen)** |
  | 0.04 | 5 | -11.0 dB |
  | 0.05 | 4 | -8.9 dB |
  | 0.05 | 3 | -7.9 dB |
  | 0.08 | 4 | -5.9 dB |
  | 0.1 | 3 | -4.1 dB |
- **Decision:** threshold 0.04, ratio 4. Every assembly logs `duck_depth_db`.
- **Check with the final assets** (Gemini voice, ACE-Step `seed_22` score): every assembly since run
  `20261126T075355Z-b0df8f` measures **-9.75 dB** under the voice: 0.55 dB less than the development result
  (-10.3 dB) and 0.25 dB from the -10 dB target, so the setting was kept. Whether every word is clear on a phone speaker is one of the
  questions of the second audience test (DESIGN.md §8).

### E3. Does a -1 dBTP target on the WAV survive AAC encoding?
- **Hypothesis:** normalising the final WAV to -1.0 dBTP keeps the MP4 at or below -1.0 dBTP.
- **Change / result:** with the target at -1.0, the AAC files measured **-0.5 dBTP** (`film_*_preview.mp4`,
  `python -m pipeline.experiments loudness`). With 0.7 dB of extra headroom on the WAV, they measured
  **-1.7 dBTP** at **-14.1 LUFS** integrated.
- **Follow-up (your first real run, FAILURES.md F13):** with the Gemini voice the MP4 measured **+7.2 dBTP**,
  so headroom on the WAV was not enough. Encoding the same final WAV (-1.6 dBTP) at different AAC bitrates:

  | AAC encoding | true peak of the MP4 audio |
  |---|---:|
  | 192 kb/s (old) | +1.4 dBTP |
  | 192 kb/s + 16 kHz low-pass | -1.0 dBTP |
  | **256 kb/s (new)** | **-1.4 dBTP** |
  | 320 kb/s | -1.6 dBTP |
- **Decision:** 256 kb/s plus a measured guard on the *encoded* file (lowers gain until it complies). Each film
  logs `aac_correction_db`; a value near 0 means the guard was not needed.

### E4. Is the first call to a model representative of its latency?
- **Hypothesis:** keyframe latency is stable per image.
- **Result:** in run `20261125T133700Z-7d29b9`, the first FLUX.1 schnell image took **15.3 s** and the next five
  took **2.9–4.1 s**.
- **Decision:** treat the first call as a cold start. Report the median as well as the mean in COSTS.md
  (`pipeline/report.py` does both), and run the smoke test first.

### E5. Why did the old Ken Burns clips look slightly off-speed?
- **Hypothesis:** the clips matched the film's 24 fps.
- **Result:** the old `outputs/clips/s1.mp4` was **25 fps**, because FFmpeg's `zoompan` filter defaults to 25 fps,
  while the film was rendered at 24 fps. The old command also looped the input image, which restarts the zoom
  for every input frame.
- **Decision:** a single-frame input, `zoompan … :fps=24`, and a 2× upscale before zooming to remove sub-pixel
  jitter. Assembly renders every segment at exactly 24 fps with frame-exact lengths.

### E6. How many characters per subtitle line fit a vertical frame?
- **Hypothesis:** 30 characters per line fits 1080×1920 at a readable size.
- **Result:** with a wide bold font (DejaVu Sans Bold), the 30-character line overflowed the frame width in
  9:16.
- **Decision:** 26 characters per line in 9:16 (42 in 16:9), and the renderer shrinks the font until the widest
  line fits 92% of the frame, because font widths differ between Windows, macOS and Linux.

### E7. Gemini 3.8 Flash TTS vs gTTS for Amharic narration
- **Hypothesis:** Gemini TTS with the style annotation sounds warmer and less like a news reader than gTTS
  (DESIGN.md feedback 2).
- **How:** the s03 line rendered by gTTS with the pipeline's own fallback function
  (`outputs/experiments/e7_s03_gtts.wav`, logged in `runs.jsonl`), played against the Gemini version
  (`outputs/narration/s03.wav`) to the three viewers of the second audience test (DESIGN.md §8) as X and Y,
  without saying which was which.
- **Result:** 2 of 3 found X, Gemini, warmer (software engineer, content creator); 1 chose Y, gTTS (QA engineer).
  Gemini also reads the same text more slowly, 6.9 s against 6.3 s, as the "slow-paced" style asks.
- **Decision:** keep Gemini; gTTS stays the fallback. Three listeners is weak evidence, but it points the same way
  as radio-cut feedback 2.

### E8. Do reference portraits keep the grandmother consistent?
- **Hypothesis:** FLUX.2 klein with the c1 portrait as `input_image_0` keeps Emebet recognisable across s02, s03,
  s08 and s09; text-only prompts do not (the old s2 and s6 show different women).
- **How:** after the normal run, copy `outputs/keyframes/s09.jpg` aside. Set `keyframes.model` to
  `flux-1-schnell` (text only), run `python -m pipeline.keyframes --shots s09`, keep that image too, then set
  the model back and re-run to restore the klein version. Show both next to s03 to three people: "Is this the
  woman from shot 3?"
- **Result so far (no A/B yet):** in the final film Emebet has the same face and the same white netela with a
  red-and-gold border in s02, s03 and s09, and Selam the same face and cream sweater in s06, s07 and s09. The one
  failure was s08, where attaching **both** portraits produced a third face (FAILURES.md F20).
- **Decision:** keep portrait conditioning. When two characters share a close shot, ask for hands only
  (*"no faces visible"*): the portraits still carry skin tone and clothing, without a third face appearing. **TODO (you):** the text-only A/B with three people, if time allows.

### E9. Wan 2.2 at 480p on a Kaggle T4: what does a clip cost?
- **Hypothesis:** a 121-frame 480p clip with 30 steps fits the T4 and takes minutes, not hours.
- **How:** `notebooks/wan22_ti2v_kaggle.ipynb`; the import adds `latency_s`, `peak_vram_gb`, `dtype` and
  placement per clip to `runs.jsonl`.
- **Change on the way:** bfloat16 ran out of memory on the T4 (FAILURES.md F16) and a float32 VAE ran out of memory
  while decoding (F23). Final setup: transformer fp16, text encoder bf16, VAE fp16, `device_map="balanced"` over
  2×T4, 608×608.
- **Result:** 7/7 clips in one background run, **806–809 s each** (mean 807 s: about 690 s for 30 steps at
  about 23 s/step, about 2 min to decode and save), peak 11.7 GB VRAM, no black or NaN frames with the fp16 VAE.
  s01–s03 about 760 s each (estimated, F18). 10 clips ≈ 132 min, ≈ $1.54 list price on 2×T4, $0 billed.
- **Decision:** keep 480p and 30 steps. 720p has 2.3× the pixels, so likely 30+ min a clip (not measured), which
  is too slow before the deadline.

### E10. Which ACE-Step candidate fits the film?
- **Hypothesis:** the tizita-mode caption at 72 BPM gives a reflective washint-led score that sits under the
  voice.
- **How:** three seeds (11, 22, 33) from the notebook. Listen to each under the narration with
  `python run.py --radio-cut` after setting `music.chosen`.
- **Result:** the three 75 s candidates took 17 s, 12 s and 12 s on one T4 (model load 46 s; FAILURES.md F15).
- **Decision:** `music.chosen` = `seed_22`: *"Calmest washint melody, sits under the voice without fighting it,
  and ends softly for the end card."* (`music.chosen_reason`). Under the final voice it ducks by -9.75 dB (E2).

### E11. Do beat-snapped cuts feel better than the planned durations?
- **Hypothesis:** cutting on the beat of the score (`output.snap_cuts_to_beat: true`) makes the edit feel
  intentional. With 72 BPM each cut moves by at most 0.42 s.
- **How:** `python -m pipeline.experiments snap-ab` renders the same 9:16 preview twice into `outputs/experiments/`:
  **A** with cuts on the beat, **B** at the planned times. It leaves `storyboard.json` untouched and writes the cut
  times to `outputs/experiments/snap-ab.json`. Viewers see A and B without being told which is which.
- **Result: not measurable in this round.** The two previews shown to the three viewers were identical: version B
  had been rendered before the storyboard edit was saved, so both cut on the beat. This was found afterwards with
  FFmpeg scene detection (FAILURES.md F27), and the command above was written so it cannot happen again. Even so,
  two viewers preferred A and one saw no difference: a preference between two identical edits. With three viewers,
  a shift of at most 0.42 s per cut is below what this test can detect, and votes appear where there is no
  difference.
- **Decision:** keep snapping (it costs nothing). The corrected A/B was not re-run before the deadline.

### E12. Wan clip or Ken Burns, shot by shot
- **Hypothesis:** real motion from Wan beats a Ken Burns move on every shot.
- **How:** checked every Wan clip in the assembled 16:9 film at the start, middle and end of each shot.
- **Result:** 6/10 clean (s01 smoke rising, s04, s05, s07 typing, s08 the hands closing together, s10 the netela
  moving in the wind). 4 drifted in the last 1–2 s: s02 an extra arm, s03 the face washes out, s06 Selam turns
  away and her hair changes, s09 a light flare and a stranger's hands (FAILURES.md F25).
- **Decision:** `motion_backend: "kenburns"` for s02, s03, s06, s09. Wan held up on objects and single small
  actions; it failed on long holds on a face (s03, s06) and on a two-person scene (s09).
