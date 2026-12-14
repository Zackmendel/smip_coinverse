"""Authenticated backup encryption/decryption helper for SMIP PostgreSQL archives.

Format for all new backups (`SMIPENC1`, AES-256-GCM):
  - Bytes 0..8:               ASCII magic header `SMIPENC1`
  - Bytes 8..10:              uint16 big-endian length `L` of UTF-8 JSON metadata
  - Bytes 10..10+L:           UTF-8 JSON metadata (immutable archive metadata; no mutable filename)
  - Bytes 10+L..22+L:         12-byte (96-bit) cryptographically random GCM nonce
  - Bytes 22+L..EOF:          AES-256-GCM ciphertext + 16-byte (128-bit) authentication tag

Associated Authenticated Data (AAD):
  `MAGIC || uint16_be(L) || metadata_bytes`
This authenticates the format version, cipher identifier, plaintext size, and plaintext
SHA-256 without binding decryption to a mutable filename.

Key format:
  64 hexadecimal characters (32 raw bytes = 256-bit AES key), optionally followed by
  whitespace/newline (matching `/etc/smip/backup.key` generated via `openssl rand -hex 32`).

Legacy backward compatibility:
  Existing OpenSSL `Salted__` AES-256-CBC archives (PBKDF2-HMAC-SHA256, 600,000 iterations)
  are detected explicitly by their `Salted__` header, decrypted with an explicit warning
  identifying them as unauthenticated, and NEVER confused with a failed `SMIPENC1` GCM file.
  New backups ALWAYS use `SMIPENC1` (AES-256-GCM).
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import struct
import subprocess
import sys
import warnings

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

SMIP_GCM_MAGIC = b"SMIPENC1"
LEGACY_OPENSSL_MAGIC = b"Salted__"
GCM_NONCE_BYTES = 12
GCM_TAG_BYTES = 16
MAX_METADATA_BYTES = 4096
LEGACY_PBKDF2_ITERATIONS = 600_000

_HEX_KEY_RE = re.compile(r"^[0-9a-fA-F]{64}$")


class BackupCryptoError(RuntimeError):
    """Raised when backup encryption, decryption, format parsing, or authentication fails."""


@dataclass(frozen=True, slots=True)
class DecryptResult:
    output_path: Path
    format_version: str
    plaintext_size: int
    plaintext_sha256: str
    is_legacy_unauthenticated: bool = False


def load_raw_key(key_file: Path) -> bytes:
    """Load and validate a 64-hex-character key file into exactly 32 raw bytes."""
    if not key_file.is_file():
        raise BackupCryptoError(f"Backup encryption key file not found: {key_file}")
    raw_text = key_file.read_text(encoding="utf-8").strip()
    if not _HEX_KEY_RE.match(raw_text):
        raise BackupCryptoError(
            "Backup key file must contain exactly 64 hexadecimal characters (32 raw bytes)."
        )
    return bytes.fromhex(raw_text)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _atomic_write_restricted(dest: Path, data: bytes) -> None:
    """Atomically write bytes to `dest` with mode 0600, cleaning up temp files on error."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest.parent / f".{dest.name}.tmp.{os.getpid()}.{secrets.token_hex(6)}"
    fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        try:
            os.fchmod(fd, 0o600)
            os.write(fd, data)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp_path, dest)
        os.chmod(dest, 0o600)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def encrypt_backup_file(
    input_path: Path,
    output_path: Path,
    *,
    key_file: Path,
) -> dict[str, object]:
    """Encrypt a PostgreSQL backup file using `SMIPENC1` (AES-256-GCM)."""
    if not input_path.is_file():
        raise BackupCryptoError(f"Input backup file not found: {input_path}")

    key = load_raw_key(key_file)
    plaintext = input_path.read_bytes()
    if not plaintext:
        raise BackupCryptoError("Refusing to encrypt an empty backup file.")

    plaintext_sha256 = _sha256_bytes(plaintext)
    metadata = {
        "format": "smip-pg-backup",
        "version": 1,
        "cipher": "aes-256-gcm",
        "plaintext_size": len(plaintext),
        "plaintext_sha256": plaintext_sha256,
    }
    metadata_bytes = json.dumps(metadata, sort_keys=True, separators=(",", ":")).encode("utf-8")
    if len(metadata_bytes) > MAX_METADATA_BYTES:
        raise BackupCryptoError("Encoded metadata exceeds maximum header length.")

    aad = SMIP_GCM_MAGIC + struct.pack("!H", len(metadata_bytes)) + metadata_bytes
    nonce = os.urandom(GCM_NONCE_BYTES)
    if len(nonce) != GCM_NONCE_BYTES:
        raise BackupCryptoError("Invalid GCM nonce length generated.")

    ciphertext_and_tag = AESGCM(key).encrypt(nonce, plaintext, aad)
    blob = aad + nonce + ciphertext_and_tag
    _atomic_write_restricted(output_path, blob)

    return {
        "format_version": "SMIPENC1",
        "cipher": "aes-256-gcm",
        "plaintext_size": len(plaintext),
        "plaintext_sha256": plaintext_sha256,
        "ciphertext_size": len(blob),
        "ciphertext_sha256": _sha256_bytes(blob),
    }


