"""Tests for the contract, caching, logging, model calls (mocked), timeline, subtitles and assembly.

Run from the repo root:  python -m pytest -q
No network and no API keys are needed: every remote call goes through a fake session.
"""

from __future__ import annotations

import base64
import copy
import io
import json
import math
import wave
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from pipeline import (assemble, kaggle, keyframes, media, moving_shots, music, narration, providers, reference,
                      report, utils)

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def sb() -> dict:
    """The project's storyboard without per-shot motion overrides. Those are this film's editing choices
    (FAILURES.md F25); the tests exercise the pipeline, so every shot starts on the film-wide backend."""
    data = json.loads((ROOT / "storyboard.json").read_text(encoding="utf-8"))
    for shot in data["shots"]:
        shot.pop("motion_backend", None)
        shot.pop("motion_note", None)
    return data


def runs() -> list[dict]:
    return utils.read_runs()


# --- fakes -------------------------------------------------------------------

def jpeg_b64(w=64, h=64, color=(180, 120, 60)) -> str:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, "JPEG")
    return base64.b64encode(buf.getvalue()).decode()


def wav_bytes(seconds=1.0, sr=24000, freq=220.0) -> bytes:
    t = np.arange(int(seconds * sr)) / sr
    pcm = (0.3 * np.sin(2 * np.pi * freq * t) * 32767).astype("<i2").tobytes()
    return providers.pcm_to_wav(pcm, sr)


class FakeResponse:
    def __init__(self, status=200, body=None, text=""):
        self.status_code, self._body = status, body
        self.text = text or json.dumps(body or {})
        self.headers = {"Content-Type": "application/json"}
        self.content = self.text.encode()

    def json(self):
        if self._body is None:
            raise ValueError
        return self._body


class FakeSession:
    def __init__(self, responder):
        self.responder, self.calls = responder, []

    def post(self, url, **kw):
        self.calls.append((url, kw))
        return self.responder(url, kw)


def ok_image(url, kw):
    return FakeResponse(200, {"success": True, "result": {"image": jpeg_b64()}})


