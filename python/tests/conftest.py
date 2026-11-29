from __future__ import annotations

import sys
from pathlib import Path

import pytest

# The distribution installs ``aab_*`` from python/src; the two services live in the repo and
# are imported from the source tree, exactly as the worker and API run them.
REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from aab_core import Settings  # noqa: E402
from aab_db import init_db, make_engine  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture()
def settings(tmp_path, monkeypatch) -> Settings:
    monkeypatch.setenv("AAB_HOME", str(tmp_path))
    monkeypatch.setenv("AAB_MEDIA_DIR", str(tmp_path / "media"))
    monkeypatch.setenv("AAB_MODELS_DIR", str(tmp_path / "models"))
    monkeypatch.setenv("AAB_DATABASE_URL", f"sqlite:///{tmp_path / 'test.db'}")
    monkeypatch.setenv("AAB_TTS_PROVIDER", "fake")
    monkeypatch.setenv("AAB_TTS_AUTO_INSTALL", "off")
    # Keep the default suite deterministic: no worker job may reach a developer's local
    # Ollama instance or an admin-configured router.
    monkeypatch.setenv("AAB_LLM_PROVIDER", "none")
    # Cast verification is tested explicitly with a fake chat client.
    monkeypatch.setenv("AAB_LLM_VERIFY_CAST", "off")
    return Settings.load()


@pytest.fixture()
def engine(settings):
    engine = make_engine(settings.database_url)
    init_db(engine)
    return engine


@pytest.fixture()
def sample_path() -> Path:
    return FIXTURES / "sample.txt"
