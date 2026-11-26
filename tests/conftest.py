"""Point every output path at a temporary folder BEFORE the pipeline modules are imported."""

import os
import shutil
import tempfile
from pathlib import Path

import pytest

_TMP = Path(tempfile.mkdtemp(prefix="heritage-tests-"))
os.environ["OUTPUTS_DIR"] = str(_TMP / "outputs")
os.environ["RUNS_LOG_PATH"] = str(_TMP / "runs.jsonl")
os.environ.setdefault("PIPELINE_RUN_ID", "test-run")
for var in ("GEMINI_API_KEY", "CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_API_TOKEN", "SSL_VERIFY"):
    os.environ.pop(var, None)


@pytest.fixture(autouse=True)
def clean_outputs():
    """Each test starts with empty outputs/ and runs.jsonl."""
    for p in (_TMP / "outputs", _TMP / "runs.jsonl"):
        if p.is_dir():
            shutil.rmtree(p)
        elif p.exists():
            p.unlink()
    (_TMP / "outputs").mkdir()
    yield
