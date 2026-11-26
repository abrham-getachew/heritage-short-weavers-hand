# Failure journal

What broke, what I tried, and what fixed it or worked around it. Evidence is a `run_id` in `runs.jsonl`, a
file, or a test in `tests/test_pipeline.py`. Newest entries go at the bottom.

---

### F1. Gemini TTS returned 503 and 403 (narration)
- **What happened:** the first narration script called Gemini TTS and failed with HTTP 503 (overloaded) and 403
  (permission). This was before `runs.jsonl` existed, so those attempts are not in the log.
- **Workaround then:** switched every line to gTTS (Google Translate voice); run `20261125T132819Z-cdf5bf`,
  6 lines, 1.6–3.3 s each.
- **Fix now:** `pipeline/providers.py` retries 503/429 with backoff and does not retry 403. After retries the
  narration stage falls back to gTTS **for that line only** and logs every attempt.
  `python run.py --retry-fallbacks` tries Gemini again later.
- **Resolved:** in run `20261125T172406Z-4451b2`, Gemini 3.8 Flash TTS produced all 6 lines (5.0–8.3 s per
  call). s09 hit the free tier's limit once (HTTP 429, *"limit: 3 requests per minute"*) and succeeded on the
  automatic retry (14.7 s). No line needed gTTS.
- **The tool had moved:** the current model is `gemini-3.8-flash-tts` on the **Interactions API**
  (`/v1beta/interactions`, `speech_config`, a style passed as `speech_metadata`). The old
  `generateContent` + `responseModalities` call shape is no longer what the docs show.

### F2. TLS errors behind the corporate proxy (keyframes)
- **What happened:** 6 × `SSLError` in run `20261125T133013Z-987763`. The office network re-signs HTTPS traffic.
- **Fix:** `SSL_VERIFY` in `.env`. The preferred value is a path to the corporate CA bundle; `false` works but
  turns verification off. The error message now names the setting.

### F3. FLUX.1 schnell rejects `seed`, and the log then recorded a seed that was never sent
- **What happened:** 6 × HTTP 400 *"'/seed' … not allowed"* (run `20261125T133357Z-aa1496`). The seed was
  removed from the request, but the logger still wrote the derived seed. The 6 successful lines in run
  `20261125T133700Z-7d29b9` therefore show seeds **that were not used**. The real value for those lines is
  "no seed".
- **Fix:** `log_run` now records only the seed actually sent (`null` for schnell), and keyframes moved to
  FLUX.2 klein, which takes a seed (EXPERIMENTS.md E1). The old lines are left as they were, as a record of the
  bug.

### F4. The film was 25.7 s; the brief requires 60–90 s
- **Cause:** the old storyboard had 6 shots (40 s), and the old `assemble.py` cut every shot to its narration
  length (gTTS lines are about 2.7 s), ignoring the storyboard durations.
- **Fix:** v2 storyboard has 10 shots, 69 s plus a 4 s end card (73 s). The timeline uses storyboard durations
  and only *lengthens* a shot when its voice needs more time. The validator rejects a storyboard outside
  60–90 s.

### F5. Subtitles silently missing
- **Cause:** moviepy's `TextClip` needs ImageMagick, which was not installed, and `except Exception: pass` hid
  the error. The subtitles would also have been Amharic, while the brief asks for English.
- **Fix:** subtitles are rendered with Pillow and overlaid with FFmpeg (no ImageMagick or libass). The schema
  requires an English `subtitle` on every narrated shot. Errors are never swallowed.

### F6. moviepy 1.x code vs `moviepy>=2.0` in requirements
- **Cause:** the virtualenv had moviepy 1.0.3, but `requirements.txt` asked for 2.x, where `moviepy.editor`,
  `set_duration` and `volumex` no longer exist. A clean clone would have crashed in assembly.
- **Fix:** removed moviepy. Assembly is plain FFmpeg, shipped by the `imageio-ffmpeg` wheel, so no system
  install is needed on Windows.

