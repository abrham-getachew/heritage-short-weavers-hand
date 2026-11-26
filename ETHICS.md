# Consent, labelling and licences

## Consent

| Character | Real person? | Likeness | Voice | Consent record |
|---|---|---|---|---|
| Grandmother Emebet (c1) | **No** (`real_person: false`) | AI-generated, not based on a photo of anyone | Not voiced (the narrator speaks about her) | Not required |
| Granddaughter Selam (c2) | **No** (`real_person: false`) | AI-generated | Narration uses Gemini's prebuilt voice "Sulafat" (or gTTS); no voice cloning | Not required |

> Emebet and Selam are invented names. Their faces are AI-generated from text descriptions (no photos), and the
> narration uses Gemini's stock voice "Sulafat" (no voice cloning). No real person's face, likeness or voice
> appears, so `real_person` is `false` for both and no consent record is needed under the brief's gate. If a real
> person is ever added, set `real_person: true` and `consent_ref` in `storyboard.json` and fill the template below
> **before** generating anything of them; the end card's disclosure line changes automatically.

### Consent record template (for a future real person; not used in this film)
<a id="consent-c1"></a>
- **Person:** … (relationship to me) **Shown/voiced as:** …
- **What they agreed to:** their likeness / their story / the exact narration lines (attach the text)
- **How recorded:** voice note / signed note / message screenshot, stored at … (not in this public repo)
- **Date:** …  **Can withdraw by:** …

## Labelling plan
1. **End card** (4 s, both aspect ratios): "MADE WITH AI", a disclosure about the people shown, and the models
   used. The models are read from the outputs' metadata, so a fallback is credited honestly.
2. **File metadata:** each MP4 carries `comment=Made with AI. …` with the same credits.
3. **Platform labels:** switch on the AI-content disclosure when posting (YouTube "altered or synthetic
   content", TikTok "AI-generated", Meta "AI info").
4. **Provenance:** keep the files as exported. Note that FFmpeg re-encoding does not carry C2PA manifests from
   source images into the video; audio watermarks embedded by a TTS provider (for example SynthID) are not
   deliberately removed.

## Licences of models and outputs
| Component | Used for | Licence / terms (verify before commercial use) |
|---|---|---|
| FLUX.2 [klein] 4B via Cloudflare Workers AI | reference sheets, keyframes | Model weights Apache-2.0 per Black Forest Labs; hosted use under Cloudflare's and BFL's terms |
| FLUX.1 [schnell] via Cloudflare Workers AI | fallback keyframes | Apache-2.0 |
| Wan 2.2 TI2V-5B | moving shots | Apache-2.0 |
| ACE-Step 1.5 | score | Open weights (MIT per the project's model card); the brief notes outputs may be used commercially |
| Gemini 3.8 Flash TTS | narration | Google Gemini API terms; free-tier inputs may be used to improve Google products |
| gTTS (Google Translate TTS) | fallback narration | Unofficial client for a Google service; fine for a personal film, not a licensed TTS product |
| FFmpeg (via imageio-ffmpeg) | editing, mixing | LGPL/GPL build |
| Pillow, numpy, requests, jsonschema | code | permissive (HPND, BSD, Apache-2.0, MIT) |

## Style and identity
Prompts describe qualities (warm golden-hour light, film grain, earthy palette) and never name a living artist.

## Private data sent to free endpoints
The narration text (including the invented name "Emebet") goes to Gemini or Google Translate, and image prompts go
to Cloudflare. No photos, real names, phone numbers or private family details are sent.