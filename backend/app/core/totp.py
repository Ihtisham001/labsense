"""RFC 6238 TOTP MFA, recovery codes, and AES-256-GCM secret encryption with rotation."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
import uuid
from urllib.parse import quote

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

_TOTP_PERIOD_SECONDS = 30
_TOTP_DIGITS = 6
_RECOVERY_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_GCM_NONCE_BYTES = 12
_GCM_TAG_BYTES = 16


def generate_totp_secret() -> str:
    """Generate a 160-bit Base32 TOTP shared secret (RFC 4226 / RFC 6238 compatible)."""
    raw = secrets.token_bytes(20)
    return base64.b32encode(raw).decode("ascii").rstrip("=")


def _decode_base32_secret(secret: str) -> bytes:
    cleaned = secret.strip().replace(" ", "").upper()
    padding = (-len(cleaned)) % 8
    return base64.b32decode(cleaned + ("=" * padding), casefold=True)


def compute_totp_code(secret: str, *, counter: int) -> str:
    """Compute a 6-digit RFC 6238 HMAC-SHA1 TOTP value for a specific time-step counter."""
    key = _decode_base32_secret(secret)
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    binary_code = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return f"{binary_code % (10**_TOTP_DIGITS):0{_TOTP_DIGITS}d}"


def verify_totp_code(
    *,
    secret: str,
    code: str,
    now_timestamp: float | None = None,
    valid_window: int = 1,
    last_verified_step: int | None = None,
) -> int | None:
    """Verify a 6-digit TOTP code with +/- step drift tolerance and same-step replay protection.

    Returns the matched integer time-step on success, or None if invalid or already replayed.
    """
    cleaned = code.strip().replace(" ", "").replace("-", "")
    if len(cleaned) != _TOTP_DIGITS or not cleaned.isdigit():
        return None

    ts = time.time() if now_timestamp is None else now_timestamp
    current_step = int(ts // _TOTP_PERIOD_SECONDS)
    for delta in range(-valid_window, valid_window + 1):
        candidate_step = current_step + delta
        if candidate_step < 0:
            continue
        expected = compute_totp_code(secret, counter=candidate_step)
        if hmac.compare_digest(expected, cleaned):
            if last_verified_step is not None and candidate_step <= last_verified_step:
                return None
            return candidate_step
    return None


def build_otpauth_uri(*, secret: str, account_email: str, issuer: str) -> str:
    """Construct a standard otpauth:// provisioning URI."""
    label = quote(f"{issuer}:{account_email}")
    encoded_issuer = quote(issuer)
    return (
        f"otpauth://totp/{label}?secret={secret}&issuer={encoded_issuer}"
        f"&algorithm=SHA1&digits={_TOTP_DIGITS}&period={_TOTP_PERIOD_SECONDS}"
    )


def _derive_aes256_gcm_key(*, master_key: str, key_id: str) -> bytes:
    if not master_key or len(master_key.strip()) < 16:
        raise ValueError("MFA master encryption key is missing or too short.")
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=b"labsense-mfa-hkdf-v2",
        info=f"aes-256-gcm:{key_id}".encode(),
    )
    return hkdf.derive(master_key.encode("utf-8"))


def _validate_key_id(key_id: str) -> str:
    cleaned = key_id.strip()
    if not cleaned or ":" in cleaned or any(ch.isspace() for ch in cleaned):
        raise ValueError("Invalid MFA encryption key identifier.")
    return cleaned


def encrypt_mfa_secret(
    plaintext_secret: str,
    *,
    master_key: str,
    key_id: str = "k1",
) -> str:
    """Encrypt a TOTP seed using vetted AES-256-GCM with HKDF-SHA256 key derivation and AAD."""
    validated_key_id = _validate_key_id(key_id)
    aes_key = _derive_aes256_gcm_key(master_key=master_key, key_id=validated_key_id)
    nonce = secrets.token_bytes(_GCM_NONCE_BYTES)
    aad = f"labsense:mfa:v2:{validated_key_id}".encode()
    ct_and_tag = AESGCM(aes_key).encrypt(nonce, plaintext_secret.encode("utf-8"), aad)
    return (
        f"v2:{validated_key_id}:"
        f"{base64.urlsafe_b64encode(nonce).decode('ascii')}:"
        f"{base64.urlsafe_b64encode(ct_and_tag).decode('ascii')}"
    )


