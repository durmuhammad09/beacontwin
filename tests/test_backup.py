"""
Backups must be encrypted, never contain credentials, stream in
constant memory, and reject tampered or truncated files.
"""

import json
import struct

import pytest
from cryptography.fernet import Fernet

from database.models import User
from database.session import SessionLocal, engine
from scripts.backup_db import (
    MAGIC,
    BackupError,
    BackupWriter,
    decrypt_to_jsonl,
    get_fernet,
    iter_backup,
    load_backup,
    redact_rows,
    run_backup,
    seal_legacy,
    split_columns,
)
from tests.conftest import PASSWORD, register, seed_company


@pytest.fixture
def fernet():
    return Fernet(Fernet.generate_key())


# ------------------------------------------------------------
# Redaction
# ------------------------------------------------------------

def test_password_hash_never_selected():
    kept, removed = split_columns("users", ["id", "email", "password_hash", "role"])

    assert kept == ["id", "email", "role"]
    assert removed == ["password_hash"]


@pytest.mark.parametrize("column", ["api_key", "reset_token", "client_secret", "jti", "passwd", "otp_hash"])
def test_credential_like_columns_removed_from_any_table(column):
    kept, removed = split_columns("suppliers", ["id", "name", column])

    assert column not in kept
    assert removed == [column]

    rows, legacy_removed = redact_rows("suppliers", [{"id": 1, "name": "Acme", column: "value"}])
    assert column not in rows[0] and legacy_removed == [column]


def test_ordinary_columns_kept():
    columns = ["id", "company_id", "name", "inventory", "daily_demand"]
    assert split_columns("products", columns) == (columns, [])


def test_refresh_tokens_can_never_be_exported():
    with pytest.raises(BackupError):
        split_columns("refresh_tokens", ["id", "jti"])

    with pytest.raises(BackupError):
        redact_rows("refresh_tokens", [{"jti": "abc"}])


# ------------------------------------------------------------
# Keys
# ------------------------------------------------------------

@pytest.mark.parametrize("key", [None, "", "CHANGE_ME", "not-a-fernet-key"])
def test_missing_or_invalid_key_rejected(monkeypatch, key):
    monkeypatch.delenv("BACKUP_ENCRYPTION_KEY", raising=False)

    with pytest.raises(BackupError):
        get_fernet(key)


# ------------------------------------------------------------
# File format integrity
# ------------------------------------------------------------

def _write(path, fernet, chunks):
    writer = BackupWriter(path, fernet, {"note": "test"})

    for table, rows in chunks:
        writer.write_rows(table, rows)

    return writer.close()


def _frames(path):
    data = path.read_bytes()[len(MAGIC):]
    frames, i = [], 0

    while i < len(data):
        (length,) = struct.unpack(">I", data[i:i + 4])
        frames.append(data[i:i + 4 + length])
        i += 4 + length

    return frames


def _rebuild(path, frames):
    path.write_bytes(MAGIC + b"".join(frames))


CHUNKS = [("companies", [{"id": 1, "name": "Acme"}]), ("products", [{"id": 1}, {"id": 2}]), ("products", [{"id": 3}])]


def test_round_trip(fernet, tmp_path):
    path = _write(tmp_path / "b.scdtbk", fernet, CHUNKS)
    backup = load_backup(path, fernet)

    assert b"Acme" not in path.read_bytes()
    assert backup["tables"] == {"companies": [{"id": 1, "name": "Acme"}], "products": [{"id": 1}, {"id": 2}, {"id": 3}]}
    assert backup["footer"]["row_counts"] == {"companies": 1, "products": 3}
    assert not list(tmp_path.glob("*.partial"))


def test_wrong_key_rejected(fernet, tmp_path):
    path = _write(tmp_path / "b.scdtbk", fernet, CHUNKS)

    with pytest.raises(BackupError, match="wrong BACKUP_ENCRYPTION_KEY"):
        load_backup(path, Fernet(Fernet.generate_key()))


def test_truncated_file_rejected(fernet, tmp_path):
    path = _write(tmp_path / "b.scdtbk", fernet, CHUNKS)
    path.write_bytes(path.read_bytes()[:-10])

    with pytest.raises(BackupError, match="truncated"):
        load_backup(path, fernet)


def test_missing_footer_rejected(fernet, tmp_path):
    path = _write(tmp_path / "b.scdtbk", fernet, CHUNKS)
    _rebuild(path, _frames(path)[:-1])

    with pytest.raises(BackupError, match="incomplete"):
        load_backup(path, fernet)


def test_dropped_frame_rejected(fernet, tmp_path):
    path = _write(tmp_path / "b.scdtbk", fernet, CHUNKS)
    frames = _frames(path)
    _rebuild(path, frames[:2] + frames[3:])

    with pytest.raises(BackupError, match="missing or out of order"):
        load_backup(path, fernet)


def test_reordered_frames_rejected(fernet, tmp_path):
    path = _write(tmp_path / "b.scdtbk", fernet, CHUNKS)
    frames = _frames(path)
    _rebuild(path, [frames[0], frames[2], frames[1], *frames[3:]])

    with pytest.raises(BackupError, match="missing or out of order"):
        load_backup(path, fernet)


def test_frame_spliced_from_another_backup_rejected(fernet, tmp_path):
    first = _write(tmp_path / "a.scdtbk", fernet, CHUNKS)
    second = _write(tmp_path / "b.scdtbk", fernet, [("companies", [{"id": 9, "name": "Other"}])])

    frames = _frames(first)
    frames[1] = _frames(second)[1]  # same seq, different content
    _rebuild(first, frames)

    with pytest.raises(BackupError, match="different backup"):
        load_backup(first, fernet)


