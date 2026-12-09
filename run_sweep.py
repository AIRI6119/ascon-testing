#!/usr/bin/env python3
"""
Reduced-round Ascon-AEAD128 vs. the official NIST SP 800-22 suite (STS 2.1.2).

For every round count in the list this script:
  1. writes a bit file      bits/<label>.bin   (streams x bits, from gen_bits.py)
  2. runs the NIST `assess` binary non-interactively, with ONE test enabled
  3. reads experiments/AlgorithmTesting/<Test>/results.txt  (one p-value per stream)
  4. computes the proportion passing and the uniformity P-value_T of those p-values
and finally prints a table and writes sweep_results.csv.

    python run_sweep.py                      # standard + r=12..1, 100 x 1 Mbit
    python run_sweep.py --test 1 --streams 100
    python run_sweep.py --rounds standard,6,4,2,1 --streams 10 --bits 131072
    python run_sweep.py --test 7             # Discrete Fourier Transform instead
    python run_sweep.py --test 15            # Linear Complexity instead

`assess` is menu-driven: answers are fed from a file, and its stdout is sent to
/dev/null on purpose -- if it runs out of answers it loops forever reprinting
its prompts, so never leave it reading from a stream that can end early.
"""
import argparse
import csv
import os
import re
import shutil
import subprocess
import sys
import time

from gen_bits import make_bitfile
from test_ascon import igamc  # regularized upper incomplete gamma, as in SP 800-22

BASE = os.path.dirname(os.path.abspath(__file__))
STS = os.path.join(BASE, "sts-2.1.2")
RESULTS = os.path.join(STS, "experiments", "AlgorithmTesting")

# `assess` is a compiled C program, so it is not in the repo (see .gitignore).
# A fresh download must build it once; ensure_assess() does that on first use.
ASSESS_NAMES = ("assess.exe", "assess")
MAKE_NAMES = ("mingw32-make", "make", "gmake")
CC_NAMES = ("gcc", "cc", "clang", "x86_64-w64-mingw32-gcc")


def assess_path() -> str:
    """Path of the built binary: assess.exe on Windows, assess on Linux/macOS."""
    for name in ASSESS_NAMES:
        path = os.path.join(STS, name)
        if os.path.exists(path):
            return path
    return os.path.join(STS, ASSESS_NAMES[0])


ASSESS = assess_path()


def _which(names: tuple[str, ...]) -> str | None:
    """First tool from `names` that is on PATH, or None."""
    for name in names:
        found = shutil.which(name)
        if found:
            return found
    return None


