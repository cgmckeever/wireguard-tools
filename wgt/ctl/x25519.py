"""X25519 (RFC 7748, section 5), for WireGuard public keys made on this machine: the
standard library has none, and pucknet's keys are worked out here, from a secret that
never leaves it (pucknet.py). Plain Python: slow next to C, but a key is a few
milliseconds. Checked against the RFC's test vectors (tests/test_pucknet.py)."""

from __future__ import annotations

import base64

P = 2 ** 255 - 19
A24 = 121665
BASE = (9).to_bytes(32, "little")


def clamp(k: bytes) -> bytes:
    """A private key as X25519 uses it (RFC 7748 decodeScalar25519; WireGuard's clamp)."""
    if len(k) != 32:
        raise ValueError("an X25519 key is 32 bytes")
    b = bytearray(k)
    b[0] &= 248
    b[31] &= 127
    b[31] |= 64
    return bytes(b)


def x25519(k: bytes, u: bytes) -> bytes:
    """The scalar <k> (clamped here) times the point <u>, both 32 bytes little-endian."""
    if len(u) != 32:
        raise ValueError("an X25519 point is 32 bytes")
    n = int.from_bytes(clamp(k), "little")
    x1 = int.from_bytes(u, "little") & ((1 << 255) - 1)
    x2, z2, x3, z3 = 1, 0, x1, 1
    swap = 0
    for t in reversed(range(255)):
        bit = (n >> t) & 1
        swap ^= bit
        if swap:
            x2, x3, z2, z3 = x3, x2, z3, z2
        swap = bit
        a, b = (x2 + z2) % P, (x2 - z2) % P
        aa, bb = a * a % P, b * b % P
        e = (aa - bb) % P
        c, d = (x3 + z3) % P, (x3 - z3) % P
        da, cb = d * a % P, c * b % P
        x3 = (da + cb) ** 2 % P
        z3 = x1 * (da - cb) ** 2 % P
        x2 = aa * bb % P
        z2 = e * (aa + A24 * e) % P
    if swap:
        x2, x3, z2, z3 = x3, x2, z3, z2
    return (x2 * pow(z2, P - 2, P) % P).to_bytes(32, "little")


def public_key(private: str) -> str:
    """A WireGuard private key (base64) -> its public key (base64), as `wg pubkey` says."""
    return base64.b64encode(x25519(base64.b64decode(private), BASE)).decode()
