"""AES-256-GCM authenticated encryption for integration OAuth secrets, PKCE & tokens.

Uses a dedicated ``INTEGRATION_SECRET_ENCRYPTION_KEY`` via HKDF-SHA256 strictly isolated
from JWT signing and MFA encryption keys, with key-ID versioning and non-destructive
key-rotation support via ``INTEGRATION_PREVIOUS_ENCRYPTION_KEYS``.
"""

from __future__ import annotations

import base64
import secrets

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

_GCM_NONCE_BYTES = 12
_GCM_TAG_BYTES = 16


def _validate_key_id(key_id: str) -> str:
    cleaned = key_id.strip()
    if not cleaned or ":" in cleaned or any(ch.isspace() for ch in cleaned):
        raise ValueError("Invalid integration encryption key identifier.")
    return cleaned


def _derive_integration_key(*, master_key: str, key_id: str) -> bytes:
    if not master_key or len(master_key.strip()) < 16:
        raise ValueError("Integration encryption key is missing or too short.")
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=b"labsense-integration-hkdf-v1",
        info=f"integration-aes-256-gcm:{key_id}".encode(),
    )
    return hkdf.derive(master_key.encode("utf-8"))


def encrypt_integration_secret(
    plaintext: str,
    *,
    master_key: str,
    key_id: str = "k1",
) -> str:
    """Encrypt an integration credential or token using AES-256-GCM + AAD."""
    validated_key_id = _validate_key_id(key_id)
    aes_key = _derive_integration_key(master_key=master_key, key_id=validated_key_id)
    nonce = secrets.token_bytes(_GCM_NONCE_BYTES)
    aad = f"labsense:integration:v1:{validated_key_id}".encode()
    ct_and_tag = AESGCM(aes_key).encrypt(nonce, plaintext.encode("utf-8"), aad)
    return (
        f"v1:{validated_key_id}:"
        f"{base64.urlsafe_b64encode(nonce).decode('ascii')}:"
        f"{base64.urlsafe_b64encode(ct_and_tag).decode('ascii')}"
    )


def decrypt_integration_secret_with_key_id(
    ciphertext_blob: str,
    *,
    master_key: str,
    active_key_id: str = "k1",
    previous_keys: dict[str, str] | None = None,
) -> tuple[str, str]:
    """Verify AES-256-GCM tag and decrypt secret, returning ``(plaintext, key_id)``."""
    if not ciphertext_blob or not isinstance(ciphertext_blob, str):
        raise ValueError("Encrypted integration secret is missing.")
    parts = ciphertext_blob.split(":")
    if len(parts) != 4 or parts[0] != "v1":
        raise ValueError("Malformed or unsupported integration ciphertext format.")

    key_id = _validate_key_id(parts[1])

    keyring: dict[str, str] = {}
    if previous_keys:
        for prev_id, prev_secret in previous_keys.items():
            keyring[_validate_key_id(prev_id)] = prev_secret
    keyring[_validate_key_id(active_key_id)] = master_key

    resolved_master = keyring.get(key_id)
    if not resolved_master:
        raise ValueError(f"Unknown integration encryption key identifier '{key_id}'.")

    try:
        nonce = base64.urlsafe_b64decode(parts[2].encode("ascii"))
        ct_and_tag = base64.urlsafe_b64decode(parts[3].encode("ascii"))
    except Exception as exc:
        raise ValueError("Malformed base64 payload in encrypted integration secret.") from exc

    if len(nonce) != _GCM_NONCE_BYTES or len(ct_and_tag) <= _GCM_TAG_BYTES:
        raise ValueError("Invalid nonce or ciphertext length in encrypted integration secret.")

    aes_key = _derive_integration_key(master_key=resolved_master, key_id=key_id)
    aad = f"labsense:integration:v1:{key_id}".encode()
    try:
        pt = AESGCM(aes_key).decrypt(nonce, ct_and_tag, aad)
    except InvalidTag as exc:
        raise ValueError(
            "Encrypted integration secret failed AES-GCM authentication check."
        ) from exc
    return pt.decode("utf-8"), key_id


def decrypt_integration_secret(
    ciphertext_blob: str,
    *,
    master_key: str,
    active_key_id: str = "k1",
    previous_keys: dict[str, str] | None = None,
) -> str:
    """Verify AES-256-GCM tag and decrypt an integration credential or token."""
    plaintext, _ = decrypt_integration_secret_with_key_id(
        ciphertext_blob,
        master_key=master_key,
        active_key_id=active_key_id,
        previous_keys=previous_keys,
    )
    return plaintext