def ensure_assess(timeout: int = 600) -> str:
    """Return the assess binary path, building it from src/ when it is missing."""
    if os.path.exists(assess_path()):
        return assess_path()
    make = _which(MAKE_NAMES)
    cc = _which(CC_NAMES)
    if not make or not cc:
        missing = "make" if not make else "a C compiler (gcc or clang)"
        raise SystemExit(
            f"{assess_path()} is missing, and this machine cannot build it: no {missing} "
            f"was found on PATH.\n"
            f"The NIST suite is C code, so it must be compiled once on each machine.\n"
            f"Install MinGW-w64 + make (on Windows: 'winget install MSYS2.MSYS2' or Git for "
            f"Windows for make), then run:\n"
            f"  cd {STS}\n"
            f"  mkdir obj\n"
            f"  {os.path.basename(make) if make else 'mingw32-make'} "
            f"CC={os.path.basename(cc) if cc else 'gcc'}")
    os.makedirs(os.path.join(STS, "obj"), exist_ok=True)
    print(f"assess is not built yet -- compiling it once with {make} ({cc}) ...", flush=True)
    try:
        build = subprocess.run([make, f"CC={cc}"], cwd=STS, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, text=True, errors="replace",
                               timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        raise SystemExit(f"building assess timed out after {timeout}s")
    if build.returncode != 0 or not os.path.exists(assess_path()):
        tail = "\n".join((build.stdout or "").strip().splitlines()[-15:])
        raise SystemExit(f"could not build {assess_path()} (make exit {build.returncode}):\n{tail}")
    print(f"built {assess_path()}", flush=True)
    return assess_path()

# Tests that report more than one p-value per stream: results.txt holds
# `streams x k` values, interleaved stream-major (all k for stream 1, then stream 2, ...).
SUBTESTS = {8: 148, 12: 8, 13: 18, 14: 2}

# Names accepted by --test, so a test can be chosen by name instead of menu number.
TEST_NAMES = {
    "frequency": 1, "monobit": 1, "freq": 1,
    "blockfrequency": 2, "blockfreq": 2, "block": 2,
    "cusum": 3, "cumulativesums": 3,
    "runs": 4,
    "longestrun": 5, "longest": 5, "longestrunofones": 5,
    "rank": 6, "matrixrank": 6,
    "dft": 7, "fft": 7, "spectral": 7, "discretefouriertransform": 7,
    "nonoverlapping": 8, "nonoverlappingtemplate": 8, "nonperiodic": 8,
    "overlapping": 9, "overlappingtemplate": 9,
    "universal": 10, "maurer": 10, "universalstatistical": 10,
    "apen": 11, "approximateentropy": 11,
    "randomexcursions": 12, "excursions": 12,
    "rexvar": 13, "randomexcursionsvariant": 13,
    "serial": 14,
    "linearcomplexity": 15, "lc": 15,
}


def resolve_tests(values: list[str]) -> list[int]:
    """['frequency','dft'] or ['1','7'] -> [1, 7], order preserved, duplicates removed."""
    out = []
    for value in values:
        key = value.strip().lower().replace("_", "").replace("-", "")
        if key.isdigit():
            test = int(key)
            if test not in TEST_DIRS:
                raise SystemExit(f"test number out of range: {value} (must be 1..15)")
        elif key in TEST_NAMES:
            test = TEST_NAMES[key]
        else:
            raise SystemExit(f"unknown test {value!r}. Give a number 1..15 or a name like "
                             f"frequency, runs, dft, rank, serial, linearcomplexity")
        if test not in out:
            out.append(test)
    return out


# assess menu number -> results directory name in experiments/AlgorithmTesting
TEST_DIRS = {
    1: "Frequency", 2: "BlockFrequency", 3: "CumulativeSums", 4: "Runs",
    5: "LongestRun", 6: "Rank", 7: "FFT", 8: "NonOverlappingTemplate",
    9: "OverlappingTemplate", 10: "Universal", 11: "ApproximateEntropy",
    12: "RandomExcursions", 13: "RandomExcursionsVariant", 14: "Serial",
    15: "LinearComplexity",
}
ALPHA = 0.01

# Tests whose block/pattern length can be tuned ask one extra question:
# "Select Test (0 to continue):" -- answer 0 to keep NIST's defaults.
PARAMETERIZED = {2, 8, 9, 11, 14, 15}


DEFAULT_ROUNDS = "standard:12:11:10:9:8:7:6:5:4:3:2:1"


def parse_rounds(spec: str) -> list[tuple[str, int, int]]:
    """Parse a round-count spec into [(label, a, b), ...].

    Groups are separated by ':' or whitespace; a group is either an (a, b)
    pair written with a comma, or a single value:

        '12,8 : 10,8 : 6,4'  -> a12b8, a10b8, a6b4   (init/final rounds, intermediate rounds)
        'standard'           -> 12,8 (the real Ascon-AEAD128)
        '6'                  -> a=6, b=6  (same as '6,6')
        'r6'                 -> a=6, b=6   (same as '6')
    """
    out = []
    for group in [g for g in re.split(r"[:\s]+", spec.strip()) if g]:
        parts = [p for p in group.split(",") if p != ""]
        low = group.lower()
        if len(parts) == 1:
            if low in ("standard", "std", "s"):
                out.append(("standard", 12, 8))
            elif low.startswith("r") and low[1:].isdigit():
                r = int(low[1:])
                out.append((f"r={r}", r, r))
            elif low.isdigit():
                r = int(low)
                out.append((f"r={r}", r, r))
            else:
                raise SystemExit(f"cannot parse --rounds entry {group!r}: "
                                 f"use a,b pairs like '12,8:10,8', or a single number")
        elif len(parts) == 2:
            try:
                a, b = int(parts[0]), int(parts[1])
            except ValueError:
                raise SystemExit(f"cannot parse --rounds pair {group!r}: both values must be integers")
            label = "standard" if (a, b) == (12, 8) else (f"r={a}" if a == b else f"a{a}b{b}")
            out.append((label, a, b))
        else:
            raise SystemExit(f"cannot parse --rounds entry {group!r}: "
                             f"expected one value or an a,b pair")
    for label, a, b in out:
        if not (1 <= a <= 12 and 1 <= b <= 12):
            raise SystemExit(f"round counts must be 1..12 (got a={a} b={b} for {label})")
    return out


def run_assess(bin_path: str, streams: int, bits: int, test: int, timeout: int) -> None:
    """Run assess with only test #`test` enabled, stdin from a file of answers."""
    binary = ensure_assess()
    local = os.path.join(STS, os.path.basename(bin_path))
    shutil.copyfile(bin_path, local)

    # assess opens experiments/AlgorithmTesting/<Test>/results.txt but never
    # creates that folder (it only prints "THE OUTPUT DIRECTORY DOES NOT EXIST"),
    # so a fresh clone fails until the folder is made here.
    os.makedirs(os.path.join(RESULTS, TEST_DIRS[test]), exist_ok=True)

    flags = "".join("1" if i == test else "0" for i in range(1, 16))
    answers = os.path.join(STS, "_answers.txt")
    extra = "0\n" if test in PARAMETERIZED else ""
    with open(answers, "w", newline="\n") as fh:
        fh.write(f"0\n{os.path.basename(local)}\n0\n{flags}\n{extra}{streams}\n1\n")

    with open(answers, "r") as fin:
        try:
            subprocess.run([binary, str(bits)], cwd=STS, stdin=fin,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=timeout, check=False)
        except subprocess.TimeoutExpired:
            raise SystemExit(f"assess timed out after {timeout}s (wrong answer sequence?)")

    os.remove(local)


def read_pvalues(test: int) -> list[float]:
    path = os.path.join(RESULTS, TEST_DIRS[test], "results.txt")
    if not os.path.exists(path):
        raise SystemExit(f"assess produced no results file: {path}")
    vals = []
    with open(path, "r") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                vals.append(float(line))
            except ValueError:
                pass
    return vals


def uniformity(pvalues: list[float], bins: int = 10) -> float:
    """SP 800-22 uniformity of p-values: chi-square over `bins` bins, P-value_T."""
    m = len(pvalues)
    expected = m / bins
    counts = [0] * bins
    for p in pvalues:
        counts[min(int(p * bins), bins - 1)] += 1
    chi2 = sum((c - expected) ** 2 / expected for c in counts)
    return igamc((bins - 1) / 2.0, chi2 / 2.0)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--test", type=int, default=1, choices=sorted(TEST_DIRS),
                    help="assess menu number of the test to run (default 1 = Frequency)")
    ap.add_argument("--rounds", nargs="+", default=None, metavar="SPEC",
                    help="a,b pairs separated by ':' or spaces, e.g. 12,8:10,8:6,4; "
                         "'standard' = 12,8; a bare number N = N,N (default: standard:12:...:1)")
    ap.add_argument("--streams", type=int, default=100, help="streams per round count (default 100)")
    ap.add_argument("--bits", type=int, default=1_000_000, help="bits per stream (default 1000000)")
    ap.add_argument("--csv", default="sweep_results.csv", help="csv output path")
    ap.add_argument("--bitsdir", default="bits", help="directory for the .bin files")
    ap.add_argument("--keep-bins", action="store_true", default=True,
                    help="keep the .bin files (default: keep)")
    ap.add_argument("--timeout", type=int, default=1800, help="per-assess timeout, seconds")
    args = ap.parse_args()

    ensure_assess()
    os.makedirs(args.bitsdir, exist_ok=True)

    configs = parse_rounds(" ".join(args.rounds) if args.rounds else DEFAULT_ROUNDS)
    test_name = TEST_DIRS[args.test]
    print(f"NIST STS 2.1.2 | test #{args.test} {test_name} | "
          f"{args.streams} streams x {args.bits} bits | alpha = {ALPHA}")
    print(f"{'rounds':>9} {'a':>3} {'b':>3} {'pass':>10} {'proportion':>11} "
          f"{'P_T':>9} {'min p':>9} {'mean p':>9}  verdict")
    print("-" * 92)

    rows = []
    threshold = 0.99 - 3 * (0.99 * 0.01 / max(args.streams, 1)) ** 0.5
    for label, a, b in configs:
        t0 = time.time()
        bin_path = os.path.join(args.bitsdir, f"bits_{label.replace('=', '')}_a{a}b{b}.bin")
        if not os.path.exists(bin_path) or os.path.getsize(bin_path) != args.streams * (args.bits // 8):
            make_bitfile(bin_path, args.streams, args.bits, a=a, b=b)
        gen_s = time.time() - t0

        run_assess(bin_path, args.streams, args.bits, args.test, args.timeout)
        pvals = read_pvalues(args.test)
        if not pvals:
            raise SystemExit(f"no p-values parsed for {label}")

        passed = sum(1 for p in pvals if p >= ALPHA)
        prop = passed / len(pvals)
        p_t = uniformity(pvals)
        ok = (prop >= threshold) and (p_t >= 0.0001)
        row = dict(label=label, a=a, b=b, streams=len(pvals), bits=args.bits,
                   passed=passed, proportion=round(prop, 4),
                   p_value_T=round(p_t, 6), min_p=round(min(pvals), 6),
                   mean_p=round(sum(pvals) / len(pvals), 6),
                   verdict="PASS" if ok else "FAIL",
                   gen_seconds=round(gen_s, 1))
        rows.append(row)
        print(f"{label:>9} {a:>3} {b:>3} {passed:>4}/{len(pvals):<5} {prop:>11.3f} "
              f"{p_t:>9.4f} {min(pvals):>9.4f} {row['mean_p']:>9.4f}  {row['verdict']}"
              f"   ({gen_s:.0f}s gen)")

        if args.keep_bins:
            keep = os.path.join(args.bitsdir, f"{test_name}_{label}_results.txt")
            shutil.copyfile(os.path.join(RESULTS, test_name, "results.txt"), keep)

    with open(args.csv, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    print("-" * 92)
    print(f"wrote {args.csv} and per-round p-value files in {args.bitsdir}/")
    print(f"pass threshold for {args.streams} streams: proportion >= {threshold:.4f}, P_T >= 0.0001")
    return 0


if __name__ == "__main__":
    sys.exit(main())
