# Failure journal

What broke, what I tried, and what fixed it or worked around it. Evidence is a `run_id` in `runs.jsonl`, a
file, or a test in `tests/test_pipeline.py`. Newest entries go at the bottom. **TODO (you)** marks entries to
complete when you run the Kaggle stages.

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
  call). s09 failed once and succeeded on the automatic retry (14.7 s). No line needed gTTS.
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
  **TODO (you):** if `.env` was ever committed or shared, rotate the keys.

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
- **Result:** after the fix the films measure -14.3 LUFS and -1.6 dBTP (run `20261126T040936Z-eee735`).

### F14. Kaggle runs. **TODO (you)**
Record what actually happens: phone verification, GPU quota left, out-of-memory errors, fp16 black frames on the
T4 (the notebook detects them), download or extraction problems, ACE-Step install or API changes (the job script
filters arguments by signature), and what you did about each.