def decrypt_mfa_secret(
    ciphertext_blob: str,
    *,
    master_key: str,
    active_key_id: str = "k1",
    previous_keys: dict[str, str] | None = None,
) -> tuple[str, str]:
    """Verify AES-256-GCM authentication tag and decrypt TOTP seed, returning (secret, key_id).

    Rejects malformed envelopes, unknown key IDs, and failed GCM authentication strictly.
    """
    if not ciphertext_blob or not isinstance(ciphertext_blob, str):
        raise ValueError("Encrypted MFA secret is missing.")
    parts = ciphertext_blob.split(":")
    if len(parts) != 4 or parts[0] != "v2":
        raise ValueError("Unsupported or malformed encrypted MFA secret format.")

    key_id = _validate_key_id(parts[1])
    try:
        nonce = base64.urlsafe_b64decode(parts[2].encode("ascii"))
        ct_and_tag = base64.urlsafe_b64decode(parts[3].encode("ascii"))
    except Exception as exc:
        raise ValueError("Malformed base64 payload in encrypted MFA secret.") from exc

    if len(nonce) != _GCM_NONCE_BYTES or len(ct_and_tag) <= _GCM_TAG_BYTES:
        raise ValueError("Invalid nonce or ciphertext length in encrypted MFA secret.")

    keyring: dict[str, str] = {}
    if previous_keys:
        keyring.update(previous_keys)
    keyring[_validate_key_id(active_key_id)] = master_key

    resolved_master = keyring.get(key_id)
    if not resolved_master:
        raise ValueError(f"No configured key matches MFA key identifier '{key_id}'.")

    aes_key = _derive_aes256_gcm_key(master_key=resolved_master, key_id=key_id)
    aad = f"labsense:mfa:v2:{key_id}".encode()
    try:
        pt = AESGCM(aes_key).decrypt(nonce, ct_and_tag, aad)
    except InvalidTag as exc:
        raise ValueError("Encrypted MFA secret failed AES-GCM authentication check.") from exc
    return pt.decode("utf-8"), key_id


def rotate_mfa_secret_ciphertext(
    ciphertext_blob: str,
    *,
    new_master_key: str,
    new_key_id: str,
    previous_keys: dict[str, str],
) -> str:
    """Re-encrypt an existing MFA secret from a retired key ID onto the active key ID."""
    plaintext_secret, _old_key_id = decrypt_mfa_secret(
        ciphertext_blob,
        master_key=new_master_key,
        active_key_id=new_key_id,
        previous_keys=previous_keys,
    )
    return encrypt_mfa_secret(
        plaintext_secret,
        master_key=new_master_key,
        key_id=new_key_id,
    )


def generate_recovery_codes(count: int = 10) -> list[str]:
    """Generate cryptographically random single-use recovery codes (XXXX-XXXX format)."""
    codes: list[str] = []
    for _ in range(count):
        left = "".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(4))
        right = "".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(4))
        codes.append(f"{left}-{right}")
    return codes


def normalize_recovery_code(raw_code: str) -> str:
    """Normalize recovery code formatting cleanly before hashing/matching."""
    return raw_code.strip().replace("-", "").replace(" ", "").upper()


def hash_recovery_code(*, user_id: uuid.UUID, raw_code: str) -> str:
    """Hash a normalized single-use recovery code domain-separated by user_id."""
    normalized = normalize_recovery_code(raw_code)
    payload = f"labsense:recovery:{user_id}:{normalized}".encode()
    return hashlib.sha256(payload).hexdigest()