def _decrypt_smipenc1(blob: bytes, *, key_file: Path, output_path: Path) -> DecryptResult:
    header_prefix_len = len(SMIP_GCM_MAGIC) + 2
    if len(blob) < header_prefix_len + GCM_NONCE_BYTES + GCM_TAG_BYTES:
        raise BackupCryptoError("Truncated SMIPENC1 encrypted backup file.")

    (meta_len,) = struct.unpack("!H", blob[len(SMIP_GCM_MAGIC) : header_prefix_len])
    if meta_len == 0 or meta_len > MAX_METADATA_BYTES:
        raise BackupCryptoError(f"Malformed SMIPENC1 metadata header length: {meta_len}.")

    meta_end = header_prefix_len + meta_len
    nonce_end = meta_end + GCM_NONCE_BYTES
    if len(blob) < nonce_end + GCM_TAG_BYTES:
        raise BackupCryptoError("Truncated SMIPENC1 payload (missing nonce or GCM authentication tag).")

    aad = blob[:meta_end]
    metadata_bytes = blob[header_prefix_len:meta_end]
    nonce = blob[meta_end:nonce_end]
    ciphertext_and_tag = blob[nonce_end:]

    if len(nonce) != GCM_NONCE_BYTES:
        raise BackupCryptoError("Invalid SMIPENC1 nonce length.")
    if len(ciphertext_and_tag) < GCM_TAG_BYTES:
        raise BackupCryptoError("Truncated SMIPENC1 ciphertext/authentication tag.")

    try:
        metadata = json.loads(metadata_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BackupCryptoError("Malformed SMIPENC1 JSON metadata header.") from exc

    if (
        not isinstance(metadata, dict)
        or metadata.get("format") != "smip-pg-backup"
        or metadata.get("version") != 1
        or metadata.get("cipher") != "aes-256-gcm"
    ):
        raise BackupCryptoError("Unsupported or malformed SMIPENC1 header metadata.")

    key = load_raw_key(key_file)
    try:
        plaintext = AESGCM(key).decrypt(nonce, ciphertext_and_tag, aad)
    except InvalidTag as exc:
        raise BackupCryptoError(
            "SMIPENC1 AES-256-GCM authentication failed: wrong key, tampered ciphertext, or corrupted header/tag."
        ) from exc

    expected_size = metadata.get("plaintext_size")
    expected_sha = metadata.get("plaintext_sha256")
    actual_sha = _sha256_bytes(plaintext)
    if expected_size != len(plaintext) or expected_sha != actual_sha:
        raise BackupCryptoError("Decrypted plaintext metadata verification mismatch.")

    _atomic_write_restricted(output_path, plaintext)
    return DecryptResult(
        output_path=output_path,
        format_version="SMIPENC1",
        plaintext_size=len(plaintext),
        plaintext_sha256=actual_sha,
        is_legacy_unauthenticated=False,
    )


def _decrypt_legacy_openssl_cbc(
    input_path: Path,
    *,
    key_file: Path,
    output_path: Path,
) -> DecryptResult:
    """Decrypt legacy OpenSSL `Salted__` AES-256-CBC archive (PBKDF2-HMAC-SHA256, 600k iterations)."""
    if not key_file.is_file():
        raise BackupCryptoError(f"Backup encryption key file not found: {key_file}")

    warnings.warn(
        "Decrypting legacy unauthenticated OpenSSL AES-256-CBC backup (Salted__). "
        "Legacy CBC archives lack AEAD ciphertext authentication; migrate to SMIPENC1 (AES-256-GCM).",
        UserWarning,
        stacklevel=2,
    )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = output_path.parent / f".{output_path.name}.legacy.tmp.{os.getpid()}.{secrets.token_hex(6)}"
    fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(fd)
    try:
        proc = subprocess.run(
            [
                "openssl",
                "enc",
                "-d",
                "-aes-256-cbc",
                "-pbkdf2",
                "-iter",
                str(LEGACY_PBKDF2_ITERATIONS),
                "-in",
                str(input_path),
                "-out",
                str(tmp_path),
                "-pass",
                f"file:{key_file}",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            raise BackupCryptoError(
                f"Legacy OpenSSL AES-256-CBC decryption failed (wrong key or corrupted file): {proc.stderr.strip()}"
            )
        plaintext = tmp_path.read_bytes()
        if not plaintext:
            raise BackupCryptoError("Legacy decryption produced an empty file.")
        os.replace(tmp_path, output_path)
        os.chmod(output_path, 0o600)
        return DecryptResult(
            output_path=output_path,
            format_version="LEGACY_OPENSSL_CBC",
            plaintext_size=len(plaintext),
            plaintext_sha256=_sha256_bytes(plaintext),
            is_legacy_unauthenticated=True,
        )
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def decrypt_backup_file(
    input_path: Path,
    output_path: Path,
    *,
    key_file: Path,
    allow_legacy_cbc: bool = True,
) -> DecryptResult:
    """Decrypt a `SMIPENC1` (AES-256-GCM) or explicitly detected legacy `Salted__` CBC backup.

    Never falls back to legacy CBC when a `SMIPENC1` file fails GCM authentication.
    """
    if not input_path.is_file():
        raise BackupCryptoError(f"Encrypted backup file not found: {input_path}")

    blob = input_path.read_bytes()
    if blob.startswith(SMIP_GCM_MAGIC):
        return _decrypt_smipenc1(blob, key_file=key_file, output_path=output_path)

    if blob.startswith(LEGACY_OPENSSL_MAGIC):
        if not allow_legacy_cbc:
            raise BackupCryptoError(
                "Legacy OpenSSL AES-256-CBC backup rejected because allow_legacy_cbc=False."
            )
        if len(blob) < len(LEGACY_OPENSSL_MAGIC) + 8 + 16:
            raise BackupCryptoError("Truncated legacy OpenSSL encrypted backup file.")
        return _decrypt_legacy_openssl_cbc(input_path, key_file=key_file, output_path=output_path)

    raise BackupCryptoError(
        "Unrecognized or malformed encrypted backup header (expected SMIPENC1 or legacy Salted__)."
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="SMIP PostgreSQL backup authenticated encryption/decryption (AES-256-GCM SMIPENC1)."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    enc = sub.add_parser("encrypt", help="Encrypt a backup file using SMIPENC1 (AES-256-GCM).")
    enc.add_argument("--input", type=Path, required=True, help="Path to plaintext .dump file.")
    enc.add_argument("--output", type=Path, required=True, help="Path to output .dump.enc file.")
    enc.add_argument("--key-file", type=Path, required=True, help="Path to 64-hex-char key file.")

    dec = sub.add_parser("decrypt", help="Decrypt a SMIPENC1 (or legacy Salted__ CBC) backup file.")
    dec.add_argument("--input", type=Path, required=True, help="Path to encrypted .dump.enc file.")
    dec.add_argument("--output", type=Path, required=True, help="Path to output plaintext .dump file.")
    dec.add_argument("--key-file", type=Path, required=True, help="Path to 64-hex-char key file.")
    dec.add_argument(
        "--disallow-legacy-cbc",
        action="store_true",
        help="Reject legacy unauthenticated OpenSSL Salted__ AES-256-CBC backups.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        if args.command == "encrypt":
            info = encrypt_backup_file(args.input, args.output, key_file=args.key_file)
            print(
                f"SMIP Backup Encrypt: OK (format={info['format_version']}, "
                f"cipher={info['cipher']}, plaintext_bytes={info['plaintext_size']}, "
                f"ciphertext_bytes={info['ciphertext_size']})"
            )
            return 0
        if args.command == "decrypt":
            res = decrypt_backup_file(
                args.input,
                args.output,
                key_file=args.key_file,
                allow_legacy_cbc=not args.disallow_legacy_cbc,
            )
            if res.is_legacy_unauthenticated:
                print(
                    "WARNING: Decrypted legacy UNAUTHENTICATED OpenSSL AES-256-CBC archive "
                    f"(plaintext_bytes={res.plaintext_size}, sha256={res.plaintext_sha256}).",
                    file=sys.stderr,
                )
            else:
                print(
                    f"SMIP Backup Decrypt: OK (format={res.format_version}, authenticated=true, "
                    f"plaintext_bytes={res.plaintext_size}, sha256={res.plaintext_sha256})"
                )
            return 0
    except BackupCryptoError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 1


if __name__ == "__main__":
    sys.exit(main())
