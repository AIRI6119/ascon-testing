#!/usr/bin/env python3
"""
End-to-end pipeline: reduced-round Ascon-AEAD128 -> official NIST SP 800-22 suite.

One command runs every stage and leaves one row per round count in a CSV:

    python pipeline.py                            # standard + a=b=12..1, 100 x 1 Mbit, Frequency
    python pipeline.py --rounds 12,8 : 10,8 : 6,4 --streams 20 --bits 1000000 --outdir runs
                                                  # compare explicit (a, b) pairs
    python pipeline.py --rounds 12,8 8,8 4,4      # spaces work too
    python pipeline.py --test dft --streams 20    # choose the test by name
    python pipeline.py --test frequency runs lc  # several tests, one row each

Stages (each one is importable, so it can be rerun on its own):

    1  configure    parse_rounds()                list of (label, a, b)
    2  generate     gen_bits.make_bitfile()       runs/bits_<label>.bin      keystream, streams x bits
    3  run the STS  run_assess()                  experiments/AlgorithmTesting/...  (official C binary)
    4  extract      read_pvalues()                one p-value per stream
    5  statistics   proportion passing + P-value_T (uniformity chi-square)
    6  persist      runs/results.csv, runs/<test>_<label>_pvalues.txt,
                    runs/<test>_<label>_finalAnalysisReport.txt

Notes on the two details that make it robust:
    * `assess` is menu-driven, so its answers are written to a file and fed on
      stdin; its stdout is discarded because a starved `assess` loops forever
      printing prompts, and is additionally guarded by a timeout.
    * stage 2 is skipped when the .bin already has the expected size, so extra
      tests on the same sample cost seconds instead of regenerating the bits.
"""
import argparse
import csv
import os
import shutil
import sys
import time

from gen_bits import KEY as DEFAULT_KEY, make_bitfile
from run_sweep import (ALPHA, DEFAULT_ROUNDS, RESULTS, SUBTESTS, TEST_DIRS, parse_rounds,
                       read_pvalues, resolve_tests, run_assess, uniformity)

BASE = os.path.dirname(os.path.abspath(__file__))
ASSESS = os.path.join(BASE, "sts-2.1.2", "assess.exe")


def fmt_pvalues(values: list[float], limit: int = 8) -> str:
    """Compact rendering of the extracted p-values for the console table."""
    if len(values) <= limit:
        return " ".join(f"{p:.4f}" for p in values)
    return f"{min(values):.4f}..{max(values):.4f}"


