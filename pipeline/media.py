"""FFmpeg and audio helpers shared by the moving-shots, music and assembly stages.

FFmpeg comes from the imageio-ffmpeg wheel (no system install needed on Windows),
or from FFMPEG_BINARY / PATH. Only `ffmpeg` is used, never `ffprobe`, because the
wheel does not ship ffprobe.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import wave
from functools import lru_cache
from pathlib import Path

import numpy as np


class MediaError(RuntimeError):
    pass


@lru_cache(maxsize=1)
def ffmpeg_exe() -> str:
    import os
    env = os.environ.get("FFMPEG_BINARY")
    if env:
        return env
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # noqa: BLE001 - fall back to PATH
        pass
    found = shutil.which("ffmpeg")
    if not found:
        raise MediaError("ffmpeg not found: pip install imageio-ffmpeg, or install ffmpeg and add it to PATH")
    return found


def run_ffmpeg(args: list[str], what: str = "ffmpeg") -> str:
    """Run ffmpeg with `args`; return stderr (where ffmpeg prints measurements). Raise on failure."""
    cmd = [ffmpeg_exe(), "-hide_banner", "-nostdin", "-y", *[str(a) for a in args]]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        tail = "\n".join(proc.stderr.strip().splitlines()[-12:])
        raise MediaError(f"{what} failed (exit {proc.returncode}):\n{tail}")
    return proc.stderr


def duration(path: Path) -> float:
    """Duration in seconds of any audio/video file."""
    path = Path(path)
    if path.suffix.lower() == ".wav":
        try:
            with wave.open(str(path), "rb") as w:
                return w.getnframes() / float(w.getframerate())
        except wave.Error:
            pass
    proc = subprocess.run([ffmpeg_exe(), "-hide_banner", "-i", str(path)], capture_output=True,
                          text=True, encoding="utf-8", errors="replace")
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", proc.stderr)
    if not m:
        raise MediaError(f"could not read duration of {path}")
    h, mnt, s = m.groups()
    return int(h) * 3600 + int(mnt) * 60 + float(s)


def video_size(path: Path) -> tuple[int, int]:
    proc = subprocess.run([ffmpeg_exe(), "-hide_banner", "-i", str(path)], capture_output=True,
                          text=True, encoding="utf-8", errors="replace")
    m = re.search(r"Video:.*?(\d{2,5})x(\d{2,5})", proc.stderr)
    if not m:
        raise MediaError(f"could not read video size of {path}")
    return int(m.group(1)), int(m.group(2))


def _loudnorm_json(stderr: str) -> dict:
    blocks = re.findall(r"\{[^{}]*\"input_i\"[^{}]*\}", stderr, flags=re.S)
    if not blocks:
        raise MediaError("loudnorm produced no measurement")
    return json.loads(blocks[-1])


def measure_loudness(path: Path) -> dict:
    """EBU R128 integrated loudness (LUFS), true peak (dBTP) and loudness range of a file."""
    err = run_ffmpeg(["-i", path, "-af", "loudnorm=I=-14:TP=-1:LRA=11:print_format=json", "-f", "null", "-"],
                     "loudness measurement")
    m = _loudnorm_json(err)
    return {"lufs": float(m["input_i"]), "true_peak_db": float(m["input_tp"]), "lra": float(m["input_lra"])}


def loudnorm_two_pass(src: Path, dst: Path, target_i: float, true_peak: float, lra: float = 11.0,
                      sample_rate: int = 48000, channels: int = 2, codec: str = "pcm_f32le") -> dict:
    """Two-pass EBU R128 normalisation (measure, then apply linear gain). Returns the output measurement."""
    base = f"loudnorm=I={target_i}:TP={true_peak}:LRA={lra}"
    m = _loudnorm_json(run_ffmpeg(["-i", src, "-af", base + ":print_format=json", "-f", "null", "-"],
                                  "loudnorm pass 1"))
    if float(m["input_i"]) < -70:  # silent input: nothing to normalise
        run_ffmpeg(["-i", src, "-ar", sample_rate, "-ac", channels, "-c:a", codec, dst], "copy silent")
        return {"lufs": float("-inf"), "true_peak_db": float("-inf")}
    second = (f"{base}:measured_I={m['input_i']}:measured_TP={m['input_tp']}:measured_LRA={m['input_lra']}"
              f":measured_thresh={m['input_thresh']}:offset={m['target_offset']}:linear=true:print_format=json")
    out = _loudnorm_json(run_ffmpeg(["-i", src, "-af", second, "-ar", sample_rate, "-ac", channels,
                                     "-c:a", codec, dst], "loudnorm pass 2"))
    return {"lufs": float(out["output_i"]), "true_peak_db": float(out["output_tp"]),
            "mode": out.get("normalization_type"), "gain_db": round(float(out["output_i"]) - float(m["input_i"]), 2)}


def encode_aac_guarded(src: Path, dst: Path, target_tp: float, bitrate: str = "256k",
                       max_passes: int = 4) -> dict:
    """Encode to AAC and keep the *encoded* true peak at or below target_tp.

    AAC adds inter-sample overshoot to dense, limited audio (measured +3 dB at 192 kb/s on peaky speech,
    see EXPERIMENTS.md E3), so measure the encoded file and lower the gain until it complies."""
    gain, passes = 0.0, []
    for _ in range(max_passes):
        af = f"volume={gain:.2f}dB" if gain else "anull"
        run_ffmpeg(["-i", src, "-af", af, "-c:a", "aac", "-b:a", bitrate, "-ar", 48000, dst], "aac encode")
        m = measure_loudness(dst)
        passes.append({"gain_db": round(gain, 2), **m})
        if m["true_peak_db"] <= target_tp + 0.05:
            break
        gain -= (m["true_peak_db"] - target_tp) + 0.2
    return {"bitrate": bitrate, "correction_db": round(gain, 2), "passes": passes, **passes[-1]}


def read_audio_mono(path: Path, sample_rate: int = 48000) -> np.ndarray:
    """Decode any audio file (any format, incl. float WAV) to a mono float32 array via ffmpeg."""
    proc = subprocess.run([ffmpeg_exe(), "-hide_banner", "-nostdin", "-v", "error", "-i", str(path), "-ac", "1",
                           "-ar", str(sample_rate), "-f", "f32le", "-"], capture_output=True)
    if proc.returncode != 0:
        raise MediaError(f"could not decode {path}: {proc.stderr.decode(errors='replace')[-300:]}")
    return np.frombuffer(proc.stdout, dtype="<f4")


def to_wav(src: Path, dst: Path, sample_rate: int = 48000, channels: int = 1) -> None:
    run_ffmpeg(["-i", src, "-ar", sample_rate, "-ac", channels, "-c:a", "pcm_s16le", dst], f"convert {Path(src).name}")


# ---------------------------------------------------------------------------
# Plain WAV I/O (16-bit PCM) for analysis and the procedural placeholder score
# ---------------------------------------------------------------------------

def read_wav(path: Path) -> tuple[np.ndarray, int]:
    """Return (samples as float32 array shaped [n, channels] in -1..1, sample_rate)."""
    with wave.open(str(path), "rb") as w:
        if w.getsampwidth() != 2:
            raise MediaError(f"{path} is not 16-bit PCM")
        sr, ch, n = w.getframerate(), w.getnchannels(), w.getnframes()
        data = np.frombuffer(w.readframes(n), dtype="<i2").astype(np.float32) / 32768.0
    return data.reshape(-1, ch), sr


def write_wav(path: Path, samples: np.ndarray, sample_rate: int) -> None:
    samples = np.atleast_2d(samples.T).T if samples.ndim == 1 else samples
    pcm = (np.clip(samples, -1.0, 1.0) * 32767.0).astype("<i2")
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(pcm.shape[1])
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm.tobytes())


def rms_db(x: np.ndarray) -> float:
    return float(20 * np.log10(np.sqrt(np.mean(np.square(x))) + 1e-12))
