#!/usr/bin/env python3
"""
One sheet with the p-values of a NIST STS test for every (a, b) round pair.

You choose the test, the number of streams and the bits per stream:

    python round_grid.py                                     # Frequency, 1 stream x 1 Mbit
    python round_grid.py --test dft --streams 100 --bits 1000000
    python round_grid.py --test 4 --streams 55 --bits 1000000 --csv runs_test.csv
    python round_grid.py --a-max 12 --b-max 8 --streams 20 --bits 100000

Every combination of init/final rounds `a` (default 12..1) and intermediate
rounds `b` (default 8..1) gets its own keystream, the official NIST STS binary
runs on it, and the result goes into two files:

    pvalues_grid.csv    one row per pair: a, b, test, streams, bits, passed,
                        proportion, p_value_T, min_p, mean_p, p_values, verdict
    pvalues_grid.xlsx   "p-values grid"  rows a, columns b (a single p-value when
                                         streams = 1, otherwise the share passing)
                        "all runs"       the same rows as the csv
                        "every p-value"  one line per p-value

`p_values` holds all p-values of the pair, separated by "; ".
With more than one stream the NIST decision is: proportion >= 0.99 - 3*sqrt(0.99*0.01/streams)
and P_value_T >= 0.0001. With one stream only the p-value itself is meaningful.
"""
import argparse
import csv
import os
import shutil
import sys
import time
import zipfile
from xml.sax.saxutils import escape

from gen_bits import make_bitfile
from run_sweep import (ALPHA, TEST_DIRS, ensure_assess, read_pvalues, resolve_tests,
                       run_assess, uniformity)


# --------------------------------------------------------------------------- xlsx
def _column(index: int) -> str:
    """0 -> A, 25 -> Z, 26 -> AA."""
    out = ""
    index += 1
    while index:
        index, rem = divmod(index - 1, 26)
        out = chr(65 + rem) + out
    return out


def _cell(ref: str, value, bold: bool = False) -> str:
    style = ' s="1"' if bold else ""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return f'<c r="{ref}"{style}><v>{value:.10g}</v></c>'
    return f'<c r="{ref}"{style} t="inlineStr"><is><t>{escape(str(value))}</t></is></c>'


def _sheet(rows: list[list]) -> str:
    body = []
    for r, row in enumerate(rows, start=1):
        cells = "".join(_cell(f"{_column(c)}{r}", value, bold=(r == 1))
                        for c, value in enumerate(row))
        body.append(f'<row r="{r}">{cells}</row>')
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            f'<sheetData>{"".join(body)}</sheetData></worksheet>')


def write_xlsx(path: str, sheets: list[tuple[str, list[list]]]) -> str:
    """Write `sheets` as an .xlsx file. No third-party package is needed."""
    names = "".join(f'<sheet name="{escape(name)}" sheetId="{i}" r:id="rId{i}"/>'
                    for i, (name, _) in enumerate(sheets, start=1))
    workbook = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                f'<sheets>{names}</sheets></workbook>')
    rels = "".join(f'<Relationship Id="rId{i}" '
                   f'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
                   f'Target="worksheets/sheet{i}.xml"/>'
                   for i in range(1, len(sheets) + 1))
    rels += ('<Relationship Id="rId99" '
             'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" '
             'Target="styles.xml"/>')
    workbook_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                     '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                     f'{rels}</Relationships>')
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        + "".join(f'<Override PartName="/xl/worksheets/sheet{i}.xml" '
                  'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
                  for i in range(1, len(sheets) + 1)) +
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        '</Types>')
    styles = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font>'
        '<font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
        '<fills count="1"><fill><patternFill patternType="none"/></fill></fills>'
        '<borders count="1"><border/></borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        '<cellXfs count="2"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
        '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/></cellXfs>'
        '</styleSheet>')
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels",
                    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
                    '</Relationships>')
        zf.writestr("xl/workbook.xml", workbook)
        zf.writestr("xl/_rels/workbook.xml.rels", workbook_rels)
        zf.writestr("xl/styles.xml", styles)
        for i, (_, rows) in enumerate(sheets, start=1):
            zf.writestr(f"xl/worksheets/sheet{i}.xml", _sheet(rows))
    return path