@pytest.fixture
def cf_env(monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acct-1234567890")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "token-abcdefghijk")


# --- contract ----------------------------------------------------------------

def test_storyboard_is_valid_and_in_runtime(sb):
    utils.load_storyboard()                 # the real file, overrides included
    utils.validate_storyboard(sb)
    assert 60 <= utils.film_runtime(sb) <= 90
    assert 8 <= len(sb["shots"]) <= 12
    assert all(len(s["reason"]) >= 10 for s in sb["shots"])


@pytest.mark.parametrize("mutate, expected", [
    (lambda s: s["shots"].__delitem__(slice(3, 10)), "should be non-empty|too short|fewer than 8|is too short"),
    (lambda s: [x.update(duration=3) for x in s["shots"]], "runtime"),
    (lambda s: s["shots"][1].pop("subtitle"), "'subtitle' is a required property"),
    (lambda s: s["shots"][1]["characters"].append("c9"), "unknown character"),
    (lambda s: s["characters"][0].update(real_person=True), "'consent_ref' is a required property"),
    (lambda s: s["shots"][2].update(id="../x"), "does not match"),
    (lambda s: s["shots"][3].update(id="s01"), "duplicate shot id"),
    (lambda s: s["shots"][0].update(narraton="typo"), "Additional properties"),
])
def test_contract_violations_are_reported(sb, mutate, expected):
    import re
    mutate(sb)
    with pytest.raises(utils.StoryboardError) as exc:
        utils.validate_storyboard(sb)
    assert re.search(expected, str(exc.value)), str(exc.value)


# --- cache + logging -----------------------------------------------------------

def test_cache_detects_changed_inputs_and_edited_outputs(tmp_path):
    out = tmp_path / "x.jpg"
    out.write_bytes(b"abc")
    utils.write_meta(out, {"prompt": "a"})
    assert utils.is_fresh(out, {"prompt": "a"})
    assert not utils.is_fresh(out, {"prompt": "b"})
    out.write_bytes(b"edited")
    assert not utils.is_fresh(out, {"prompt": "a"})


def test_log_redacts_secrets_and_account_id(monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acct-1234567890")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "token-abcdefghijk")
    utils.log_run(stage="t", provider="p", model="m", parameters={"api_token": "x", "text": "ታሪክ"},
                  latency_s=0.1234, error="https://api/accounts/acct-1234567890/ai rejected token-abcdefghijk")
    line = utils.RUNS_LOG_PATH.read_text(encoding="utf-8")
    assert "acct-1234567890" not in line and "token-abcdefghijk" not in line
    assert "ታሪክ" in line and json.loads(line)["latency_s"] == 0.123


# --- reference + keyframes (Cloudflare mocked) -----------------------------------

def test_reference_then_keyframes_send_seed_size_and_references(sb, cf_env):
    session = FakeSession(ok_image)
    rep = reference.run(sb, session=session, sleep=lambda s: None)
    assert rep.ok and len(rep.generated) == 4                       # portrait + sheet for 2 characters
    session.calls.clear()
    rep = keyframes.run(sb, shots=["s09"], session=session, sleep=lambda s: None)
    assert rep.generated == ["s09"]
    url, kw = session.calls[0]
    assert url.endswith("@cf/black-forest-labs/flux-2-klein-4b")
    files = kw["files"]
    assert files["seed"][1] == str(keyframes.shot_seed(sb, sb["shots"][8]))
    assert files["width"][1] == "1536" and "input_image_0" in files and "input_image_1" in files
    assert "reference image 1" in files["prompt"][1]
    line = [r for r in runs() if r["stage"] == "keyframes"][-1]
    assert line["seed"] == keyframes.shot_seed(sb, sb["shots"][8]) and line["status"] == "success"
    assert line["cost_usd"] > 0


def test_keyframes_cache_regenerates_only_changed_shot(sb, cf_env):
    session = FakeSession(ok_image)
    reference.run(sb, session=session)
    keyframes.run(sb, session=session)
    n = len(session.calls)
    assert keyframes.run(sb, session=session).cached and len(session.calls) == n   # nothing changed
    sb["shots"][3]["image_prompt"] += " Morning light."
    rep = keyframes.run(sb, session=session)
    assert rep.generated == ["s04"] and len(session.calls) == n + 1


def test_klein_failure_falls_back_to_schnell_without_seed(sb, cf_env):
    def responder(url, kw):
        if "klein" in url:
            return FakeResponse(400, None, '{"errors":[{"message":"bad input"}]}')
        return ok_image(url, kw)
    session = FakeSession(responder)
    rep = keyframes.run(sb, shots=["s01"], session=session, sleep=lambda s: None)
    assert rep.fallback == ["s01"]
    schnell_call = session.calls[-1][1]
    assert schnell_call["json"].keys() == {"prompt", "steps"}          # schnell rejects seed (FAILURES.md F3)
    lines = [r for r in runs() if r["stage"] == "keyframes"]
    assert [r["status"] for r in lines] == ["error", "success"]
    assert lines[-1]["seed"] is None and utils.read_meta(keyframes.keyframe_path("s01"))["fallback"] is True


def test_retries_503_then_succeeds(sb, cf_env):
    replies = iter([FakeResponse(503, None, "busy"), FakeResponse(503, None, "busy"), ok_image(None, None)])
    session = FakeSession(lambda url, kw: next(replies))
    keyframes.run(sb, shots=["s01"], session=session, sleep=lambda s: None)
    assert [r["status"] for r in runs()] == ["error", "error", "success"]
    assert [r.get("attempt") for r in runs()] == [1, 2, 3]


# --- narration (Gemini mocked) ------------------------------------------------------

def gemini_ok(url, kw):
    audio = base64.b64encode(wav_bytes(1.5)).decode()
    return FakeResponse(200, {"steps": [{"type": "user_input"},
                                        {"type": "model_output", "content": [{"type": "audio", "data": audio}]}]})


def test_narration_gemini_request_shape_and_walkthrough_rerun(sb, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "gem-key-123456789")
    session = FakeSession(gemini_ok)
    rep = narration.run(sb, session=session)
    assert len(rep.generated) == 6 and rep.ok
    body = session.calls[0][1]["json"]
    assert body["model"] == "gemini-3.8-flash-tts"
    assert body["input"][0]["content"][0]["annotations"][0]["style"].startswith("warm")
    assert session.calls[0][1]["headers"]["x-goog-api-key"] == "gem-key-123456789"
    assert abs(media.duration(narration.narration_path("s02")) - 1.5) < 0.05
    # The live demo: change one line, re-run, exactly one new call.
    sb["shots"][2]["narration"] = "ሴት አያቴ እማማ እመቤት።"
    rep = narration.run(sb, session=session)
    assert rep.generated == ["s03"] and len(rep.cached) == 5 and len(session.calls) == 7


def test_narration_falls_back_to_gtts_when_gemini_forbidden(sb, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "gem-key-123456789")
    session = FakeSession(lambda url, kw: FakeResponse(403, None, "PERMISSION_DENIED"))

    def fake_gtts(text, lang, out_wav, shot_id):
        out_wav.parent.mkdir(parents=True, exist_ok=True)
        out_wav.write_bytes(wav_bytes(1.0))
        utils.log_run(stage="narration", provider="google-translate", model="gtts", shot_id=shot_id,
                      parameters={"lang": lang}, latency_s=0.1, cost_usd=0.0)
        return 0.1
    monkeypatch.setattr(narration, "gtts_to_wav", fake_gtts)
    rep = narration.run(sb, shots=["s02"], session=session, sleep=lambda s: None)
    assert rep.fallback == ["s02"]
    assert [r["model"] for r in runs()] == ["gemini-3.8-flash-tts", "gtts"]      # 403 is not retried


# --- timeline + subtitles --------------------------------------------------------------

def test_timeline_is_frame_exact_and_snaps_without_drift(sb):
    tl, warns = assemble.build_timeline(sb["shots"], {}, default_offset=0.6, bpm=72, snap=True)
    beat = 60 / 72
    assert all(t["frames"] == t["end_f"] - t["start_f"] for t in tl)
    ideal = np.cumsum([s["duration"] for s in sb["shots"]])
    for t, e in zip(tl, ideal):
        assert abs(t["end"] - e) <= beat / 2 + 1 / 24             # each cut within half a beat of plan
        assert abs(t["end"] / beat - round(t["end"] / beat)) * beat <= 1 / 24
    assert not warns


def test_timeline_lengthens_shot_when_voice_would_be_cut(sb):
    tl, warns = assemble.build_timeline(sb["shots"], {"s02": 9.0}, default_offset=0.6)
    s02 = tl[1]
    assert s02["end"] - s02["start"] >= 0.6 + 9.0 + assemble.NARRATION_TAIL_S - 1e-6
    assert warns and "s02" in warns[0]
    assert tl[-1]["end"] > sum(s["duration"] for s in sb["shots"])   # later shots pushed back, not squeezed


def test_subtitle_cues_respect_line_limits_and_cover_time():
    text = "My grandmother, Emama Emebet, provided for our family with these fingers."
    cues = assemble.subtitle_cues(text, 10.0, 16.0, max_chars=26)
    assert all(len(c[2]) <= 2 and all(len(line) <= 26 for line in c[2]) for c in cues)
    assert math.isclose(cues[0][0], 10.0) and math.isclose(cues[-1][1], 16.0)
    srt = Path(utils.OUTPUTS_DIR / "t.srt")
    assemble.write_srt(srt, cues)
    assert "00:00:10,000 --> " in srt.read_text(encoding="utf-8")


def test_fit_filter_crops_square_and_blur_fills_wide_to_vertical():
    assert assemble.fit_filter(1080, 1080, 1080, 1920, (0.5, 0.5))[1] == "crop"
    assert assemble.fit_filter(1280, 704, 1080, 1920, (0.5, 0.5))[1] == "blur-fill"


# --- end to end (local stages only) ----------------------------------------------------

def make_assets(sb):
    """Keyframes and narration as if generated, with correct cache metadata."""
    utils.REFERENCE_DIR.mkdir(parents=True, exist_ok=True)
    for c in sb["characters"]:
        for path, fn in ((reference.portrait_path(c["id"]), reference.portrait_inputs),
                         (reference.sheet_path(c["id"]), reference.sheet_inputs)):
            Image.new("RGB", (64, 64), (90, 60, 40)).save(path)
            utils.write_meta(path, fn(sb, c), model_used="test")
    utils.KEYFRAMES_DIR.mkdir(parents=True, exist_ok=True)
    for i, s in enumerate(sb["shots"]):
        img = Image.new("RGB", (512, 512), (40 + 20 * i, 90, 140 - 10 * i))
        img.save(keyframes.keyframe_path(s["id"]), quality=90)
        utils.write_meta(keyframes.keyframe_path(s["id"]), keyframes.shot_inputs(sb, s),
                         model_used="@cf/black-forest-labs/flux-2-klein-4b")
    for s in sb["shots"]:
        if s["narration"].strip():
            p = narration.narration_path(s["id"])
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(wav_bytes(2.0, freq=300))
            utils.write_meta(p, narration.shot_inputs(sb, s), model_used="gemini-3.8-flash-tts")


def test_end_to_end_offline_render_meets_the_brief(sb):
    make_assets(sb)
    assert moving_shots.run(sb).ok and music.run(sb).ok
    rep = assemble.run(sb, aspects=["16x9"], preview=True)
    assert rep.ok, rep.failed
    film = utils.OUTPUTS_DIR / "film_16x9_preview.mp4"
    assert media.video_size(film) == (960, 540)
    assert 60 <= media.duration(film) <= 90
    planned = json.loads((utils.OUTPUTS_DIR / "assembly_report.json").read_text(encoding="utf-8"))["film_s"]
    assert abs(media.duration(film) - planned) < 0.07          # audio no longer ends early (FAILURES.md F27)
    assert abs(media.duration(utils.WORK_DIR / "assemble" / "audio" / "mix.wav") - planned) < 0.01
    line = [r for r in runs() if r["stage"] == "assemble"][-1]
    assert abs(line["lufs"] - sb["mix"]["target_lufs"]) < 1.0
    assert line["true_peak_db"] <= sb["mix"]["true_peak_db"] + 0.2
    assert line["duck_depth_db"] < -5                                  # score really ducks under the voice
    srt = (utils.OUTPUTS_DIR / "subtitles_en.srt").read_text(encoding="utf-8")
    assert srt.count("-->") >= 6 and "Her hands tell many stories." in srt


def test_kaggle_pack_import_roundtrip_and_staleness(sb, tmp_path):
    make_assets(sb)
    bundle, manifest = kaggle.pack(sb, out=tmp_path / "bundle.zip")
    assert len(manifest["wan_jobs"]) == 10 and manifest["music_job"]["seeds"] == [11, 22, 33]
    # Fake notebook output for s02: a clip + the log line echoing the manifest inputs.
    out = tmp_path / "wan_out"
    (out / "clips").mkdir(parents=True)
    kb, _ = moving_shots.ensure_kenburns(sb, sb["shots"][1])
    (out / "clips" / "s02.mp4").write_bytes(kb.read_bytes())
    job = next(j for j in manifest["wan_jobs"] if j["shot_id"] == "s02")
    (out / "wan_runs.jsonl").write_text(json.dumps({
        "run_id": "kaggle-x", "timestamp": "t", "stage": "moving_shots", "shot_id": "s02", "status": "success",
        "model": job["inputs"]["model"], "seed": job["inputs"]["seed"], "gpu": "Tesla T4", "latency_s": 412.0,
        "inputs": job["inputs"]}) + "\n", encoding="utf-8")
    summary = kaggle.import_results(sb, out)
    assert summary["wan_imported"] == ["s02"] and summary["log_lines"] == 1
    assert moving_shots.best_clip(sb, sb["shots"][1])[1] == "wan"
    sb2 = copy.deepcopy(sb)
    sb2["shots"][1]["motion_prompt"] = "static camera"
    assert moving_shots.best_clip(sb2, sb2["shots"][1])[1] != "wan"   # edited shot falls back until re-run
    assert "Tesla T4" in json.dumps(runs()) and "GPU min" in report.markdown(runs())


def test_placeholder_music_is_deterministic(sb):
    a = music.synth_placeholder(72, 5.0, 11)
    b = music.synth_placeholder(72, 5.0, 11)
    assert np.array_equal(a, b) and a.shape[1] == 2 and np.max(np.abs(a)) <= 0.5 + 1e-6


def test_aac_true_peak_guard_corrects_encoder_overshoot(tmp_path):
    """Dense, limited audio overshoots in AAC; the guard must bring the encoded peak under the ceiling."""
    rng = np.random.default_rng(0)
    x = np.clip(rng.normal(0, 0.35, 48000 * 6), -0.89, 0.89).astype(np.float32)   # hard-limited at -1 dBFS
    src = tmp_path / "dense.wav"
    media.write_wav(src, np.stack([x, x], axis=1), 48000)
    info = media.encode_aac_guarded(src, tmp_path / "dense.m4a", target_tp=-1.0, bitrate="96k")
    assert info["true_peak_db"] <= -0.95
    assert info["passes"][0]["true_peak_db"] > -1.0 or info["correction_db"] == 0.0


def test_manual_wan_clip_import_checks_length_and_logs_honestly(sb, tmp_path):
    make_assets(sb)
    good = tmp_path / "s02.mp4"
    media.run_ffmpeg(["-f", "lavfi", "-i", "testsrc=size=608x608:rate=24", "-frames:v", 121, "-pix_fmt", "yuv420p", good])
    kaggle.import_wan_clip(sb, good, shot_id="s02", seconds=760, estimated=True, where="Kaggle Tesla T4 x2")
    assert moving_shots.best_clip(sb, sb["shots"][1])[1] == "wan"
    line = runs()[-1]
    assert line["latency_source"].startswith("estimated") and line["seed"] == moving_shots.wan_inputs(sb, sb["shots"][1])["seed"]
    short = tmp_path / "short.mp4"
    media.run_ffmpeg(["-f", "lavfi", "-i", "testsrc=size=608x608:rate=24", "-frames:v", 48, "-pix_fmt", "yuv420p", short])
    with pytest.raises(SystemExit):
        kaggle.import_wan_clip(sb, short, shot_id="s03", seconds=760, estimated=True, where="x")


def test_kaggle_import_refuses_missing_or_foreign_paths(sb, tmp_path):
    with pytest.raises(kaggle.KaggleImportError, match="does not exist"):
        kaggle.import_results(sb, tmp_path / "wan_out.zip")
    other = tmp_path / "not_kaggle"
    other.mkdir()
    (other / "readme.txt").write_text("hello")
    with pytest.raises(kaggle.KaggleImportError, match="wan_runs.jsonl"):
        kaggle.import_results(sb, other)


def test_per_shot_kenburns_override_beats_a_fresh_wan_clip(sb, tmp_path):
    make_assets(sb)
    shot = sb["shots"][1]
    kb, _ = moving_shots.ensure_kenburns(sb, shot)
    wan = moving_shots.wan_path(shot["id"])
    wan.parent.mkdir(parents=True, exist_ok=True)
    wan.write_bytes(kb.read_bytes())
    utils.write_meta(wan, moving_shots.wan_inputs(sb, shot))
    assert moving_shots.best_clip(sb, shot)[1] == "wan"
    sb2 = copy.deepcopy(sb)
    sb2["shots"][1]["motion_backend"] = "kenburns"
    sb2["shots"][1]["motion_note"] = "Wan clip added an extra arm in the last second."
    utils.validate_storyboard(sb2)
    assert moving_shots.best_clip(sb2, sb2["shots"][1])[1] == "kenburns"
    _, manifest = kaggle.pack(sb2, all_shots=True, out=tmp_path / "b.zip")
    assert "s02" not in [j["shot_id"] for j in manifest["wan_jobs"]]
    report = moving_shots.run(sb2)
    assert "s02" not in report.fallback and any("by choice" in n and "s02" in n for n in report.notes)
    sb3 = copy.deepcopy(sb2)
    del sb3["shots"][1]["motion_note"]
    with pytest.raises(utils.StoryboardError, match="motion_note"):
        utils.validate_storyboard(sb3)


def test_snap_ab_experiment_renders_both_versions_and_restores_the_report(sb, tmp_path):
    from pipeline import experiments
    make_assets(sb)
    assert moving_shots.run(sb).ok and music.run(sb).ok
    report_path = utils.OUTPUTS_DIR / "assembly_report.json"
    report_path.write_text('{"keep": true}', encoding="utf-8")
    rows = experiments.snap_ab(sb, tmp_path)
    assert [r["version"] for r in rows] == ["A", "B"] and rows[0]["cuts_s"] != rows[1]["cuts_s"]
    assert all((tmp_path / f"e11_{v}_9x16_preview.mp4").exists() for v in "AB")
    assert json.loads(report_path.read_text(encoding="utf-8")) == {"keep": True}
    assert sb["output"]["snap_cuts_to_beat"] is True                  # the storyboard itself is untouched