def test_not_a_backup_rejected(fernet, tmp_path):
    path = tmp_path / "x.scdtbk"
    path.write_bytes(b"hello world")

    with pytest.raises(BackupError, match="bad header"):
        load_backup(path, fernet)


# ------------------------------------------------------------
# End to end against the test database
# ------------------------------------------------------------

def test_backup_file_contains_no_credentials(client, fernet, tmp_path):
    register(client, "Acme", "owner@acme.example.com")
    client.post("/auth/login", json={"email": "owner@acme.example.com", "password": PASSWORD})

    with SessionLocal() as db:
        password_hash = db.query(User).one().password_hash

    path = run_backup(engine, fernet, tmp_path)
    blob = path.read_bytes()

    assert path.suffix == ".scdtbk"
    assert password_hash.encode() not in blob
    assert b"owner@acme.example.com" not in blob  # encrypted, not just redacted

    backup = load_backup(path, fernet)

    assert "refresh_tokens" not in backup["tables"]
    assert backup["tables"]["users"][0]["email"] == "owner@acme.example.com"
    assert "password_hash" not in backup["tables"]["users"][0]
    assert password_hash not in json.dumps(backup)
    # 3.1: the MFA secret, recovery codes and MFA state go too (a restored user re-enrols).
    assert backup["header"]["redacted_columns"] == {
        # 3.12: the email verification token hash too (a pending owner asks for a new link after a restore).
        # 3.12 (0028): a pending password reset link goes too (ask for a new one after a restore).
        "users": [
            "email_verification_token_hash", "mfa_enabled_at", "mfa_last_used_step", "mfa_recovery_code_hashes",
            "mfa_secret_encrypted", "password_hash", "password_reset_sent_at", "password_reset_token_hash",
        ],
        # 3.9: supplier portal contacts keep no credentials either (re-invited after a restore).
        "supplier_contacts": ["invite_token_hash", "password_hash"],
    }
    assert "password_hash" not in backup["header"]["columns"]["users"]
    # 3.12: token_version is not a credential and survives a restore (revoked access tokens stay revoked).
    assert "token_version" in backup["tables"]["users"][0]
    # 3.12: whether the address is confirmed is kept (a verified owner stays able to sign in).
    assert "email_verified_at" in backup["tables"]["users"][0]
    assert "email_verification_sent_at" in backup["tables"]["users"][0]


def test_every_table_is_backed_up_or_explicitly_excluded():
    """A new table must be added to the backup (or excluded on purpose), never silently missed."""

    from database.models import Base
    from scripts.backup_db import EXCLUDED_TABLES, TABLES

    assert set(Base.metadata.tables) == set(TABLES) | EXCLUDED_TABLES
    assert len(TABLES) == len(set(TABLES))


def test_backup_includes_stock_and_the_ledger(client, company_a, fernet, tmp_path):
    seed_company(client, company_a, "A")

    backup = load_backup(run_backup(engine, fernet, tmp_path), fernet)

    for table in ("locations", "inventory_levels", "inventory_transactions", "supplier_products"):
        assert backup["tables"].get(table), table

    opening = backup["tables"]["inventory_transactions"][0]
    assert opening["reason_code"] == "OPENING" and opening["quantity"] == opening["balance_after"]


def test_backup_streams_in_chunks(client, company_a, fernet, tmp_path):
    seed_company(client, company_a, "A")

    path = run_backup(engine, fernet, tmp_path, chunk_rows=1)
    product_frames = [f for f in iter_backup(path, fernet) if f.get("table") == "products"]

    assert len(product_frames) == 2  # two products, one row per chunk
    assert load_backup(path, fernet)["footer"]["row_counts"]["products"] == 2


def test_decrypt_to_jsonl_and_no_overwrite(fernet, tmp_path):
    path = _write(tmp_path / "b.scdtbk", fernet, CHUNKS)
    out = tmp_path / "restore.jsonl"

    assert decrypt_to_jsonl(path, fernet, out) == 4

    lines = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    assert lines[0]["kind"] == "header" and lines[-1]["kind"] == "footer"
    assert {"table": "products", "row": {"id": 3}} in lines

    with pytest.raises(BackupError, match="already exists"):
        decrypt_to_jsonl(path, fernet, out)


def test_decrypt_keeps_no_output_for_corrupt_backup(fernet, tmp_path):
    path = _write(tmp_path / "b.scdtbk", fernet, CHUNKS)
    _rebuild(path, _frames(path)[:-1])
    out = tmp_path / "restore.jsonl"

    with pytest.raises(BackupError):
        decrypt_to_jsonl(path, fernet, out)

    assert not out.exists()
    assert not list(tmp_path.glob("*.partial"))


def test_seal_legacy_folder(fernet, tmp_path):
    legacy = tmp_path / "20261015_100650"
    legacy.mkdir()
    (legacy / "users.json").write_text(
        json.dumps([{"id": 1, "email": "a@example.com", "password_hash": "$argon2id$v=19$abc"}])
    )
    (legacy / "refresh_tokens.json").write_text(json.dumps([{"jti": "deadbeef"}]))
    (legacy / "products.json").write_text(json.dumps([{"id": 1, "name": "Widget"}]))

    sealed = seal_legacy(legacy, fernet, delete_plaintext=True)

    assert not legacy.exists()
    backup = load_backup(sealed, fernet)

    assert set(backup["tables"]) == {"users", "products"}
    assert "password_hash" not in backup["tables"]["users"][0]
    assert "$argon2" not in json.dumps(backup)


def test_seal_legacy_keeps_plaintext_unless_asked(fernet, tmp_path):
    legacy = tmp_path / "old"
    legacy.mkdir()
    (legacy / "companies.json").write_text("[]")

    seal_legacy(legacy, fernet)

    assert legacy.exists()