def run_pipeline(a: int, b: int, streams: int, bits: int, test: int,
                 outdir: str, timeout: int, label: str | None = None) -> dict:
    """Stages 2-6 for one round count. Returns the result row."""
    label = label or (f"r={a}" if a == b else f"a{a}b{b}")
    test_name = TEST_DIRS[test]
    os.makedirs(outdir, exist_ok=True)

    # --- stage 2: keystream -> bit file -------------------------------------
    bin_path = os.path.join(outdir, f"bits_{label.replace('=', '')}_a{a}b{b}.bin")
    expected = streams * (bits // 8)
    if os.path.exists(bin_path) and os.path.getsize(bin_path) == expected:
        gen_s = 0.0
    else:
        t0 = time.time()
        make_bitfile(bin_path, streams, bits, a=a, b=b)
        gen_s = time.time() - t0

    # --- stage 3: run the official suite ------------------------------------
    run_assess(bin_path, streams, bits, test, timeout)

    # --- stage 4: extract the p-values --------------------------------------
    pvalues = read_pvalues(test)
    if not pvalues:
        raise SystemExit(f"assess produced no p-values for a={a} b={b}")

    # archive this round's raw p-values and the official summary table
    stamp = f"{test_name}_{label}"
    shutil.copyfile(os.path.join(RESULTS, test_name, "results.txt"),
                    os.path.join(outdir, f"{stamp}_pvalues.txt"))
    report = os.path.join(RESULTS, "finalAnalysisReport.txt")
    if os.path.exists(report):
        shutil.copyfile(report, os.path.join(outdir, f"{stamp}_finalAnalysisReport.txt"))

    # --- stage 5: statistics ------------------------------------------------
    # Some tests return k p-values per stream (non-overlapping: 148 templates,
    # random excursions: 8 states, ...). They are interleaved, so split by stride
    # and judge every subtest separately; the row reports the worst one.
    k = SUBTESTS.get(test, 1)
    per_stream = len(pvalues) // k
    series = [pvalues[i::k] for i in range(k)] if k > 1 else [pvalues]
    threshold = 0.99 - 3 * (0.99 * 0.01 / max(per_stream, 1)) ** 0.5
    judged = [(sum(1 for p in s if p >= ALPHA) / len(s), uniformity(s)) for s in series]
    failing = [i for i, (prop, pt) in enumerate(judged) if prop < threshold or pt < 0.0001]
    proportion = min(prop for prop, _ in judged)
    p_t = min(pt for _, pt in judged)
    passed = round(proportion * per_stream)
    ok = not failing

    # --- stage 6: persist ---------------------------------------------------
    return dict(label=label, a=a, b=b, test=test_name, streams=per_stream,
                subtests=k, failing_subtests=len(failing),
                bits=bits, alpha=ALPHA, passed=passed,
                p_values=fmt_pvalues(pvalues),
                proportion=round(proportion, 4), p_value_T=round(p_t, 6),
                min_p=round(min(pvalues), 6),
                mean_p=round(sum(pvalues) / len(pvalues), 6),
                threshold=round(threshold, 4), verdict="PASS" if ok else "FAIL",
                key=DEFAULT_KEY.hex(), gen_seconds=round(gen_s, 1))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--test", nargs="+", default=None, metavar="TEST",
                    help="test(s) by name or menu number 1..15, e.g. frequency, dft, lc, "
                         "or several: 'frequency runs dft' (default: frequency)")
    ap.add_argument("--rounds", nargs="+", default=None, metavar="SPEC",
                    help="a,b pairs separated by ':' or spaces, e.g. 12,8:10,8:6,4; "
                         "'standard' = 12,8; a bare number N = N,N (default: standard:12:...:1)")
    ap.add_argument("--streams", type=int, default=100, help="streams per round count (default 100)")
    ap.add_argument("--bits", type=int, default=1_000_000, help="bits per stream (default 1000000)")
    ap.add_argument("--outdir", default="runs", help="output directory (default runs)")
    ap.add_argument("--csv", default=None, help="csv path (default <outdir>/results.csv)")
    ap.add_argument("--timeout", type=int, default=1800, help="per-assess timeout in seconds")
    args = ap.parse_args()

    if not os.path.exists(ASSESS):
        raise SystemExit(f"{ASSESS} not found -- build the suite first:\n"
                         f"  cd sts-2.1.2 && mkdir -p obj && mingw32-make CC=gcc")
    if args.bits % 8:
        raise SystemExit("--bits must be a multiple of 8")

    tests = resolve_tests(args.test) if args.test else [1]
    configs = parse_rounds(" ".join(args.rounds) if args.rounds else DEFAULT_ROUNDS)
    csv_path = args.csv or os.path.join(args.outdir, "results.csv")
    print(f"pipeline: {len(configs)} round count(s), {args.streams} streams x {args.bits} bits, "
          f"test(s) {', '.join(TEST_DIRS[t] for t in tests)}, alpha = {ALPHA}")
    if args.streams < 55:
        print(f"note: {args.streams} streams is below the 55 NIST recommends for the "
              f"uniformity check -- P_T is not meaningful here")
    print(f"{'rounds':>9} {'a':>3} {'b':>3} {'test':<22} {'pass':>10} {'p-values':>20} "
          f"{'proportion':>11} {'P_T':>9} {'mean p':>9}  verdict")
    print("-" * 117)

    rows = []
    for test in tests:
        for label, a, b in configs:
            row = run_pipeline(a, b, args.streams, args.bits, test,
                               args.outdir, args.timeout, label)
            rows.append(row)
            note = (f"  ({row['subtests']} subtests, {row['failing_subtests']} failing)"
                    if row["subtests"] > 1 else "")
            print(f"{row['label']:>9} {a:>3} {b:>3} {row['test']:<22} "
                  f"{row['passed']:>4}/{row['streams']:<5} "
                  f"{row['p_values']:>20} {row['proportion']:>11.3f} "
                  f"{row['p_value_T']:>9.4f} {row['mean_p']:>9.4f}  "
                  f"{row['verdict']}{note}")

    with open(csv_path, "w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    print("-" * 84)
    print(f"csv           : {csv_path}")
    print(f"bit files     : {args.outdir}/bits_*.bin")
    print("raw p-values  : " + ", ".join(f"{args.outdir}/{TEST_DIRS[t]}_*_pvalues.txt" for t in tests))
    print("official table: " + ", ".join(f"{args.outdir}/{TEST_DIRS[t]}_*_finalAnalysisReport.txt" for t in tests))
    print(f"pass rule     : proportion >= {rows[0]['threshold']:.4f} and P_T >= 0.0001 "
          f"({rows[0]['streams']} streams)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
