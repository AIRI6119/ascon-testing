#!/usr/bin/env python3
"""
Round pipeline for Ascon-AEAD128 across independent streams.

The Ascon round has two parts:
    stage 1 (S-box):  round constant XOR + substitution layer
    stage 2 (linear): linear diffusion layer

One stream cannot overlap its own rounds: round r+1 needs the full output of
round r.  Two different streams can overlap, because they never share state.
This module simulates that hardware: a 2-stage pipeline where one stream uses
the S-box stage while another stream uses the linear stage.

    python pipeline_streams.py --rounds 8 --streams 8            # check + timing
    python pipeline_streams.py --rounds 4 --streams 4 --schedule # cycle table
    python pipeline_streams.py --streams 4 --bits 8192 --emit bits_pipe.bin

Checks (all run by default):
    * the pipelined permutation gives exactly the same 5-word state as
      ascon.ascon_permutation, for every stream
    * --emit writes the same bits as gen_bits.make_bitfile (stream order kept)

The scheduler is a cycle-accurate simulation, not a fast generator.  Use
gen_bits.py for full NIST runs (100 streams x 1 Mbit).
"""
import argparse
import os
import sys
import time

from ascon import bytes_to_int, bytes_to_state, int_to_bytes, rotr
from gen_bits import KEY as DEFAULT_KEY, keystream

M64 = 0xFFFFFFFFFFFFFFFF


def sbox_stage(S: list[int], r: int) -> None:
    """Stage 1: round constant XOR + substitution layer of round r."""
    S[2] ^= (0xf0 - r * 0x10 + r * 0x1)
    S[0] ^= S[4]
    S[4] ^= S[3]
    S[2] ^= S[1]
    T = [(S[i] ^ M64) & S[(i + 1) % 5] for i in range(5)]
    for i in range(5):
        S[i] ^= T[(i + 1) % 5]
    S[1] ^= S[0]
    S[0] ^= S[4]
    S[3] ^= S[2]
    S[2] ^= M64


def linear_stage(S: list[int]) -> None:
    """Stage 2: linear diffusion layer of one round."""
    S[0] ^= rotr(S[0], 19) ^ rotr(S[0], 28)
    S[1] ^= rotr(S[1], 61) ^ rotr(S[1], 39)
    S[2] ^= rotr(S[2], 1) ^ rotr(S[2], 6)
    S[3] ^= rotr(S[3], 10) ^ rotr(S[3], 17)
    S[4] ^= rotr(S[4], 7) ^ rotr(S[4], 41)


def permutation_pipelined(states: list[list[int]], rounds: int,
                          trace: bool = False):
    """
    Run `rounds` Ascon rounds on every state through a 2-stage pipeline.

    Each cycle, stage 1 can take one S-box task and stage 2 one linear task.
    Returns (states, cycles, busy_slots, rows); rows is the cycle table when
    trace is true.
    """
    n = len(states)
    first, last = 12 - rounds, 11
    S = [list(s) for s in states]
    next_r = [first] * n             # round of each stream's next S-box task
    to_sbox = list(range(n))         # FIFO: streams waiting for stage 1
    to_linear: list[tuple[int, int]] = []   # FIFO: (stream, round) for stage 2
    rows: list[tuple[str | None, str | None]] = []
    cycles = 0
    busy = 0

    while to_sbox or to_linear:
        cycles += 1
        cells: list[str | None] = [None, None]

        # stage 2 first, so a stream that enters stage 1 this cycle cannot
        # also be taken by stage 2 in the same cycle
        if to_linear:
            s, r = to_linear.pop(0)
            linear_stage(S[s])
            busy += 1
            cells[1] = f"s{s + 1}:r{r}"
            if r < last:
                next_r[s] = r + 1
                to_sbox.append(s)

        if to_sbox:
            s = to_sbox.pop(0)
            r = next_r[s]
            sbox_stage(S[s], r)
            busy += 1
            cells[0] = f"s{s + 1}:r{r}"
            to_linear.append((s, r))

        if trace:
            rows.append((cells[0], cells[1]))

    return S, cycles, busy, rows


def show_schedule(states: list[list[int]], rounds: int) -> None:
    """Print the cycle table: which stream is in which stage each cycle."""
    n = len(states)
    print(f"pipeline trace: {n} streams x {rounds} rounds "
          f"(s=stream, r=round; stage 1 = S-box, stage 2 = linear)")
    print(f"{'cycle':>6}  {'stage 1 (S-box)':<18}  {'stage 2 (linear)':<18}")
    print("-" * 47)
    _, cycles, busy, rows = permutation_pipelined(states, rounds, trace=True)
    for i, (a, b) in enumerate(rows, 1):
        print(f"{i:>6}  {(a or '-'):<18}  {(b or '-'):<18}")
    work = 2 * rounds * n
    print("-" * 47)
    print(f"cycles {cycles}, stage slots busy {busy}/{2 * cycles} "
          f"({busy / (2 * cycles):.0%}), sequential would need {work} slots")
    print(f"throughput gain {work / cycles:.2f}x on {n} stream(s)")


