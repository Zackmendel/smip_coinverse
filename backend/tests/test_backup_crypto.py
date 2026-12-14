"""Focused tests for SMIP AES-256-GCM (SMIPENC1) backup encryption and legacy CBC decryption."""

from __future__ import annotations

import os
from pathlib import Path
import secrets
import shutil
import stat
import struct
import subprocess
import pytest

from backend.scripts.backup_crypto import (
    GCM_NONCE_BYTES,
    LEGACY_OPENSSL_MAGIC,
    LEGACY_PBKDF2_ITERATIONS,
    SMIP_GCM_MAGIC,
    BackupCryptoError,
    decrypt_backup_file,
    encrypt_backup_file,
    load_raw_key,
    main,
)


def _write_key_file(path: Path, hex_key: str | None = None) -> Path:
    key_str = hex_key if hex_key is not None else secrets.token_hex(32)
    path.write_text(f"{key_str}\n", encoding="utf-8")
    os.chmod(path, 0o600)
    return path


def test_gcm_roundtrip_distinct_nonces_permissions_and_filename_independence(tmp_path: Path) -> None:
    key_file = _write_key_file(tmp_path / "backup.key")
    plaintext = b"PGDMP-synthetic-custom-archive-" + os.urandom(4096)
    src = tmp_path / "smip_smip_20261214T183445Z.dump"
    src.write_bytes(plaintext)

    enc1 = tmp_path / "out1.dump.enc"
    enc2 = tmp_path / "out2.dump.enc"
    info1 = encrypt_backup_file(src, enc1, key_file=key_file)
    info2 = encrypt_backup_file(src, enc2, key_file=key_file)

    assert info1["format_version"] == "SMIPENC1"
    assert info1["cipher"] == "aes-256-gcm"
    assert info2["format_version"] == "SMIPENC1"

    blob1 = enc1.read_bytes()
    blob2 = enc2.read_bytes()
    assert blob1.startswith(SMIP_GCM_MAGIC)
    assert blob2.startswith(SMIP_GCM_MAGIC)
    assert not blob1.startswith(LEGACY_OPENSSL_MAGIC)

    # Successive encryptions must use fresh random 96-bit nonces
    (meta_len,) = struct.unpack("!H", blob1[8:10])
    nonce1 = blob1[10 + meta_len : 10 + meta_len + GCM_NONCE_BYTES]
    nonce2 = blob2[10 + meta_len : 10 + meta_len + GCM_NONCE_BYTES]
    assert len(nonce1) == GCM_NONCE_BYTES
    assert nonce1 != nonce2
    assert blob1 != blob2

    # Restrictive 0600 permissions on encrypted output
    assert stat.S_IMODE(enc1.stat().st_mode) == 0o600

    # Renaming the encrypted file must NOT break decryption (AAD has no mutable filename)
    renamed = tmp_path / "completely_different_archive_name.bin"
    enc1.rename(renamed)
    dec_out = tmp_path / "restored.dump"
    res = decrypt_backup_file(renamed, dec_out, key_file=key_file)
    assert res.format_version == "SMIPENC1"
    assert res.is_legacy_unauthenticated is False
    assert res.plaintext_size == len(plaintext)
    assert dec_out.read_bytes() == plaintext
    assert stat.S_IMODE(dec_out.stat().st_mode) == 0o600


def test_gcm_rejects_wrong_key_tampered_ciphertext_tag_header_and_truncated_files(
    tmp_path: Path,
) -> None:
    key1 = _write_key_file(tmp_path / "k1.key")
    key2 = _write_key_file(tmp_path / "k2.key")
    src = tmp_path / "sample.dump"
    src.write_bytes(b"PGDMP-payload-" + b"A" * 1024)

    enc = tmp_path / "sample.dump.enc"
    encrypt_backup_file(src, enc, key_file=key1)
    original = bytearray(enc.read_bytes())
    out = tmp_path / "should_not_exist.dump"

    # 1. Wrong key -> rejected, never falls back to legacy CBC, no output or temp files left
    with pytest.raises(BackupCryptoError, match="AES-256-GCM authentication failed"):
        decrypt_backup_file(enc, out, key_file=key2)
    assert not out.exists()
    assert not list(tmp_path.glob(".should_not_exist.dump.tmp.*"))

    # 2. Tampered ciphertext byte -> rejected
    (meta_len,) = struct.unpack("!H", original[8:10])
    ct_offset = 10 + meta_len + GCM_NONCE_BYTES
    tampered_ct = bytearray(original)
    tampered_ct[ct_offset + 5] ^= 0x01
    ct_file = tmp_path / "tampered_ct.enc"
    ct_file.write_bytes(bytes(tampered_ct))
    with pytest.raises(BackupCryptoError, match="authentication failed"):
        decrypt_backup_file(ct_file, out, key_file=key1)
    assert not out.exists()

    # 3. Tampered authentication tag (last 16 bytes) -> rejected
    tampered_tag = bytearray(original)
    tampered_tag[-1] ^= 0xFF
    tag_file = tmp_path / "tampered_tag.enc"
    tag_file.write_bytes(bytes(tampered_tag))
    with pytest.raises(BackupCryptoError, match="authentication failed"):
        decrypt_backup_file(tag_file, out, key_file=key1)
    assert not out.exists()

    # 4. Tampered header metadata (AAD) -> rejected
    tampered_hdr = bytearray(original)
    tampered_hdr[12] ^= 0x01
    hdr_file = tmp_path / "tampered_hdr.enc"
    hdr_file.write_bytes(bytes(tampered_hdr))
    with pytest.raises(BackupCryptoError):
        decrypt_backup_file(hdr_file, out, key_file=key1)

    # 5. Truncated SMIPENC1 file -> rejected
    trunc_file = tmp_path / "truncated.enc"
    trunc_file.write_bytes(bytes(original[:20]))
    with pytest.raises(BackupCryptoError, match="Truncated"):
        decrypt_backup_file(trunc_file, out, key_file=key1)

    # 6. Malformed magic header -> rejected
    bad_magic = tmp_path / "bad_magic.enc"
    bad_magic.write_bytes(b"NOTSMIP!" + b"\x00" * 64)
    with pytest.raises(BackupCryptoError, match="Unrecognized or malformed"):
        decrypt_backup_file(bad_magic, out, key_file=key1)


