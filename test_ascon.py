#!/usr/bin/env python3
"""
NIST known-answer tests (KATs) for Ascon-AEAD128, plus NIST SP 800-22
statistical sanity checks.

Part 1 runs the official NIST SP 800-232 KAT file shipped by the Ascon team
(LWC_AEAD_KAT_128_128.txt, 1089 vectors = 33 associated-data lengths x
33 plaintext lengths, 0..32 bytes each). Every vector is checked in both
directions: encrypt(PT) must equal CT, and decrypt(CT) must give back PT.

Part 2 runs three tests from NIST SP 800-22 (Statistical Test Suite):
the frequency (monobit) test, the block-frequency test and the runs test,
over a keystream produced by Ascon-AEAD128.

Usage:
    python test_ascon.py                     # run everything
    python test_ascon.py --vectors-only      # skip the statistical part
    python test_ascon.py --no-detail         # only the summary lines

Exit status is 0 only if every test passed.
"""
from __future__ import annotations

import math
import os
import sys

from ascon import ascon_encrypt, ascon_decrypt

KAT_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "LWC_AEAD_KAT_128_128.txt")

ALPHA = 0.01            # significance level for the SP 800-22 tests
STAT_BYTES = 131072     # 1 Mbit of keystream (128 KiB)


# ----------------------------------------------------------------------------
# KAT file parsing
# ----------------------------------------------------------------------------

def parse_kat(path: str) -> list[dict[str, str]]:
    """Parse a LWC KAT text file into a list of {Count, Key, Nonce, PT, AD, CT}."""
    vectors: list[dict[str, str]] = []
    current: dict[str, str] = {}
    with open(path, "r", encoding="utf-8") as handle:
        for raw in handle:
            line = raw.strip()
            if not line:
                if current:
                    vectors.append(current)
                    current = {}
                continue
            name, _, value = line.partition("=")
            current[name.strip()] = value.strip()
    if current:
        vectors.append(current)
    return vectors


def run_kat(path: str, detail: bool = True) -> tuple[int, int, list[str]]:
    """Run every KAT vector. Returns (vectors_run, vectors_passed, failures)."""
    vectors = parse_kat(path)
    total = len(vectors)
    passed = 0
    failures: list[str] = []

    print("=" * 72)
    print("PART 1 - NIST SP 800-232 known-answer tests (Ascon-AEAD128)")
    print(f"vector file: {os.path.basename(path)}  ({total} vectors)")
    print("=" * 72)

    if total == 0:
        failures.append("KAT file contained no vectors")
        return 0, 0, failures

    for index, vector in enumerate(vectors, start=1):
        count = int(vector["Count"])
        key = bytes.fromhex(vector["Key"])
        nonce = bytes.fromhex(vector["Nonce"])
        plaintext = bytes.fromhex(vector["PT"])
        associateddata = bytes.fromhex(vector["AD"])
        expected = bytes.fromhex(vector["CT"])

        problems = []
        try:
            got = ascon_encrypt(key, nonce, associateddata, plaintext)
            if got != expected:
                problems.append(f"encrypt mismatch: got {got.hex()} expected {expected.hex()}")
        except Exception as exc:                       # noqa: BLE001 - report, don't crash
            problems.append(f"encrypt raised {type(exc).__name__}: {exc}")

        try:
            back = ascon_decrypt(key, nonce, associateddata, expected)
            if back != plaintext:
                problems.append(
                    "decrypt mismatch: got "
                    + ("None (tag rejected)" if back is None else back.hex())
                    + f" expected {plaintext.hex()}"
                )
        except Exception as exc:                       # noqa: BLE001
            problems.append(f"decrypt raised {type(exc).__name__}: {exc}")

        if problems:
            failures.append(f"Count {count}: " + "; ".join(problems))
            if detail:
                print(f"[{index:5d}/{total}] Count {count:5d}  FAIL  "
                      f"(AD {len(associateddata):2d} B, PT {len(plaintext):2d} B)")
                for problem in problems:
                    print(f"        {problem}")
        else:
            passed += 1
            if detail:
                print(f"[{index:5d}/{total}] Count {count:5d}  PASS  "
                      f"(AD {len(associateddata):2d} B, PT {len(plaintext):2d} B)")

    return total, passed, failures


