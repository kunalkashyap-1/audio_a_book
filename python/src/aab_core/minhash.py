"""5-gram MinHash: deterministic signatures for duplicate-candidate detection.

The signature is 16 integers — the minima of 16 hashings of the text's 5-gram
shingles — so two texts with identical MinHash signatures estimate a Jaccard
similarity by the fraction of equal positions. Signatures are content-addressed by
the text itself; nothing is auto-merged: duplicate candidates go to the admin plane.
"""

from __future__ import annotations

import hashlib

GRAM = 5
HASH_COUNT = 16
_MASK = (1 << 64) - 1
# Distinct odd 64-bit multipliers; per-position mix is h * PRIMES[j] (a bijection).
_PRIMES = tuple((0x9E3779B97F4A7C15 * (j + 1)) | 1 for j in range(HASH_COUNT))


def _hash(gram: str) -> int:
    return int.from_bytes(hashlib.blake2b(gram.encode("utf-8"), digest_size=8).digest())


def minhash_signature(text: str) -> list[int]:
    words = text.split()
    sig = [_MASK] * HASH_COUNT
    for i in range(len(words) - GRAM + 1):
        h = _hash(" ".join(words[i:i + GRAM]))
        for j in range(HASH_COUNT):
            mixed = (h * _PRIMES[j]) & _MASK
            if mixed < sig[j]:
                sig[j] = mixed
    return sig


def signature_similarity(a: list[int], b: list[int]) -> float:
    """Fraction of positions that agree — an estimate of Jaccard similarity."""
    if not a or not b:
        return 0.0
    n = min(len(a), len(b))
    return sum(1 for x, y in zip(a, b) if x == y) / n