def test_key_validation_rejects_malformed_keys(tmp_path: Path) -> None:
    short_key = tmp_path / "short.key"
    short_key.write_text("deadbeef\n", encoding="utf-8")
    with pytest.raises(BackupCryptoError, match="64 hexadecimal characters"):
        load_raw_key(short_key)

    non_hex = tmp_path / "nonhex.key"
    non_hex.write_text("z" * 64 + "\n", encoding="utf-8")
    with pytest.raises(BackupCryptoError, match="64 hexadecimal characters"):
        load_raw_key(non_hex)


def test_legacy_openssl_cbc_decryption_compatibility_and_warning(tmp_path: Path) -> None:
    if not shutil.which("openssl"):
        pytest.skip("openssl CLI not installed")

    key_file = _write_key_file(tmp_path / "legacy.key")
    plaintext = b"PGDMP-legacy-cbc-fixture-" + os.urandom(2048)
    src = tmp_path / "legacy.dump"
    src.write_bytes(plaintext)
    legacy_enc = tmp_path / "legacy.dump.enc"

    # Generate an authentic legacy OpenSSL Salted__ AES-256-CBC fixture (600,000 PBKDF2 iterations)
    proc = subprocess.run(
        [
            "openssl",
            "enc",
            "-aes-256-cbc",
            "-pbkdf2",
            "-iter",
            str(LEGACY_PBKDF2_ITERATIONS),
            "-salt",
            "-in",
            str(src),
            "-out",
            str(legacy_enc),
            "-pass",
            f"file:{key_file}",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert legacy_enc.read_bytes().startswith(LEGACY_OPENSSL_MAGIC)

    dec_out = tmp_path / "legacy_restored.dump"
    with pytest.warns(UserWarning, match="legacy unauthenticated OpenSSL AES-256-CBC"):
        res = decrypt_backup_file(legacy_enc, dec_out, key_file=key_file)

    assert res.format_version == "LEGACY_OPENSSL_CBC"
    assert res.is_legacy_unauthenticated is True
    assert dec_out.read_bytes() == plaintext
    assert stat.S_IMODE(dec_out.stat().st_mode) == 0o600

    # Disallowing legacy CBC rejects it cleanly
    blocked_out = tmp_path / "blocked.dump"
    with pytest.raises(BackupCryptoError, match="allow_legacy_cbc=False"):
        decrypt_backup_file(legacy_enc, blocked_out, key_file=key_file, allow_legacy_cbc=False)
    assert not blocked_out.exists()


def test_cli_encrypt_decrypt_and_error_exit_codes(tmp_path: Path) -> None:
    key_file = _write_key_file(tmp_path / "cli.key")
    src = tmp_path / "cli.dump"
    src.write_bytes(b"PGDMP-cli-roundtrip-payload")
    enc = tmp_path / "cli.dump.enc"
    dec = tmp_path / "cli.restored.dump"

    assert main(["encrypt", "--input", str(src), "--output", str(enc), "--key-file", str(key_file)]) == 0
    assert main(["decrypt", "--input", str(enc), "--output", str(dec), "--key-file", str(key_file)]) == 0
    assert dec.read_bytes() == src.read_bytes()

    wrong_key = _write_key_file(tmp_path / "wrong.key")
    bad_dec = tmp_path / "bad.dump"
    assert main(["decrypt", "--input", str(enc), "--output", str(bad_dec), "--key-file", str(wrong_key)]) == 1
    assert not bad_dec.exists()