### F7. Assembly latency logged as 0.00 s
- **Cause:** `log_run` was called *inside* the `with Stopwatch()` block, before the elapsed time was set
  (run `20261125T141620Z-476725`).
- **Fix:** log after the block. Assembly lines now carry real latency and measured LUFS, true peak and ducking
  depth.

### F8. The "score" was filtered noise, logged as a success
- **Cause:** the old music stage generated pink noise through a low-pass filter and never checked FFmpeg's
  return code (run `20261125T141420Z-65f4bc`).
- **Fix:** the ACE-Step 1.5 notebook produces the real score. The local fallback is a beat-aligned, clearly
  labelled placeholder used for the radio cut, and it is named as a placeholder in the end-card credits. FFmpeg
  failures raise.

### F9. The grandmother does not look like the same woman across shots
- **Cause:** each keyframe was generated from text alone, with no seed control and no reference image.
- **Fix:** a reference stage (portrait, then a three-view sheet), with FLUX.2 klein conditioned on the portrait
  for every shot that features the character (DESIGN.md §7, EXPERIMENTS.md E8).

### F10. Editing a prompt did not regenerate anything
- **Cause:** caching was "skip if the file exists", so a changed prompt kept the old image. That would have broken
  the live walkthrough demo.
- **Fix:** input-hash caching with `*.meta.json` records. Upstream hashes chain into downstream inputs
  (`tests/test_pipeline.py::test_keyframes_cache_regenerates_only_changed_shot`).

### F11. Secrets and identifiers
- **What happened:** `.env` was inside the project folder that was zipped and shared, and there was no
  `.gitignore`. The Cloudflare account id appeared inside error messages in `runs.jsonl`.
- **Fix:** `.gitignore` excludes `.env`, `.venv/` and `.idea/`. The logger redacts secret-looking keys and the
  values of secret environment variables (now including the account id), and existing log lines were redacted.
  **TODO (you):** `.env` was inside the zip that was shared, so rotate the Cloudflare API token and the Gemini
  key, and write the date here. `.env` was never committed to git.

### F12. Development bugs caught by measuring
- 9:16 subtitles overflowed the frame with a wide font → auto-fit (EXPERIMENTS.md E6).
- The MP4 true peak came out at -0.5 dBTP against a -1 target after AAC → 0.7 dB headroom (E3).
- The placeholder score was regenerated on every run, because the music stage and assembly computed its length
  differently. Spotted because `music` reported "1 generated" twice in a row → both now use the planned runtime
  as the cache key.

### F13. The first real film had true peak +7.2 dBTP (limit -1)
- **What happened:** run `20261125T172406Z-4451b2` logged both films at -14.3 LUFS but **+7.2 dBTP**. The
  logger caught it because every render measures its own output.
- **Cause (reproduced):** to reach -14 LUFS the mix needs about +4.7 dB of gain, so loudnorm limits it (dynamic
  mode). The final WAV was correct (-1.6 dBTP), but FFmpeg's AAC encoder at 192 kb/s adds inter-sample
  overshoot to such dense audio: +3 dB on test speech, more on the Gemini voice.
- **Fix:** encode the soundtrack once at 256 kb/s, measure the *encoded* file, and lower the gain until its
  true peak is at or below the ceiling (`media.encode_aac_guarded`; warns if more than 1.5 dB is needed).
  Intermediate mixes are now 32-bit float, so nothing clips before the end. `assembly_report.json` records
  loudness and true peak at every stage (voice, music, mix, final WAV, AAC).
  Test: `test_aac_true_peak_guard_corrects_encoder_overshoot`.
- **Result:** run `20261126T040936Z-eee735`: -14.3 LUFS, **-1.6 dBTP**. With the ACE-Step score (run
  `20261126T075355Z-b0df8f`): -14.2 LUFS, -1.4 dBTP; re-measured independently on the uploaded MP4s:
  -14.19 LUFS, -1.40 dBTP.

