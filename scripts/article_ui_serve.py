"""Stub backend for scripts/article_ui_smoke.mjs: fake search/pages/model, port 8199, exits after 120 s."""
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "pipeline"), str(ROOT / "web"), str(ROOT / "tests")]
import check_server  # noqa: E402
from test_article_report import two_claim_extract  # noqa: E402
from test_conversations import Calls, _fakes  # noqa: E402

tmp = Path(tempfile.mkdtemp())
search, getter, complete = _fakes(Calls())
app = check_server.App(search=search, getter=getter, complete=complete, extract=two_claim_extract,
                       jobs_dir=tmp / "jobs", cache_dir=tmp / "pages", sleeper=lambda s: None, rng=lambda: 0)
check_server.serve(app, 8199)
print("stub server on http://127.0.0.1:8199", flush=True)
time.sleep(120)
