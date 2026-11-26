# DESIGN.md - The Heritage Short: "The Weaver's Hand"

## 1. Audience and Intent
* **Audience:** Ethiopian diaspora and local youth (specifically those balancing modern tech careers with traditional roots).
* **Intent:** To evoke a sense of pride, connection, and continuity. I want the viewer to feel that traditional crafts (like weaving) and modern tech engineering require the same patience, precision, and resilience.

## 2. The Prototype: Radio Cut User Test (Phase 1)
* **What I tested:** A 60-second audio-only sequence. It featured the Gemini TTS Amharic narration reading the storyboard, layered over an acoustic Washint (flute) track.
* **Who I tested it with:** 
  1. My brother (lives with me, understands the tech struggle).
  2. A colleague from Safaricom (familiar with Amharic media and tech).
  3. A diaspora friend (to gauge emotional resonance).

## 3. User Feedback & Insights
* **Feedback 1 (Pacing):** My brother noted that the pacing between shots 4 and 5 felt rushed. The transition from the grandmother's traditional room to Selam's modern laptop scene didn't give the listener enough time to absorb the contrast.
* **Feedback 2 (Narration Tone):** My colleague pointed out that the TTS voice sounded a bit too "news-reader" like. They suggested asking the model for a "calmer, storytelling, nostalgic" tone.
* **Feedback 3 (Music Balance):** The diaspora friend loved the Washint flute but said it overpowered the narration in the middle section (Shot 3 and 4).

## 4. What Changed in the Storyboard
Based on the feedback, I made the following changes to my plan before generating any expensive video:
1. **Added Silence/Breathing Room:** Increased the duration of Shot 4 from 5 seconds to 6 seconds to allow the music to transition smoothly before Selam's narration begins.
2. **Updated the TTS Request:** I will add a style prompt to the Gemini TTS API call: `"Style: Warm, nostalgic, slow-paced storytelling."`
3. **Audio Ducking Planned:** I updated the assembly script requirements to use FFmpeg's `sidechaincompress` filter to automatically lower (duck) the music by -10dB whenever the narration speaks.

> Sections 1–4 above were written before generating anything (radio-cut stage). Everything below was added when
> the storyboard moved to v2.

## 5. Storyboard v2: what changed because of the radio-cut test

| Feedback | Change in `storyboard.json` | Where to check it |
|---|---|---|
| Pacing between the grandmother's world and Selam's felt rushed (feedback 1) | Added **s05**, a 6 s wordless bridge (a thread as the light turns from warm to cool), plus three other wordless shots (s01 opening, s08 hands touching, s10 closing cloth). The old shot 4 (now s06) is 7 s. | `shots[4]`, `reason` fields |
| The TTS voice sounded like a news reader (feedback 2) | `narration.style` = "warm, nostalgic, slow-paced storytelling, like a granddaughter quietly remembering", voice `Sulafat`, sent as Gemini TTS `speech_metadata` (not read aloud) | `narration` block; request shape in `pipeline/providers.py` |
| The flute overpowered the voice in shots 3–4 (feedback 3) | Real sidechain ducking keyed by the voice, tuned to the planned -10 dB: measured **-10.3 dB** under the voice (EXPERIMENTS.md E2), music pre-levelled 7 LU below the voice | `mix` block; `duck_depth_db` in `runs.jsonl` |
| (Brief) 60–90 s, 8–12 shots, English subtitles | 10 shots, 69 s + 4 s end card = 73 s; every narrated shot has an English `subtitle` (the schema requires it) | `python -m pipeline.utils validate` |

## 6. Shot list and reasons

| Shot | Was | Sec | Voice (subtitle) | Why this shot is in the film |
|---|---|---:|---|---|
| s01 | new | 6 | *(no voice)* | Places the story in an Ethiopian highland home and lets the score set a calm mood before any voice; radio-cut listeners asked for more room to breathe. |
| s02 | s1 | 7 | Her hands tell many stories. | Opens on the craft itself: the hands carry the film's central image before we see a face. |
| s03 | s2 | 8 | My grandmother, Emama Emebet, provided for our family with these fingers. | Introduces Emebet by name and ties her craft to how the family survived. |
| s04 | s3 | 8 | Every pattern holds her strength and her hope. | The tibeb pattern is the film's visual motif; it reappears later on Selam's wrist. |
| s05 | new | 6 | *(no voice)* | Wordless bridge between the grandmother's world and Selam's; radio-cut feedback said this transition felt rushed. |
| s06 | s4 | 7 | And I am making my own path. | Introduces the second generation and the modern contrast at the film's midpoint. |
| s07 | s5 | 7 | But her craft and her patience are always with me. | Pays off the tibeb motif: the pattern on Selam's wrist links the two worlds. |
| s08 | new | 6 | *(no voice)* | The two generations touch; a wordless emotional turn so the image carries the moment before the closing line. |
| s09 | s6 | 8 | Our yesterday makes our today beautiful. | Resolution: both generations at rest together in a coffee ceremony, where the closing line lands. |
| s10 | new | 6 | *(no voice)* | Closing image of the finished cloth: the work outlives the moment. The music resolves before the AI end card. |