def cross_check_vectors(path: str) -> tuple[int, int, list[str]]:
    """Tamper check: flip one ciphertext bit per vector, decryption must be rejected."""
    vectors = parse_kat(path)
    total = len(vectors)
    passed = 0
    failures: list[str] = []
    print()
    print("=" * 72)
    print("PART 2 - tamper / authentication-failure check (every vector, 1 bit flipped)")
    print("=" * 72)
    for index, vector in enumerate(vectors, start=1):
        key = bytes.fromhex(vector["Key"])
        nonce = bytes.fromhex(vector["Nonce"])
        associateddata = bytes.fromhex(vector["AD"])
        ciphertext = bytearray(bytes.fromhex(vector["CT"]))
        ciphertext[len(ciphertext) // 2] ^= 0x01     # flip one bit in CT or tag
        result = ascon_decrypt(key, nonce, associateddata, bytes(ciphertext))
        if result is None:
            passed += 1
            print(f"[{index:5d}/{total}] Count {int(vector['Count']):5d}  PASS  (tampered ciphertext rejected)")
        else:
            failures.append(f"Count {vector['Count']}: tampered ciphertext was ACCEPTED")
            print(f"[{index:5d}/{total}] Count {int(vector['Count']):5d}  FAIL  (tampered ciphertext accepted)")
    return total, passed, failures


# ----------------------------------------------------------------------------
# NIST SP 800-22 statistical tests
# ----------------------------------------------------------------------------

def igamc(a: float, x: float) -> float:
    """Regularized upper incomplete gamma function Q(a, x) (as in SP 800-22)."""
    if x <= 0.0:
        return 1.0
    logprefix = -x + a * math.log(x) - math.lgamma(a)
    if x < a + 1.0:
        # series for the lower gamma function P(a, x), then Q = 1 - P
        ap = a
        term = 1.0 / a
        total = term
        for _ in range(1000):
            ap += 1.0
            term *= x / ap
            total += term
            if abs(term) < abs(total) * 1e-16:
                break
        return 1.0 - total * math.exp(logprefix)
    # continued fraction for Q(a, x), modified Lentz
    tiny = 1e-300
    b = x + 1.0 - a
    c = 1.0 / tiny
    d = 1.0 / b
    h = d
    for i in range(1, 1000):
        an = -i * (i - a)
        b += 2.0
        d = an * d + b
        if abs(d) < tiny:
            d = tiny
        c = b + an / c
        if abs(c) < tiny:
            c = tiny
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 1e-16:
            break
    return h * math.exp(logprefix)


def keystream(nbytes: int, key: bytes, block_bytes: int = 64) -> bytes:
    """Ciphertext of an all-zero plaintext, with a fresh nonce per block."""
    out = bytearray()
    counter = 0
    while len(out) < nbytes:
        nonce = counter.to_bytes(16, "big")
        chunk = min(block_bytes, nbytes - len(out))
        out += ascon_encrypt(key, nonce, b"", bytes(chunk))
        counter += 1
    return bytes(out[:nbytes])


def to_bits(data: bytes) -> list[int]:
    bits: list[int] = []
    for byte in data:
        for shift in range(7, -1, -1):
            bits.append((byte >> shift) & 1)
    return bits


def monobit_test(bits: list[int]) -> tuple[float, float]:
    n = len(bits)
    ones = sum(bits)
    s_obs = abs(2 * ones - n) / math.sqrt(n)
    return math.erfc(s_obs / math.sqrt(2)), s_obs


def block_frequency_test(bits: list[int], block: int = 128) -> tuple[float, float]:
    n = len(bits)
    blocks = n // block
    chi_square = 0.0
    for i in range(blocks):
        pi_i = sum(bits[i * block:(i + 1) * block]) / block
        chi_square += (pi_i - 0.5) ** 2
    chi_square *= 4.0 * block
    return igamc(blocks / 2.0, chi_square / 2.0), chi_square


def runs_test(bits: list[int]) -> tuple[float, float]:
    n = len(bits)
    pi = sum(bits) / n
    if abs(pi - 0.5) >= 2.0 / math.sqrt(n):
        return 0.0, float("nan")           # prerequisite of the test fails
    v_n = 1 + sum(1 for i in range(1, n) if bits[i] != bits[i - 1])
    numerator = abs(v_n - 2.0 * n * pi * (1.0 - pi))
    denominator = 2.0 * math.sqrt(2.0 * n) * pi * (1.0 - pi)
    return math.erfc(numerator / denominator), v_n


def run_statistics(detail: bool = True) -> tuple[int, int, list[str]]:
    print()
    print("=" * 72)
    print("PART 3 - NIST SP 800-22 statistical tests on Ascon-AEAD128 keystream")
    print(f"data: {STAT_BYTES} bytes ({STAT_BYTES * 8} bits) of ciphertext, alpha = {ALPHA}")
    print("=" * 72)

    key = bytes.fromhex("000102030405060708090a0b0c0d0e0f")
    data = keystream(STAT_BYTES, key)
    bits = to_bits(data)
    print(f"keystream bits: {len(bits)}")

    checks = [
        ("Frequency (monobit) test", *monobit_test(bits)),
        ("Block frequency test (M=128)", *block_frequency_test(bits)),
        ("Runs test", *runs_test(bits)),
    ]

    passed = 0
    failures: list[str] = []
    for name, p_value, statistic in checks:
        ok = p_value >= ALPHA
        verdict = "PASS" if ok else "FAIL"
        if ok:
            passed += 1
        else:
            failures.append(f"{name}: p-value {p_value:.6f} < alpha {ALPHA}")
        print(f"{name:<32} statistic={statistic:>12.4f}  p-value={p_value:.6f}  {verdict}")

    return len(checks), passed, failures


# ----------------------------------------------------------------------------
# main
# ----------------------------------------------------------------------------

def main(argv: list[str]) -> int:
    detail = "--no-detail" not in argv
    vectors_only = "--vectors-only" in argv

    if not os.path.exists(KAT_FILE):
        print(f"KAT file not found: {KAT_FILE}")
        print("Download it with:")
        print("  curl -fsSL -o LWC_AEAD_KAT_128_128.txt "
              "https://raw.githubusercontent.com/ascon/ascon-c/main/"
              "crypto_aead/asconaead128/LWC_AEAD_KAT_128_128.txt")
        return 2

    total, passed, failures = run_kat(KAT_FILE, detail)
    kat_total, kat_passed = total, passed

    tamper_total, tamper_passed, tamper_failures = cross_check_vectors(KAT_FILE)
    failures += tamper_failures

    stat_total = stat_passed = 0
    stat_failures: list[str] = []
    if not vectors_only:
        stat_total, stat_passed, stat_failures = run_statistics(detail)
        failures += stat_failures

    overall_total = kat_total + tamper_total + stat_total
    overall_passed = kat_passed + tamper_passed + stat_passed

    print()
    print("=" * 72)
    print("SUMMARY")
    print("=" * 72)
    print(f"NIST SP 800-232 KATs (encrypt+decrypt) : {kat_passed}/{kat_total} passed")
    print(f"Tampered-ciphertext rejection checks   : {tamper_passed}/{tamper_total} passed")
    if not vectors_only:
        print(f"NIST SP 800-22 statistical tests      : {stat_passed}/{stat_total} passed")
    print(f"TOTAL                                 : {overall_passed}/{overall_total} passed")

    if failures:
        print()
        print(f"FAILURES ({len(failures)}):")
        for failure in failures:
            print(f"  - {failure}")
        print()
        print("RESULT: SOME TESTS FAILED")
        return 1

    print()
    print(f"RESULT: ALL {overall_total} TESTS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