def rotate_integration_secret_ciphertext(
    ciphertext_blob: str,
    *,
    new_master_key: str,
    new_key_id: str,
    previous_keys: dict[str, str] | None = None,
) -> str:
    """Re-encrypt an existing secret ciphertext under a newly active key identifier."""
    plaintext, _ = decrypt_integration_secret_with_key_id(
        ciphertext_blob,
        master_key=new_master_key,
        active_key_id=new_key_id,
        previous_keys=previous_keys,
    )
    return encrypt_integration_secret(
        plaintext,
        master_key=new_master_key,
        key_id=new_key_id,
    )


def _derive_quarantine_key(*, master_key: str, key_id: str) -> bytes:
    if not master_key or len(master_key.strip()) < 16:
        raise ValueError("Inbound quarantine encryption key is missing or too short.")
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=b"labsense-inbound-quarantine-hkdf-v1",
        info=f"quarantine-aes-256-gcm:{key_id}".encode(),
    )
    return hkdf.derive(master_key.encode("utf-8"))


def encrypt_quarantine_payload(
    plaintext: str,
    *,
    master_key: str,
    key_id: str = "qk1",
) -> str:
    """Encrypt inbound FHIR quarantine payloads using domain-separated AES-256-GCM."""
    validated_key_id = _validate_key_id(key_id)
    aes_key = _derive_quarantine_key(master_key=master_key, key_id=validated_key_id)
    nonce = secrets.token_bytes(_GCM_NONCE_BYTES)
    aad = f"labsense:quarantine:v1:{validated_key_id}".encode()
    ct_and_tag = AESGCM(aes_key).encrypt(nonce, plaintext.encode("utf-8"), aad)
    return (
        f"q1:{validated_key_id}:"
        f"{base64.urlsafe_b64encode(nonce).decode('ascii')}:"
        f"{base64.urlsafe_b64encode(ct_and_tag).decode('ascii')}"
    )


def decrypt_quarantine_payload_with_key_id(
    ciphertext_blob: str,
    *,
    master_key: str,
    active_key_id: str = "qk1",
    previous_keys: dict[str, str] | None = None,
    fallback_integration_key: str | None = None,
    fallback_integration_key_id: str = "k1",
    fallback_integration_previous_keys: dict[str, str] | None = None,
) -> tuple[str, str]:
    """Verify AES-256-GCM tag and decrypt a quarantined FHIR payload safely."""
    if not ciphertext_blob or not isinstance(ciphertext_blob, str):
        raise ValueError("Encrypted quarantine payload is missing.")
    parts = ciphertext_blob.split(":")
    if len(parts) != 4:
        raise ValueError("Malformed or unsupported quarantine ciphertext format.")

    version_tag = parts[0]
    if version_tag == "v1":
        # Backward-compatible read path for Milestone 06D `v1:` quarantine blobs.
        return decrypt_integration_secret_with_key_id(
            ciphertext_blob,
            master_key=fallback_integration_key or master_key,
            active_key_id=fallback_integration_key_id or active_key_id,
            previous_keys=fallback_integration_previous_keys or previous_keys,
        )
    if version_tag != "q1":
        raise ValueError("Malformed or unsupported quarantine ciphertext format.")

    key_id = _validate_key_id(parts[1])
    keyring: dict[str, str] = {}
    if previous_keys:
        for prev_id, prev_secret in previous_keys.items():
            keyring[_validate_key_id(prev_id)] = prev_secret
    keyring[_validate_key_id(active_key_id)] = master_key

    resolved_master = keyring.get(key_id)
    if not resolved_master:
        raise ValueError(f"Unknown quarantine encryption key identifier '{key_id}'.")

    try:
        nonce = base64.urlsafe_b64decode(parts[2].encode("ascii"))
        ct_and_tag = base64.urlsafe_b64decode(parts[3].encode("ascii"))
    except Exception as exc:
        raise ValueError("Malformed base64 payload in encrypted quarantine payload.") from exc

    if len(nonce) != _GCM_NONCE_BYTES or len(ct_and_tag) <= _GCM_TAG_BYTES:
        raise ValueError("Invalid nonce or ciphertext length in encrypted quarantine payload.")

    aes_key = _derive_quarantine_key(master_key=resolved_master, key_id=key_id)
    aad = f"labsense:quarantine:v1:{key_id}".encode()
    try:
        pt = AESGCM(aes_key).decrypt(nonce, ct_and_tag, aad)
    except InvalidTag as exc:
        raise ValueError(
            "Encrypted quarantine payload failed AES-GCM authentication check."
        ) from exc
    return pt.decode("utf-8"), key_id