### F14. Leftover files from the previous version broke the test run
- **What happened:** the first `pytest` run after upgrading showed **12 failed, 34 passed**. All 12 failures came
  from `tests/test_utils_and_keyframes.py` and `schema/storyboard.example.json`, left over from the step 1–2
  version. They tested functions and a storyboard format that no longer exist.
- **Fix:** deleted both files, after which **24 passed** (25 after the audio-guard test was added).
  Lesson: when a version replaces another, remove the old files instead of only adding new ones.

### F15. ACE-Step on Kaggle: matplotlib crashed on import
- **What happened:** the `uv` install of ACE-Step 1.5 worked (Python 3.12, 141 packages), but the job died at
  import with *"Key backend: 'module://matplotlib_inline.backend_inline' is not a valid value"*. The Kaggle
  notebook sets `MPLBACKEND` for its own inline charts; the separate `uv` environment inherited the variable
  but has no inline backend.
- **Fix:** run the job with `MPLBACKEND=Agg` (also set at the top of the job script). The zip cell now creates
  its folder, so a failed job no longer causes a second error.
- **Result:** model download of 28 files in 31 s, load in 46 s on a Tesla T4. ACE-Step chose float16 itself on
  the pre-Ampere GPU. Three 75 s candidates in **17 s, 12 s and 12 s** (seeds 11, 22, 33), imported in run
  `20261126T050510Z-73ce9d`; `seed_22` chosen.

### F16. Wan 2.2 out of GPU memory on the T4
- **What happened:** every shot failed within about 20 s: *"CUDA out of memory. Tried to allocate 11.20 GiB.
  GPU 1 has a total capacity of 14.56 GiB of which 2.74 GiB is free"*. s01–s06 failed before the run was
  stopped. They were logged in that session's `wan_runs.jsonl`, which was lost with the session (F18), so these
  attempts are not in `runs.jsonl`.
- **Cause:** `torch.cuda.is_bf16_supported()` returns True on a T4, so the notebook chose bfloat16. But the T4
  (compute capability 7.5) has no memory-efficient attention kernel for bfloat16, so PyTorch fell back to the
  plain attention method, which builds the full attention table for about 11,000 video positions at once.
- **Fix:** choose dtypes by compute capability: on a T4 the transformer runs in float16 (memory-efficient
  attention exists there) and the UMT5 text encoder stays in bfloat16 (T5-family encoders can overflow in
  float16).
- **Result:** s01 ran at **21.4 s per step** (30 steps in about 10.5 min).

### F17. Wan stalled after re-running the load cell
- **What happened:** after re-running the model-loading cell without a clean kernel restart, the loader printed
  *"Some parameters are on the meta device because they were offloaded to the cpu"*, and the generation cell
  showed no progress for over 5 minutes.
- **Cause:** the first (bfloat16) model was still on the GPUs, so the second copy did not fit and parts were
  placed on the CPU, where the prompt encoder crawls.
- **Fix:** restart the kernel before reloading. The loading cell now stops if a GPU is less than 90% free, and
  if any component is placed on the CPU. Correct placement: `{'text_encoder': 0, 'transformer': 1, 'vae': 1}`.

### F18. Kaggle sessions were lost twice during Wan generation
- **What happened:** two interactive Wan sessions ended mid-run. Kaggle showed no reason (most likely an idle or
  browser disconnect). Each session's log and `wan_runs.jsonl` were lost with it. s01–s03 had already been
  downloaded as MP4s.
- **Fix:** `python -m pipeline.kaggle import-wan-clip <file> --shot sXX --seconds 760 --estimated` imports a
  downloaded clip on its own. It checks the clip length against `num_frames / 24`, writes the meta for the current
  inputs, and logs the run with `manual: true` and the latency marked *estimated* (about 760 s, from the progress
  bar). The other 7 shots ran as a background commit (*Save & Run All*), which does not need the browser open, and
  the generation cell skips clips that already exist, so a re-run continues instead of starting over.
  Test: `test_manual_wan_clip_import_checks_length_and_logs_honestly`.