def check_permutation(streams: int, rounds: int) -> float:
    """Pipelined permutation must equal ascon.ascon_permutation on every state."""
    from random import Random
    from ascon import ascon_permutation

    rng = Random(1234)
    states = [[rng.getrandbits(64) for _ in range(5)] for _ in range(streams)]
    reference = [list(s) for s in states]
    for st in reference:
        ascon_permutation(st, rounds)

    got, cycles, busy, _ = permutation_pipelined(states, rounds)
    bad = [i for i in range(streams) if got[i] != reference[i]]
    if bad:
        raise SystemExit(f"pipeline mismatch on streams {bad}")
    print(f"permutation check: {streams} stream(s) x {rounds} rounds match "
          f"ascon.py; {cycles} cycles, {busy} stage slots busy")
    return 2 * rounds * streams / cycles


def keystream_pipelined(nbytes: int, streams: int, a: int = 12, b: int = 8,
                        key: bytes = DEFAULT_KEY) -> bytes:
    """Ascon-AEAD128 keystream for `streams` streams, permutations pipelined."""
    rate = 16
    iv = bytes([1, 0, (b << 4) + a]) + (128).to_bytes(2, "little") + bytes([rate, 0, 0])
    zero_key = bytes_to_state(bytes(40 - len(key)) + key)

    S = [bytes_to_state(iv + key + i.to_bytes(16, "big")) for i in range(streams)]
    S = permutation_pipelined(S, a)[0]
    for st in S:
        for j in range(5):
            st[j] ^= zero_key[j]
        st[4] ^= 1 << 63

    p_lastlen = nbytes % rate
    p_padded = bytes(nbytes) + b"\x01" + bytes(rate - p_lastlen - 1)
    blocks = len(p_padded) // rate
    out = [b""] * streams

    for blk in range(blocks):
        chunk = p_padded[blk * rate:(blk + 1) * rate]
        w0 = bytes_to_int(chunk[0:8])
        w1 = bytes_to_int(chunk[8:16])
        last = blk == blocks - 1
        for i, st in enumerate(S):
            st[0] ^= w0
            st[1] ^= w1
            if last:
                out[i] += (int_to_bytes(st[0], 8)[:min(8, p_lastlen)]
                           + int_to_bytes(st[1], 8)[:max(0, p_lastlen - 8)])
        if not last:
            for i, st in enumerate(S):
                out[i] += int_to_bytes(st[0], 8) + int_to_bytes(st[1], 8)
            S = permutation_pipelined(S, b)[0]

    for st in S:
        st[2] ^= bytes_to_int(key[0:8])
        st[3] ^= bytes_to_int(key[8:16])
    S = permutation_pipelined(S, a)[0]
    for i, st in enumerate(S):
        st[3] ^= bytes_to_int(key[-16:-8])
        st[4] ^= bytes_to_int(key[-8:])
        out[i] += int_to_bytes(st[3], 8) + int_to_bytes(st[4], 8)
    # same output as gen_bits.keystream: ciphertext part only, tag dropped
    return b"".join(part[:nbytes] for part in out)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rounds", type=int, default=8,
                    help="set both a and b to this many rounds (default 8)")
    ap.add_argument("--a", type=int, default=None, help="init/final rounds")
    ap.add_argument("--b", type=int, default=None, help="intermediate rounds")
    ap.add_argument("--streams", type=int, default=8, help="independent streams (default 8)")
    ap.add_argument("--bits", type=int, default=8192, help="bits per stream for --emit (default 8192)")
    ap.add_argument("--emit", default=None, metavar="PATH", help="write a bit file for NIST STS")
    ap.add_argument("--schedule", action="store_true", help="print the cycle table")
    ap.add_argument("--key", default=None, help="16-byte key, hex (default 000102...0f)")
    args = ap.parse_args()

    a = args.a if args.a is not None else args.rounds
    b = args.b if args.b is not None else args.rounds
    for name, v in (("a", a), ("b", b)):
        if not 1 <= v <= 12:
            ap.error(f"--{name} must be between 1 and 12")
    if args.streams < 1:
        ap.error("--streams must be >= 1")
    if args.bits % 8:
        ap.error("--bits must be a multiple of 8")
    key = bytes.fromhex(args.key) if args.key else DEFAULT_KEY
    if len(key) != 16:
        ap.error("--key must be 16 bytes (32 hex digits)")

    print(f"round pipeline: {args.streams} stream(s), a={a} b={b}")
    gain_a = check_permutation(args.streams, a)
    print(f"pipeline depth 2, throughput gain on the a-round permutation: {gain_a:.2f}x")

    if args.schedule:
        print()
        demo = min(args.streams, 4)
        show_schedule([[0] * 5 for _ in range(demo)], min(a, 3))

    if args.emit:
        t0 = time.time()
        data = keystream_pipelined(args.bits // 8, args.streams, a=a, b=b, key=key)
        dt = time.time() - t0
        expected = b"".join(keystream(args.bits // 8, i, a=a, b=b, key=key)
                            for i in range(args.streams))
        if data != expected:
            raise SystemExit("emit check failed: pipelined bits differ from gen_bits")
        with open(args.emit, "wb") as fh:
            fh.write(data)
        print(f"emit check: {args.streams} stream(s) x {args.bits} bits match gen_bits.py")
        print(f"wrote {args.emit} ({len(data)} bytes, {dt:.2f}s)")

    return 0


if __name__ == "__main__":
    sys.exit(main())
