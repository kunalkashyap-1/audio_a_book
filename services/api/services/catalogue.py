"""Catalogue search: unified public search across enabled connectors."""

from __future__ import annotations

from sqlalchemy import Engine

import aab_catalogue
import aab_db as db
from aab_core import AabError


def search(engine: Engine, query: str, limit: int = 50) -> list[dict]:
    """Search all enabled catalogue connectors; failures are logged-and-skipped."""
    with engine.connect() as conn:
        rows = db.list_connectors(conn)
    disabled = {row["adapter_id"] for row in rows if not row["enabled"]}
    out: list[dict] = []
    for adapter_id in aab_catalogue.ADAPTERS:
        if adapter_id in disabled:
            continue
        try:
            results = aab_catalogue.search(adapter_id, query)
        except AabError:
            continue
        out.extend({"source": r.source, "identifier": r.identifier, "title": r.title,
                    "author": r.author, "language": r.language,
                    "rights_basis": r.rights_basis}
                   for r in results[:limit])
    return out[:limit]