- **Lesson:** long GPU jobs go in a commit, not an interactive session; download each clip as soon as it lands.

### F19. A slow decode was misread as a stall, and a finished clip was cancelled
- **What happened:** after s01's 30 steps, no `success` line appeared for a few minutes. That was misread as a
  stall (the VAE supposedly on the CPU), and the cell was cancelled. A check then printed `VAE was on: cuda:1`:
  it had simply been decoding. About 15 minutes of GPU time were lost.
- **Measured later:** decoding 121 frames at 608×608 in float32 on a T4 ran about 9 minutes (1176 s total minus
  about 640 s of steps) and then ran out of memory (F23). In float16 the decode and export take about 2 minutes
  (807 s per clip minus about 690 s for the 30 steps).
- **Lesson:** before cancelling, compare timestamps and check the GPU busy indicator.

### F20. Wrong person in s08
- **What happened:** reviewing the film showed s08 ("two generations touch") with a middle-aged woman in a shawl
  instead of Selam. With both reference portraits attached, the model drew two faces.
- **Fix:** a hands-only prompt that says *"no faces visible"* (young hand, cream sweater cuff, tibeb bracelet, on
  an old weathered hand at the edge of a netela). Both portraits are still attached as references, which keeps
  the two characters' skin tones and clothing; only the faces are gone (see `outputs/keyframes/s08.meta.json`). Run `20261126T075355Z-b0df8f` regenerated **only s08** (1 model call, 8.99 s;
  `keyframes 1 generated, 9 cached`). The s08 Wan clip already being made from the old image was dropped from
  the Kaggle run, because the import would have rejected it as stale.

### F21. Full-range colour would have clashed with the Wan clips
- **What happened:** the films were encoded as full-range video (`yuvj420p`, `pc`), because the keyframes are
  JPEGs, while Wan clips are limited range. Joining segments of both ranges with `-c copy` can make some shots
  look washed out or crushed.
- **Fix:** every segment and the end card are converted to limited range before joining
  (`scale=out_range=tv`). Test with a limited-range clip in s02: identical brightness before and after
  (mean RGB 77.9 / 97.1 / 89.7 at s01–s03). In the final film, less than 0.4% of pixels in any shot fall
  outside the limited range (encoder ringing at hard edges).

### F22. Wan 2.2 results on Kaggle 2×T4
- **Setup that worked:** transformer float16, UMT5 text encoder bfloat16, VAE float16, `device_map="balanced"` over
  2×T4, 608×608, 121 frames (5.04 s at 24 fps), 30 steps, guidance 5.
- **Timing:** s04–s10 in one background commit run: **806–809 s per clip** (mean 807 s, about 13.5 min), peak
  **11.7 GB** VRAM on GPU 0, 7/7 success, no black or NaN frames. s01–s03: about 760 s each, estimated (F18).
- **Total:** 132 min for 10 clips (94 min measured + 38 min estimated). Failed or cancelled runs (F16, F17, F19,
  F23) add at least 20 more minutes that are not in `runs.jsonl`.
- **Used in the film:** 6 of 10 (s01, s04, s05, s07, s08, s10); 4 replaced with Ken Burns (F25).
- **Cost:** $0 billed (Kaggle free quota). List-price equivalent: 2.2 h × 2 GPUs × $0.35 per T4-hour ≈ **$1.54**.

### F23. Wan VAE decode ran out of memory after 30 good steps
- **What happened:** s01 finished all 30 steps and then failed at the end of decoding: *"CUDA out of memory.
  Tried to allocate 512.00 MiB … 472.81 MiB is free"* (`s01: error in 1176s`). The VAE ran in float32 on
  cuda:1, the same GPU as the float16 transformer.
