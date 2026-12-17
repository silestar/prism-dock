"""Pure-Python RFC 8032 Ed25519 cryptographic verification for PrismDock plugin packages.

Zero external dependencies: uses Python's standard `hashlib.sha512` and Curve25519
extended twisted-Edwards arithmetic so PyInstaller bundles stay lightweight while
providing real cryptographic authenticity verification for official marketplace plugins.

Signing payload format (canonical UTF-8):
    prismdock-plugin-v1:<plugin_id>:<version>:<sha256_hex_lower>
"""

from __future__ import annotations

import base64
import hashlib
import os
from typing import Final

# Ed25519 / Curve25519 domain parameters (RFC 8032 Section 5.1)
_P: Final[int] = (1 << 255) - 19
_L: Final[int] = (1 << 252) + 27742317777372353535851937790883648493
_D: Final[int] = (-121665 * pow(121666, _P - 2, _P)) % _P
_D2: Final[int] = (2 * _D) % _P
_SQRT_M1: Final[int] = pow(2, (_P - 1) // 4, _P)

_BY: Final[int] = (4 * pow(5, _P - 2, _P)) % _P
_BX: Final[int] = 15112221349535400772501151409588531511454012693041857206046113283949847762202
_BASE_POINT: Final[tuple[int, int, int, int]] = (_BX, _BY, 1, (_BX * _BY) % _P)
_IDENTITY: Final[tuple[int, int, int, int]] = (0, 1, 1, 0)

# Official PrismDock Plugin Store Ed25519 public key (32 bytes, standard Base64).
# Private key is NEVER stored in this open-source repository.
OFFICIAL_PLUGIN_PUBLIC_KEY_B64: Final[str] = "w4mUlItCxZSFx9HMp0gk0YgTlCeV1tFNbVWc/4Wi3wY="


def _point_add(
    p1: tuple[int, int, int, int],
    p2: tuple[int, int, int, int],
) -> tuple[int, int, int, int]:
    """Complete twisted-Edwards point addition in extended coordinates (RFC 8032 §5.1.4)."""
    x1, y1, z1, t1 = p1
    x2, y2, z2, t2 = p2
    a = ((y1 - x1) * (y2 - x2)) % _P
    b = ((y1 + x1) * (y2 + x2)) % _P
    c = (t1 * _D2 * t2) % _P
    d = (2 * z1 * z2) % _P
    e = (b - a) % _P
    f = (d - c) % _P
    g = (d + c) % _P
    h = (b + a) % _P
    return (
        (e * f) % _P,
        (g * h) % _P,
        (f * g) % _P,
        (e * h) % _P,
    )


def _point_double(p: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    """Twisted-Edwards point doubling in extended coordinates (RFC 8032 §5.1.4)."""
    x1, y1, z1, _ = p
    a = (x1 * x1) % _P
    b = (y1 * y1) % _P
    c = (2 * z1 * z1) % _P
    h = (a + b) % _P
    e = (h - ((x1 + y1) * (x1 + y1))) % _P
    g = (a - b) % _P
    f = (c + g) % _P
    return (
        (e * f) % _P,
        (g * h) % _P,
        (f * g) % _P,
        (e * h) % _P,
    )


def _scalar_mult(point: tuple[int, int, int, int], scalar: int) -> tuple[int, int, int, int]:
    """Scalar multiplication via binary double-and-add."""
    res = _IDENTITY
    addend = point
    k = scalar
    while k > 0:
        if k & 1:
            res = _point_add(res, addend)
        addend = _point_double(addend)
        k >>= 1
    return res


def _point_encode(point: tuple[int, int, int, int]) -> bytes:
    x, y, z, _ = point
    z_inv = pow(z, _P - 2, _P)
    ax = (x * z_inv) % _P
    ay = (y * z_inv) % _P
    encoded = bytearray(ay.to_bytes(32, "little"))
    if ax & 1:
        encoded[31] |= 0x80
    return bytes(encoded)


def _point_decode(data: bytes) -> tuple[int, int, int, int] | None:
    if len(data) != 32:
        return None
    raw = int.from_bytes(data, "little")
    sign = (raw >> 255) & 1
    y = raw & ((1 << 255) - 1)
    if y >= _P:
        return None
    y2 = (y * y) % _P
    u = (y2 - 1) % _P
    v = (_D * y2 + 1) % _P
    v_inv = pow(v, _P - 2, _P)
    x2 = (u * v_inv) % _P
    if x2 == 0:
        if sign == 1:
            return None
        return (0, y, 1, 0)
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P != 0:
        x = (x * _SQRT_M1) % _P
        if (x * x - x2) % _P != 0:
            return None
    if (x & 1) != sign:
        x = _P - x
    return (x, y, 1, (x * y) % _P)


def _point_equal(p1: tuple[int, int, int, int], p2: tuple[int, int, int, int]) -> bool:
    x1, y1, z1, _ = p1
    x2, y2, z2, _ = p2
    return ((x1 * z2 - x2 * z1) % _P == 0) and ((y1 * z2 - y2 * z1) % _P == 0)


def _clamp_scalar(digest_low32: bytes) -> int:
    a = int.from_bytes(digest_low32, "little")
    a &= ~7
    a &= ~(1 << 255)
    a |= 1 << 254
    return a


def ed25519_public_key_from_seed(seed: bytes) -> bytes:
    """Derive 32-byte Ed25519 public key from a 32-byte private seed."""
    if len(seed) != 32:
        raise ValueError("Ed25519 seed must be exactly 32 bytes")
    h = hashlib.sha512(seed).digest()
    a = _clamp_scalar(h[:32])
    return _point_encode(_scalar_mult(_BASE_POINT, a))


def generate_ed25519_keypair() -> tuple[bytes, bytes]:
    """Generate a cryptographically random (seed_32b, public_key_32b) Ed25519 keypair."""
    seed = os.urandom(32)
    return seed, ed25519_public_key_from_seed(seed)


def ed25519_sign(seed: bytes, message: bytes) -> bytes:
    """Sign `message` with 32-byte `seed` per RFC 8032 Section 5.1.6. Returns 64-byte signature."""
    if len(seed) != 32:
        raise ValueError("Ed25519 seed must be exactly 32 bytes")
    h = hashlib.sha512(seed).digest()
    a = _clamp_scalar(h[:32])
    prefix = h[32:]
    pub = _point_encode(_scalar_mult(_BASE_POINT, a))

    r = int.from_bytes(hashlib.sha512(prefix + message).digest(), "little") % _L
    r_bytes = _point_encode(_scalar_mult(_BASE_POINT, r))
    k = int.from_bytes(hashlib.sha512(r_bytes + pub + message).digest(), "little") % _L
    s = (r + k * a) % _L
    return r_bytes + s.to_bytes(32, "little")


def ed25519_verify(public_key: bytes, message: bytes, signature: bytes) -> bool:
    """Verify a 64-byte Ed25519 `signature` over `message` against 32-byte `public_key`."""
    if len(public_key) != 32 or len(signature) != 64:
        return False
    point_a = _point_decode(public_key)
    point_r = _point_decode(signature[:32])
    if point_a is None or point_r is None:
        return False
    s = int.from_bytes(signature[32:], "little")
    if s >= _L:
        return False
    k = int.from_bytes(hashlib.sha512(signature[:32] + public_key + message).digest(), "little") % _L
    lhs = _scalar_mult(_BASE_POINT, s)
    rhs = _point_add(point_r, _scalar_mult(point_a, k))
    return _point_equal(lhs, rhs)


# ---------------- PrismDock Plugin Package Signing Protocol ----------------


def build_plugin_signing_message(plugin_id: str, version: str, sha256_hex: str) -> bytes:
    """Build the canonical UTF-8 byte message signed for a PrismDock plugin archive."""
    pid = str(plugin_id or "").strip()
    ver = str(version or "").strip()
    sha = str(sha256_hex or "").strip().lower()
    if not pid or not ver or len(sha) != 64:
        raise ValueError("plugin_id, version, and 64-char sha256_hex are required for signing")
    return f"prismdock-plugin-v1:{pid}:{ver}:{sha}".encode("utf-8")


def sign_plugin_package(
    seed_b64: str,
    plugin_id: str,
    version: str,
    sha256_hex: str,
) -> str:
    """Return Base64-encoded 64-byte Ed25519 signature for a plugin archive."""
    seed = base64.b64decode(seed_b64.strip())
    msg = build_plugin_signing_message(plugin_id, version, sha256_hex)
    sig = ed25519_sign(seed, msg)
    return base64.b64encode(sig).decode("ascii")


def verify_official_plugin_signature(
    plugin_id: str,
    version: str,
    sha256_hex: str,
    signature_b64: str,
    *,
    public_key_b64: str = OFFICIAL_PLUGIN_PUBLIC_KEY_B64,
) -> bool:
    """Cryptographically verify a plugin archive signature against the trusted Ed25519 public key."""
    sig_str = str(signature_b64 or "").strip()
    pub_str = str(public_key_b64 or "").strip()
    if not sig_str or not pub_str:
        return False
    try:
        pub = base64.b64decode(pub_str, validate=True)
        sig = base64.b64decode(sig_str, validate=True)
        msg = build_plugin_signing_message(plugin_id, version, sha256_hex)
    except Exception:
        return False
    return ed25519_verify(pub, msg, sig)
