# From here to submission (due Thursday 26 November, 23:59 EAT)

Each step ends in something you can check. The order puts the long GPU jobs early so they run while you work.

## 1. Repository hygiene (10 min)
- [ ] Delete the old files: `main.py`, `testt.py`, `keyframes.py` (root), `video_editor.py`, `pipeline/music_score.py`.
- [ ] `git init` (if it is not a repo yet), make sure `.gitignore` is there, then `git status`: `.env` must **not** be listed.
- [ ] If `.env` was ever shared or committed: rotate the Gemini key and the Cloudflare token.
- [ ] `pip install -r requirements.txt` then `python -m pytest -q` → 24 passed.

## 2. Providers work from your machine (5 min)
- [ ] `.env`: keys + `SSL_VERIFY` (CA bundle path if IT can give you one, otherwise `false`).
- [ ] `python -m pipeline.smoke_test` → OK lines for Gemini TTS, FLUX.2 klein, FLUX.1 schnell. Note failures in FAILURES.md.

## 3. Pictures and voice (20 min)
- [ ] `python run.py --only reference keyframes narration --pack`
- [ ] Open `outputs/reference/*_portrait.jpg`. If a face is wrong, edit that character's `description`, re-run.
- [ ] Look at every keyframe. If one is off, change its `image_prompt` (or add `"seed": <n>`), re-run: only that shot regenerates.
- [ ] Check which narration lines came from Gemini vs gTTS: `python run.py --only narration` shows fallbacks.

## 4. Start the GPU jobs (start these early: they take the longest)
- [ ] Kaggle: phone-verify, create Dataset from `outputs/kaggle_bundle.zip` (name it `heritage-bundle`).
- [ ] Upload `notebooks/ace_step_kaggle.ipynb`, attach dataset, GPU T4, Internet on, *Save & Run All*.
- [ ] Upload `notebooks/wan22_ti2v_kaggle.ipynb`, same settings, *Save & Run All* (draft 480p).

## 5. Radio cut + near-final cut while the GPUs work
- [ ] `python run.py --radio-cut` (placeholder music) if you want an updated audio-only check.
- [ ] `python run.py` → full films with Ken Burns motion + placeholder score; watch both on a phone.

## 6. Import GPU results (when the notebooks finish)
- [ ] `python run.py --import-kaggle music_out.zip`, listen, set `music.chosen` + `music.chosen_reason`.
- [ ] `python run.py --import-kaggle wan_out.zip` → re-assembles with the Wan clips.
- [ ] If ACE-Step failed on Kaggle: generate in its web UI with the same caption/BPM, then
      `python -m pipeline.kaggle import-music-file my_score.wav --seed 22 --seconds <measured>`.

## 7. Second audience test (needs people)
- [ ] Show `outputs/film_9x16.mp4` to 3+ people from your audience; fill DESIGN.md §8; change the storyboard; re-run.

## 8. Docs from the logs (30 min)
- [ ] `python -m pipeline.report --write` (COSTS.md table), fill the free-tier table.
- [ ] Fill the TODO entries in EXPERIMENTS.md (E7–E11) and FAILURES.md (F13) with what you actually saw.
- [ ] ETHICS.md: confirm Emebet/Selam are not real people, or add consent records.
- [ ] Set `story.director` in storyboard.json if you want your name on the end card.
- [ ] Commit everything including `outputs/` and `runs.jsonl`; push to a **public** GitHub repo.
- [ ] Fresh clone in another folder → `python run.py --offline` → films rebuild with no keys.

## 9. Assignment 2
- [ ] Upload `film_9x16.mp4` and `film_16x9.mp4` (links open without login).
- [ ] Record the walkthrough (≤ 5 min): see `docs/WALKTHROUGH.md`.
- [ ] Post the film with the platform's AI label on, in your own words: the story, why it matters, one thing you learned.
- [ ] Write the report: see `docs/REPORT_OUTLINE.md`.