- **Cause:** a float32 decode of 121 frames at 608×608 needs its largest buffers at the final un-patchify step,
  and with the transformer on the same GPU there was not enough memory left.
- **Fix:** on a T4 the VAE is loaded in float16 (notebook cell 3). Because float16 can overflow, every clip's
  middle frame is checked for NaN or black output before it is saved. The decode dropped from about 9 min to
  about 2 min, and 7/7 clips passed the check (F22).

### F24. The Kaggle import silently imported nothing
- **What happened:** `python run.py --import-kaggle wan_out.zip` printed `wan []` and rebuilt the films with Ken
  Burns. The zip was in Downloads, not in the project folder, and a missing path was treated as an empty folder.
- **Fix:** the import now stops with *"does not exist. Give the full path"* (exit code 2), and also stops when the
  folder has no `wan_runs.jsonl` or `music_runs.jsonl`. Nothing else runs after a failed import.
  Test: `test_kaggle_import_refuses_missing_or_foreign_paths`.

### F25. Wan clips with artifacts in 4 of 10 shots
- **What happened:** checking every shot of the assembled film at its start, middle and end showed that Wan 2.2
  TI2V-5B drifted in the last 1–2 s of 4 clips: **s02** an extra white arm entering from the left, **s03** the
  grandmother's face washed out and changed, **s06** Selam turned away and her hair changed, **s09** a light
  flare and a stranger's hands holding cups. The other 6 clips were clean.
- **Fix:** a per-shot `motion_backend: "kenburns"` with a required `motion_note` (schema `dependentRequired`).
  These 4 shots use the Ken Burns move on their keyframe, the other 6 keep Wan, and `--pack` no longer sends
  Ken Burns shots to Kaggle. The rejected clips stay in `outputs/clips/wan/` as evidence.
  Test: `test_per_shot_kenburns_override_beats_a_fresh_wan_clip`.
- **Lesson:** image-to-video drifts most at the end of a clip, on long holds on a face, and in scenes with two
  people. Review every clip before the cut (EXPERIMENTS.md E12).

### F26. Three tests failed after the storyboard switched 4 shots to Ken Burns
- **What happened:** a check before pushing to GitHub ran `pytest` on the final project: **3 failed, 25 passed**.
  The Wan tests packed and imported s02, but s02 now has `motion_backend: "kenburns"` (F25), so it was no longer
  packed (6 Wan jobs instead of 10).
- **Cause:** the `sb` test fixture read the real `storyboard.json`, so the film's editing choices leaked into
  tests about the pipeline.
- **Fix:** the fixture removes per-shot motion overrides before each test, and a separate check still validates
  the real file as it is. **28 passed.**

### F27. The film's length changed between identical runs (73.1 s, 73.0 s, 72.6 s)
- **What happened:** while preparing the second audience test, a re-assembly with nothing changed measured
  **72.6 s**, although its own timeline said 73.17 s. Earlier identical runs measured 73.13 s and 73.0 s, and two
  previews made from the same settings measured 73.05 s and 73.17 s.
- **Cause:** in the duck-and-mix step, the `sidechaincompress` output sometimes ended early (`mix.wav` was
  65,536 bytes, 8,192 samples, shorter than its inputs), and the final mux used `-shortest`, so the film was cut
  to the audio and lost up to half a second of the end card.
- **Fix:** both mix outputs are padded and trimmed to the exact film length, the mux uses `-t <film length>`
  instead of `-shortest`, and assembly warns if a film differs from its timeline by more than 1.5 frames. The
  end-to-end test now checks that `mix.wav` and the film match the timeline.
- **Found on the way:** the first E11 attempt rendered version B before the storyboard edit was saved, so A and B
  had identical cuts (checked with FFmpeg scene detection). The comparison is now one command,
  `python -m pipeline.experiments snap-ab`, which renders both versions without editing `storyboard.json`.
