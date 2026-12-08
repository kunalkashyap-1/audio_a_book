"""Print the OpenAPI schema to stdout — the single source for generated web types.

Uses an in-memory database and the fake provider so exporting never touches real data or
needs model weights::

    .venv/bin/python scripts/export_openapi.py > packages/contracts/openapi.json
"""

from __future__ import annotations

import dataclasses
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from aab_core import Settings  # noqa: E402
from services.api.app import create_app  # noqa: E402


def _strip_binary_format(value):
    """Drop ``format: binary`` markers on ``UploadFile`` fields.

    FastAPI versions disagree on emitting them; the generated TypeScript is ``string``
    either way, so keeping them would make the committed contract depend on whichever
    version CI resolved. Other formats (``date-time`` and friends) are preserved.
    """
    if isinstance(value, dict):
        if value.get("format") == "binary":
            value = {key: item for key, item in value.items() if key != "format"}
        return {key: _strip_binary_format(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_strip_binary_format(item) for item in value]
    return value


def main() -> None:
    base = Settings.load()
    settings = dataclasses.replace(base, tts_provider="fake",
                                   database_url="sqlite://")
    schema = _strip_binary_format(create_app(settings).openapi())
    json.dump(schema, sys.stdout, indent=2, sort_keys=True)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
