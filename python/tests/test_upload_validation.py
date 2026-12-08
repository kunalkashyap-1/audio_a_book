"""Upload validation hardening: canonical rights bases, language, caps, audit rows."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest
import sqlalchemy as sa

import aab_db as db
import aab_ingest
from aab_core import InvalidInput
from aab_ingest import MAX_EPUB_ENTRIES, parse_epub
from services.api.services import books as books_service

SAMPLE = Path(__file__).parent / "fixtures" / "sample.txt"


def _upload(settings, engine, **overrides):
    kwargs = dict(filename="book.txt", content=SAMPLE.read_bytes(), title="T",
                  author="A", language="en", rights_basis="public_domain_us",
                  owner_id=None)
    kwargs.update(overrides)
    return books_service.create_upload(settings, engine, **kwargs)


def test_rights_basis_is_validated(settings, engine) -> None:
    with pytest.raises(InvalidInput, match="share this book"):
        _upload(settings, engine, rights_basis="made_up_basis")


def test_language_is_validated(settings, engine) -> None:
    with pytest.raises(InvalidInput, match="language"):
        _upload(settings, engine, language="english")


def test_bcp47_language_is_normalised_to_the_voice_bank_base(settings, engine) -> None:
    assert books_service.normalize_language("pt-BR") == "pt"
    assert books_service.normalize_language("zh_Hans") == "zh"
    assert books_service.normalize_language("EN") == "en"
    assert books_service.normalize_language(None) == "en"
    with pytest.raises(InvalidInput, match="language such as"):
        books_service.normalize_language("english")
    result = _upload(settings, engine, language="pt-BR")
    with engine.connect() as conn:
        work = db.get_work(conn, result["book_id"])
    assert work["language"] == "pt"


def test_title_and_author_are_capped(settings, engine) -> None:
    with pytest.raises(InvalidInput, match="title"):
        _upload(settings, engine, title="x" * 501)
    with pytest.raises(InvalidInput, match="author"):
        _upload(settings, engine, author="y" * 301)


def test_mismatched_magic_is_rejected(settings, engine) -> None:
    with pytest.raises(InvalidInput):
        _upload(settings, engine, filename="evil.txt", content=b"PK\x03\x04....")
    with pytest.raises(InvalidInput):
        _upload(settings, engine, filename="fake.epub", content=b"not a zip")


def test_upload_records_audit_row(settings, engine) -> None:
    _upload(settings, engine, owner_id="usr_abc")
    with engine.connect() as conn:
        rows = conn.execute(sa.select(db.admin_audit).where(
            db.admin_audit.c.action == "book.upload")).fetchall()
    assert len(rows) == 1
    assert rows[0].actor == "user:usr_abc"
    assert rows[0].target_type == "upload"


def _epub_bytes(entries: int) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for i in range(entries):
            zf.writestr(f"f{i:04d}.txt", "x" * 100)
    return buf.getvalue()


def test_epub_entry_cap_enforced() -> None:
    with pytest.raises(InvalidInput, match="too many entries"):
        parse_epub(_epub_bytes(MAX_EPUB_ENTRIES + 1))


def test_epub_uncompressed_cap_enforced(monkeypatch) -> None:
    monkeypatch.setattr(aab_ingest, "MAX_EPUB_UNCOMPRESSED", 10)
    with pytest.raises(InvalidInput, match="expands beyond"):
        parse_epub(_epub_bytes(3))