## 7. Keeping the characters consistent

The first keyframes were generated independently from text, and the grandmother does not look like the same
woman in the old s2 and s6 (FAILURES.md F9). v2 generates a **reference portrait** for each character first
(`outputs/reference/c1_portrait.jpg`, `c2_portrait.jpg`), then a three-view reference sheet conditioned on it.
Every keyframe that features a character sends that portrait to FLUX.2 klein as a reference image, together
with the same written description. Test it with your audience: show s03 and s09 side by side and ask whether
it is the same grandmother (EXPERIMENTS.md E8).

## 8. Second user test: near-final cut

* **What I tested:** the near-final 9:16 cut on a phone, 26 Nov 2026 (`outputs/film_9x16.mp4` from assembly run
  `20261126T145756Z-d1f046`: 6 Wan + 4 Ken Burns shots, ACE-Step `seed_22` score). In the same session: the two
  voices of EXPERIMENTS.md E7 and the two edits of E11.
* **Who:** 1. a software engineer (backend and systems) 2. a QA engineer (test and release) 3. a content creator
  (short-form video).
* **Questions I asked:** What did you feel at the end? Which moment stayed with you? Did anything confuse you?
  Same grandmother in every shot? Could you hear every word over the music?
* **What they said:**

| Question | Software engineer | QA engineer | Content creator |
|---|---|---|---|
| Feeling at the end | Quiet reflection and warmth; the story tied together despite small rough edges | Calm and engaged; clear what the film wanted to say | Uplifted and connected; the ending wrapped up the thought |
| Moment that stayed | The opening shot and the closing line | The middle-to-late stretch, where voice and picture lined up | The hook at the start and the payoff at the end, on a phone |
| Anything confusing? | No; a couple of cuts felt sudden where clip lengths shifted | No; one early frame felt loose against the line after it | No; the middle felt flatter than the start and the end |
| Same grandmother? | Mostly; fine facial detail varied between angles | Close enough; small differences between close and wide shots | Same character in spirit and styling; small variations |
| Every word audible? | Yes | Yes | Yes |

* **What I changed because of it:** nothing in this cut, on purpose. All three understood the message and heard
  every word, so the two fixes from the radio-cut test held: the score now ducks -9.75 dB under the voice (radio-cut
  feedback 3) and two of three preferred the calmer Gemini voice (feedback 2, E7). Their three notes (sudden cuts,
  a flatter middle, small face differences) most likely come from the 5 s Wan clips being slowed up to 1.49× and
  then held (s04 ×1.49, s07 ×1.32) and from generated-frame variation. Fixing them means new GPU clips, which did
  not fit before the deadline, so they are recorded here as the next version's work: longer Wan clips for s04 and
  s07, and a stronger visual beat in the middle (s05–s07).
* **What this says about the first test:** the wordless bridge s05 was added because the radio-cut transition felt
  rushed (feedback 1). Now the content creator found the middle flatter, so that change may have overshot: a
  trade-off to test in the next cut.

## 9. Changes after reviewing the first full render

These came from watching the generated film frame by frame, before the second audience test.

| What I saw | Change in `storyboard.json` | Evidence |
|---|---|---|
| s08 ("two generations touch") showed a stranger instead of Selam | `image_prompt` rewritten as hands only, "no faces visible" (young hand with cream sweater cuff and tibeb bracelet on an old weathered hand); both portraits kept as references for skin tone and clothing | FAILURES.md F20; only s08 regenerated (run `20261126T075355Z-b0df8f`) |
| s07 pays off the tibeb motif on Selam's wrist, so the 9:16 crop must keep her hands and bracelet | `focus` = `[0.5, 0.78]` (lower part of the frame) | `outputs/film_9x16.mp4` at s07 |
| Three ACE-Step scores (seeds 11, 22, 33) | `music.chosen` = `seed_22`, reason in `music.chosen_reason` | EXPERIMENTS.md E10 |
| Wan clips drifted in s02, s03, s06 and s09 (extra arm, face changing, a stranger's hands) | `motion_backend: "kenburns"` with a `motion_note` on those 4 shots; 6 shots keep Wan motion | FAILURES.md F25, EXPERIMENTS.md E12 |
| Assembly warns that the s03 line needs 7.87 s | none: the timeline lengthens s03 by 0.2 s automatically and the film stays 73 s | warning in every assembly |