# --------------------------------------------------------------------------- runs
def run_pair(a: int, b: int, streams: int, bits: int, test: int,
             tmpdir: str, timeout: int) -> list[float]:
    """All p-values of one (a, b) pair."""
    bin_path = os.path.join(tmpdir, f"bits_a{a}b{b}.bin")
    make_bitfile(bin_path, streams, bits, a=a, b=b)
    run_assess(bin_path, streams, bits, test, timeout)
    values = read_pvalues(test)
    os.remove(bin_path)
    if not values:
        raise SystemExit(f"assess gave no p-value for a={a} b={b}")
    return values


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--test", nargs="+", default=["frequency"], metavar="TEST",
                    help="one test, by name or menu number 1..15 (default: frequency). "
                         "Names: frequency, blockfrequency, cusum, runs, longestrun, rank, dft, "
                         "nonoverlapping, overlapping, universal, apen, randomexcursions, "
                         "rexvar, serial, linearcomplexity")
    ap.add_argument("--streams", type=int, default=1, help="streams per pair (default 1)")
    ap.add_argument("--bits", type=int, default=1_000_000, help="bits per stream (default 1000000)")
    ap.add_argument("--a-min", type=int, default=1, help="smallest a (default 1)")
    ap.add_argument("--a-max", type=int, default=12, help="largest a (default 12)")
    ap.add_argument("--b-min", type=int, default=1, help="smallest b (default 1)")
    ap.add_argument("--b-max", type=int, default=8, help="largest b (default 8)")
    ap.add_argument("--timeout", type=int, default=1800, help="per-assess timeout, seconds")
    ap.add_argument("--csv", default="pvalues_grid.csv", help="csv path (default pvalues_grid.csv)")
    ap.add_argument("--xlsx", default="pvalues_grid.xlsx",
                    help="xlsx path (default pvalues_grid.xlsx); '' writes no xlsx")
    ap.add_argument("--tmp", default="_tmp_grid", help="folder for the temporary .bin files")
    args = ap.parse_args()

    if args.bits % 8:
        raise SystemExit("--bits must be a multiple of 8")
    if args.streams < 1:
        raise SystemExit("--streams must be at least 1")
    if args.a_min > args.a_max or args.b_min > args.b_max:
        raise SystemExit("min must not be greater than max")

    test = resolve_tests(args.test)[0]     # one test per sheet
    test_name = TEST_DIRS[test]
    ensure_assess()
    os.makedirs(args.tmp, exist_ok=True)

    a_values = list(range(args.a_max, args.a_min - 1, -1))   # 12, 11, ... 1
    b_values = list(range(args.b_max, args.b_min - 1, -1))   # 8, 7, ... 1
    total = len(a_values) * len(b_values)
    threshold = 0.99 - 3 * (0.99 * 0.01 / args.streams) ** 0.5
    print(f"{total} round pairs (a {args.a_max}..{args.a_min}, b {args.b_max}..{args.b_min}), "
          f"test #{test} {test_name}, {args.streams} stream(s) x {args.bits} bits, alpha = {ALPHA}")

    results: dict[tuple[int, int], list[float]] = {}
    done = 0
    t_all = time.time()
    for a in a_values:
        for b in b_values:
            t0 = time.time()
            values = run_pair(a, b, args.streams, args.bits, test, args.tmp, args.timeout)
            results[(a, b)] = values
            done += 1
            passed = sum(1 for p in values if p >= ALPHA)
            prop = passed / len(values)
            p_t = uniformity(values)
            ok = prop >= threshold and p_t >= 0.0001
            print(f"[{done:>3}/{total}] a={a:>2} b={b:>2}  p = "
                  f"{' '.join(f'{p:.6f}' for p in values[:5])}"
                  f"{' ...' if len(values) > 5 else ''}  pass {passed}/{len(values)}  "
                  f"{'PASS' if ok else 'FAIL'}  ({time.time() - t0:.0f}s)", flush=True)
    print(f"done in {time.time() - t_all:.0f}s")

    # ---- csv: one row per round pair ---------------------------------------
    header = ["a", "b", "test", "streams", "bits", "passed", "proportion",
              "p_value_T", "min_p", "mean_p", "p_values", "verdict"]
    rows = []
    for a in a_values:
        for b in b_values:
            values = results[(a, b)]
            passed = sum(1 for p in values if p >= ALPHA)
            prop = passed / len(values)
            p_t = uniformity(values)
            rows.append([a, b, test_name, args.streams, args.bits, passed,
                         round(prop, 4), round(p_t, 6),
                         round(min(values), 6),
                         round(sum(values) / len(values), 6),
                         "; ".join(f"{p:.6f}" for p in values),
                         "PASS" if (prop >= threshold and p_t >= 0.0001) else "FAIL"])
    with open(args.csv, "w", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(header)
        writer.writerows(rows)
    print(f"wrote {args.csv}")

    # ---- xlsx --------------------------------------------------------------
    if args.xlsx:
        single = args.streams == 1
        grid = [["a \\ b"] + [f"b={b}" for b in b_values]]
        for a in a_values:
            cells = []
            for b in b_values:
                values = results[(a, b)]
                cells.append(round(values[0], 6) if single
                             else round(sum(1 for p in values if p >= ALPHA) / len(values), 4))
            grid.append([f"a={a}"] + cells)
        grid.append([])
        grid.append([f"{test_name} test (NIST STS 2.1.2), {args.streams} stream(s) x {args.bits} "
                     f"bits per pair, alpha = {ALPHA}. Cell = "
                     f"{'p-value' if single else 'share of p-values >= alpha'}; "
                     f"PASS needs share >= {threshold:.4f} and P_value_T >= 0.0001"])

        every = [["a", "b", "stream", "p_value"]]
        for a in a_values:
            for b in b_values:
                for i, p in enumerate(results[(a, b)], start=1):
                    every.append([a, b, i, round(p, 6)])

        write_xlsx(args.xlsx, [("p-values grid", grid), ("all runs", [header] + rows),
                               ("every p-value", every)])
        print(f"wrote {args.xlsx}")

    shutil.rmtree(args.tmp, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
