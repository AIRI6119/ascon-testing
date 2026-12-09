#!/usr/bin/env python3
"""
Generate a raw bit file from the Ascon-AEAD128 keystream, for NIST STS (assess).

The keystream is the ciphertext of an all-zero plaintext: with a fresh 16-byte
nonce per stream, encrypting zeros gives 16-byte keystream blocks, so one long
message per stream is just a fast way of producing that many keystream bytes.

    python gen_bits.py --rounds 12 --streams 100 --bits 1000000 --out bits_r12.bin

The file is `streams` consecutive streams of `bits` bits each (raw bytes, no
header), which is exactly the binary input mode the NIST suite expects given
`assess <bits>`, `How many bitstreams? <streams>`, `Select input mode: 1`.

Reduced-round runs: --rounds N sets both a and b to N. Use --a/--b to set them
independently; the defaults (--a 12 --b 8) are the real Ascon-AEAD128.
"""
import argparse
import os
import sys

from ascon import ascon_encrypt

# Same key as the official KAT file, so results are comparable with it.
KEY = bytes(range(16))


def keystream(nbytes: int, index: int, a: int = 12, b: int = 8, key: bytes = KEY) -> bytes:
    """Keystream bytes for stream number `index` (nonce = index, big-endian)."""
    nonce = index.to_bytes(16, "big")
    ct = ascon_encrypt(key, nonce, b"", bytes(nbytes), a=a, b=b)
    return ct[:nbytes]


def make_bitfile(path: str, streams: int, bits: int, a: int = 12, b: int = 8,
                 key: bytes = KEY, progress: bool = False) -> str:
    """Write `streams` streams of `bits` bits (must be a multiple of 8) to `path`."""
    if bits % 8 != 0:
        raise ValueError("--bits must be a multiple of 8 (whole bytes)")
    if streams < 1:
        raise ValueError("--streams must be >= 1")
    per_stream = bits // 8
    with open(path, "wb") as fh:
        for i in range(streams):
            fh.write(keystream(per_stream, i, a=a, b=b, key=key))
            if progress:
                print(f"\r  stream {i + 1}/{streams}", end="", file=sys.stderr, flush=True)
    if progress:
        print("", file=sys.stderr)
    return path


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rounds", type=int, default=12,
                    help="set both a and b to this many rounds (default 12)")
    ap.add_argument("--a", type=int, default=None, help="init/final rounds (overrides --rounds)")
    ap.add_argument("--b", type=int, default=None, help="intermediate rounds (overrides --rounds)")
    ap.add_argument("--streams", type=int, default=100, help="number of bit streams (default 100)")
    ap.add_argument("--bits", type=int, default=1_000_000, help="bits per stream (default 1000000)")
    ap.add_argument("--out", default=None, help="output file (default bits_rNN.bin)")
    ap.add_argument("--key", default=None, help="16-byte key, hex (default 000102...0f)")
    args = ap.parse_args()

    a = args.a if args.a is not None else args.rounds
    b = args.b if args.b is not None else args.rounds
    for name, v in (("a", a), ("b", b)):
        if not 1 <= v <= 12:
            ap.error(f"--{name} must be between 1 and 12")
    key = bytes.fromhex(args.key) if args.key else KEY
    if len(key) != 16:
        ap.error("--key must be 16 bytes (32 hex digits)")

    out = args.out or f"bits_a{a}b{b}.bin"
    if os.path.exists(out):
        print(f"overwriting {out}")
    make_bitfile(out, args.streams, args.bits, a=a, b=b, key=key, progress=True)

    total = os.path.getsize(out)
    print(f"wrote {out}: {args.streams} streams x {args.bits} bits "
          f"= {total} bytes ({total * 8} bits), a={a} b={b}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
