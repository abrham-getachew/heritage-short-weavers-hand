"""Shared utilities: paths, storyboard validation, input-hash caching, runs.jsonl logging, prices.

CLI (from the repo root):
    python -m pipeline.utils validate      # validate storyboard.json, exit 1 on failure
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable

# ---------------------------------------------------------------------------
# Paths (anchored to the repo root so every stage works from any directory)
# ---------------------------------------------------------------------------

ROOT_DIR = Path(__file__).resolve().parent.parent


def _env_path(var: str, default: Path) -> Path:
    value = os.environ.get(var)
    return Path(value).expanduser().resolve() if value else default


STORYBOARD_PATH = _env_path("STORYBOARD_PATH", ROOT_DIR / "storyboard.json")
SCHEMA_PATH = ROOT_DIR / "schema" / "storyboard_schema.json"
OUTPUTS_DIR = _env_path("OUTPUTS_DIR", ROOT_DIR / "outputs")
REFERENCE_DIR = OUTPUTS_DIR / "reference"
KEYFRAMES_DIR = OUTPUTS_DIR / "keyframes"
NARRATION_DIR = OUTPUTS_DIR / "narration"
CLIPS_DIR = OUTPUTS_DIR / "clips"
MUSIC_DIR = OUTPUTS_DIR / "music"
WORK_DIR = OUTPUTS_DIR / "_work"          # temporary render files (git-ignored)
RUNS_LOG_PATH = _env_path("RUNS_LOG_PATH", ROOT_DIR / "runs.jsonl")
ENV_PATH = ROOT_DIR / ".env"

FPS = 24
MIN_FILM_S, MAX_FILM_S = 60.0, 90.0


# ---------------------------------------------------------------------------
# Environment / secrets / TLS
# ---------------------------------------------------------------------------

def load_env(path: Path | None = None) -> None:
    """Load .env into os.environ without overriding variables that are already set."""
    path = path or ENV_PATH
    if not path.exists():
        return
    try:
        from dotenv import load_dotenv
    except ImportError:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, _, value = line.partition("=")
                os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))
    else:
        load_dotenv(path, override=False)


class MissingCredentials(RuntimeError):
    pass


def require_env(*names: str) -> dict[str, str]:
    """Return the named env vars. Called only when a stage really has to call an API,
    so a clean clone with committed outputs re-assembles without any keys."""
    missing = [n for n in names if not os.environ.get(n)]
    if missing:
        raise MissingCredentials(f"missing environment variable(s): {', '.join(missing)} "
                                 f"(copy .env.example to .env and fill it in)")
    return {n: os.environ[n] for n in names}


_insecure_warned = False


def requests_verify() -> bool | str:
    """Value for `verify=` on every requests call, from SSL_VERIFY in .env:
    true (default) | /path/to/corporate-ca.pem (preferred behind a proxy) | false (last resort)."""
    global _insecure_warned
    raw = os.environ.get("SSL_VERIFY", "true").strip()
    if raw.lower() in {"", "1", "true", "yes"}:
        return True
    if raw.lower() in {"0", "false", "no"}:
        if not _insecure_warned:
            import urllib3
            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
            print("[pipeline] WARNING: SSL_VERIFY=false, TLS certificates are NOT verified.", file=sys.stderr)
            _insecure_warned = True
        return False
    bundle = Path(raw).expanduser()
    if not bundle.exists():
        raise SystemExit(f"SSL_VERIFY points to a CA bundle that does not exist: {bundle}")
    return str(bundle)


# ---------------------------------------------------------------------------
# Storyboard loading + validation
# ---------------------------------------------------------------------------

class StoryboardError(ValueError):
    """storyboard.json is missing, unparsable or violates the contract."""


def _format_error_path(path: Iterable[Any], data: Any) -> str:
    parts = list(path)
    if not parts:
        return "<root>"
    out, node = "", data
    for i, part in enumerate(parts):
        if isinstance(part, int):
            out += f"[{part}]"
            try:
                node = node[part]
            except (IndexError, KeyError, TypeError):
                node = None
            if i == 1 and parts[0] in ("shots", "characters") and isinstance(node, dict) and isinstance(node.get("id"), str):
                out += f" (id={node['id']})"
        else:
            out += f".{part}" if out else str(part)
            node = node.get(part) if isinstance(node, dict) else None
    return out


def film_runtime(storyboard: dict) -> float:
    return sum(float(s["duration"]) for s in storyboard["shots"]) + float(storyboard["output"]["end_card_s"])


def validate_storyboard(data: Any, schema_path: Path | None = None) -> None:
    """Raise StoryboardError listing every problem at once."""
    from jsonschema import Draft202012Validator

    schema = json.loads((schema_path or SCHEMA_PATH).read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    problems = [
        f"{_format_error_path(e.absolute_path, data)}: {e.message}"
        for e in sorted(Draft202012Validator(schema).iter_errors(data),
                        key=lambda e: [str(p) for p in e.absolute_path])
    ]
    if problems:  # semantic checks assume the shape is right
        raise StoryboardError("storyboard failed validation:\n  - " + "\n  - ".join(problems))

    shot_ids = [s["id"] for s in data["shots"]]
    char_ids = [c["id"] for c in data["characters"]]
    for label, ids in (("shot", shot_ids), ("character", char_ids)):
        dupes = sorted({i for i in ids if ids.count(i) > 1})
        if dupes:
            problems.append(f"duplicate {label} id(s): {', '.join(dupes)}")
    for s in data["shots"]:
        unknown = [c for c in s.get("characters", []) if c not in char_ids]
        if unknown:
            problems.append(f"shots ({s['id']}).characters: unknown character id(s) {unknown}")
    runtime = film_runtime(data)
    if not MIN_FILM_S <= runtime <= MAX_FILM_S:
        problems.append(f"film runtime is {runtime:g}s (shots + end card); the brief requires "
                        f"{MIN_FILM_S:g}-{MAX_FILM_S:g}s")
    if problems:
        raise StoryboardError("storyboard failed validation:\n  - " + "\n  - ".join(problems))


def load_storyboard(path: Path | None = None, schema_path: Path | None = None) -> dict:
    """Read and validate the storyboard. Every stage calls this first."""
    path = path or STORYBOARD_PATH
    if not path.exists():
        raise StoryboardError(f"storyboard not found: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise StoryboardError(f"{path.name} is not valid JSON (line {exc.lineno}, col {exc.colno}): {exc.msg}") from exc
    validate_storyboard(data, schema_path)
    return data


def select_shots(storyboard: dict, ids: list[str] | None) -> list[dict]:
    shots = storyboard["shots"]
    if not ids:
        return shots
    known = {s["id"] for s in shots}
    unknown = [i for i in ids if i not in known]
    if unknown:
        raise StoryboardError(f"unknown shot id(s): {', '.join(unknown)}")
    return [s for s in shots if s["id"] in set(ids)]


def characters_by_id(storyboard: dict) -> dict[str, dict]:
    return {c["id"]: c for c in storyboard["characters"]}


def derive_seed(base_seed: int, key: str) -> int:
    """Deterministic seed in [1, 2**31 - 1] from a base seed and a key such as a shot id."""
    digest = hashlib.sha256(f"{base_seed}:{key}".encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big") % (2**31 - 1) + 1


# ---------------------------------------------------------------------------
# Input-hash caching: <output>.meta.json sits next to every generated file
# ---------------------------------------------------------------------------

def inputs_hash(inputs: dict[str, Any]) -> str:
    """Stable hash of everything that determines an output (prompt, model, params, upstream file hashes)."""
    canonical = json.dumps(inputs, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def meta_path(output: Path) -> Path:
    return output.with_name(output.stem + ".meta.json")


def read_meta(output: Path) -> dict | None:
    mp = meta_path(output)
    if not mp.exists():
        return None
    try:
        return json.loads(mp.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None


def is_fresh(output: Path, inputs: dict[str, Any]) -> bool:
    """True if `output` exists, was produced from exactly these inputs, and has not been edited since."""
    meta = read_meta(output)
    return bool(
        output.exists() and meta
        and meta.get("inputs_hash") == inputs_hash(inputs)
        and meta.get("output_sha256") == file_sha256(output)
    )


def write_meta(output: Path, inputs: dict[str, Any], **info: Any) -> dict:
    meta = {
        "inputs_hash": inputs_hash(inputs),
        "inputs": inputs,
        "output_sha256": file_sha256(output),
        "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "run_id": RUN_ID,
        **info,
    }
    meta_path(output).write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return meta


def atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    tmp.write_bytes(data)
    tmp.replace(path)


# ---------------------------------------------------------------------------
# Stage reports (what each stage did this run; printed by run.py)
# ---------------------------------------------------------------------------

from dataclasses import dataclass, field  # noqa: E402


@dataclass
class StageReport:
    stage: str
    generated: list[str] = field(default_factory=list)   # new model/local outputs this run
    cached: list[str] = field(default_factory=list)      # inputs unchanged, nothing to do
    fallback: list[str] = field(default_factory=list)    # produced by a fallback model/backend
    failed: dict[str, str] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.failed

    def summary(self) -> str:
        parts = [f"{len(self.generated)} generated", f"{len(self.cached)} cached"]
        if self.fallback:
            parts.append(f"{len(self.fallback)} via fallback ({', '.join(self.fallback)})")
        if self.failed:
            parts.append(f"{len(self.failed)} FAILED ({', '.join(self.failed)})")
        return f"{self.stage:<13} " + ", ".join(parts)


# ---------------------------------------------------------------------------
# runs.jsonl logging
# ---------------------------------------------------------------------------

# One id per pipeline invocation; run.py runs every stage in-process so they share it.
RUN_ID = os.environ.get("PIPELINE_RUN_ID") or (
    datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:6]
)

_SECRET_KEY = re.compile(
    r"(^|_)(api_?key|key|token|secret|password|authorization|bearer|account_?id)$", re.IGNORECASE)
_REDACTED = "***REDACTED***"


def _secret_values() -> list[str]:
    return [v for k, v in os.environ.items() if _SECRET_KEY.search(k) and v and len(v) >= 8]


def _redact(obj: Any, secrets: list[str]) -> Any:
    if isinstance(obj, dict):
        return {k: (_REDACTED if isinstance(k, str) and _SECRET_KEY.search(k) else _redact(v, secrets))
                for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_redact(v, secrets) for v in obj]
    if isinstance(obj, str):
        for s in secrets:
            obj = obj.replace(s, _REDACTED)
        return obj
    if isinstance(obj, Path):
        return rel(obj)
    return obj


def rel(path: Path | str) -> str:
    p = Path(path)
    try:
        return p.resolve().relative_to(ROOT_DIR).as_posix()
    except ValueError:
        return p.as_posix()


@lru_cache(maxsize=1)
def code_version() -> str | None:
    try:
        sha = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT_DIR,
                             capture_output=True, text=True, timeout=3, check=True).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=ROOT_DIR,
                               capture_output=True, text=True, timeout=3).stdout.strip()
        return f"{sha}+dirty" if dirty else sha
    except (OSError, subprocess.SubprocessError):
        return None


class Stopwatch:
    """Latency of one call (perf_counter is monotonic, unlike time.time())."""

    def __init__(self) -> None:
        self.elapsed = 0.0
        self._t0 = 0.0

    def __enter__(self) -> "Stopwatch":
        self._t0 = time.perf_counter()
        return self

    def __exit__(self, *exc: object) -> bool:
        self.elapsed = time.perf_counter() - self._t0
        return False


def log_run(
    *,
    stage: str,
    provider: str,
    model: str,
    parameters: dict[str, Any],
    latency_s: float,
    status: str = "success",
    seed: int | None = None,
    cost_usd: float | None = None,
    cost_basis: str | None = None,
    shot_id: str | None = None,
    output_path: Path | None = None,
    error: str | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Append one JSON line for a model call (or a measured local step) to runs.jsonl.

    Failures are logged too (status="error"): FAILURES.md and COSTS.md are written from this file.
    `seed` must be the seed actually sent to the model, or None if the model takes no seed.
    """
    if status not in {"success", "error"}:
        raise ValueError("status must be 'success' or 'error'")
    secrets = _secret_values()
    record: dict[str, Any] = {
        "run_id": RUN_ID,
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "stage": stage,
        "shot_id": shot_id,
        "provider": provider,
        "model": model,
        "parameters": _redact(parameters, secrets),
        "seed": seed,
        "latency_s": round(float(latency_s), 3),
        "cost_usd": None if cost_usd is None else round(float(cost_usd), 7),
        "cost_basis": cost_basis,
        "status": status,
        "output_path": rel(output_path) if output_path else None,
        "output_sha256": file_sha256(output_path) if output_path and Path(output_path).exists() else None,
        "error": _redact(error[:600], secrets) if error else None,
        "code_version": code_version(),
    }
    if extra:
        record.update(_redact(extra, secrets))
    RUNS_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(RUNS_LOG_PATH, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def read_runs(path: Path | None = None) -> list[dict[str, Any]]:
    path = path or RUNS_LOG_PATH
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    return rows


# ---------------------------------------------------------------------------
# List prices (USD) for cost_usd. Free tiers can make the billed amount $0;
# we log list price so COSTS.md shows what the film would cost at scale.
# ---------------------------------------------------------------------------
# Cloudflare Workers AI: https://developers.cloudflare.com/workers-ai/platform/pricing/ (checked 2026-11-25)
PRICES: dict[str, dict[str, Any]] = {
    "@cf/black-forest-labs/flux-1-schnell": {"per_512_tile": 0.0000528, "per_step": 0.0001056},
    "@cf/black-forest-labs/flux-2-klein-4b": {"per_input_512_tile": 0.000059, "per_output_512_tile": 0.000287},
    # Gemini 3.8 Flash TTS is on the free tier for this project; no list price recorded here.
    "gemini-tts": {"per_call": None, "basis": "Gemini API free tier (list price: see ai.google.dev/pricing)"},
    "gtts": {"per_call": 0.0, "basis": "unofficial Google Translate TTS endpoint, no charge"},
    # Kaggle T4 time is free; list-price equivalent uses an on-demand cloud T4 rate (assumption, see COSTS.md).
    "t4_gpu_hour": {"usd": 0.35, "basis": "assumed on-demand cloud NVIDIA T4 rate, USD per GPU-hour"},
}


def tiles_512(width: int, height: int) -> int:
    return -(-width // 512) * -(-height // 512)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m pipeline.utils")
    parser.add_argument("cmd", nargs="?", default="validate", choices=["validate"])
    parser.add_argument("--storyboard", type=Path)
    args = parser.parse_args(argv)
    try:
        sb = load_storyboard(args.storyboard)
    except StoryboardError as exc:
        print(f"INVALID: {exc}", file=sys.stderr)
        return 1
    print(f"OK: {len(sb['shots'])} shots, {film_runtime(sb):g}s film incl. end card ({sb['story']['title']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
