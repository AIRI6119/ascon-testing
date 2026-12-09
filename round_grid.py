#!/usr/bin/env python3
"""
Frequency-test p-value for every (a, b) round pair, as one Excel sheet.

Every combination of init/final rounds `a` (default 12..1) and intermediate
rounds `b` (default 8..1) gets one keystream, the official NIST STS Frequency
test runs on it, and the p-value goes into a grid: rows = a, columns = b.

    python round_grid.py                                  # 12..1 x 8..1, 1 stream x 1 Mbit
    python round_grid.py --streams 1 --bits 1000000       # same, written out
    python round_grid.py --a-max 12 --b-max 8 --out sheet.xlsx

Outputs:
    pvalues_grid.xlsx   two sheets: "p-values grid" (rows a, columns b) and "all runs"
    pvalues_grid.csv    the same data in long form (a, b, p-value, verdict)

One stream per pair means the sheet shows a single p-value per pair; the NIST
proportion and uniformity numbers need 55+ streams and are not reported here.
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
from run_sweep import ALPHA, TEST_DIRS, ensure_assess, read_pvalues, run_assess

TEST = 1                 # assess menu number 1 = Frequency
TEST_NAME = TEST_DIRS[TEST]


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


CONTENT_TYPES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
    + "".join(f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
              for i in (1, 2)) +
    '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
    '</Types>'
)

ROOT_RELS = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
    '</Relationships>'
)

STYLES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
    '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font>'
    '<font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
    '<fills count="1"><fill><patternFill patternType="none"/></fill></fills>'
    '<borders count="1"><border/></borders>'
    '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
    '<cellXfs count="2"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
    '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/></cellXfs>'
    '</styleSheet>'
)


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
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", CONTENT_TYPES)
        zf.writestr("_rels/.rels", ROOT_RELS)
        zf.writestr("xl/workbook.xml", workbook)
        zf.writestr("xl/_rels/workbook.xml.rels", workbook_rels)
        zf.writestr("xl/styles.xml", STYLES)
        for i, (_, rows) in enumerate(sheets, start=1):
            zf.writestr(f"xl/worksheets/sheet{i}.xml", _sheet(rows))
    return path


# --------------------------------------------------------------------------- runs
def run_pair(a: int, b: int, streams: int, bits: int, tmpdir: str, timeout: int) -> float:
    """Frequency-test p-value for one (a, b) pair, using `streams` streams."""
    bin_path = os.path.join(tmpdir, f"bits_a{a}b{b}.bin")
    make_bitfile(bin_path, streams, bits, a=a, b=b)
    run_assess(bin_path, streams, bits, TEST, timeout)
    values = read_pvalues(TEST)
    os.remove(bin_path)
    if not values:
        raise SystemExit(f"assess gave no p-value for a={a} b={b}")
    return values[0]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--a-min", type=int, default=1, help="smallest a (default 1)")
    ap.add_argument("--a-max", type=int, default=12, help="largest a (default 12)")
    ap.add_argument("--b-min", type=int, default=1, help="smallest b (default 1)")
    ap.add_argument("--b-max", type=int, default=8, help="largest b (default 8)")
    ap.add_argument("--streams", type=int, default=1, help="streams per pair (default 1)")
    ap.add_argument("--bits", type=int, default=1_000_000, help="bits per stream (default 1000000)")
    ap.add_argument("--timeout", type=int, default=1800, help="per-assess timeout, seconds")
    ap.add_argument("--out", default="pvalues_grid.xlsx", help="xlsx path (default pvalues_grid.xlsx)")
    ap.add_argument("--tmp", default="_tmp_grid", help="folder for the temporary .bin files")
    args = ap.parse_args()

    if args.bits % 8:
        raise SystemExit("--bits must be a multiple of 8")
    if args.a_min > args.a_max or args.b_min > args.b_max:
        raise SystemExit("min must not be greater than max")

    ensure_assess()
    os.makedirs(args.tmp, exist_ok=True)

    a_values = list(range(args.a_max, args.a_min - 1, -1))   # 12, 11, ... 1
    b_values = list(range(args.b_max, args.b_min - 1, -1))   # 8, 7, ... 1
    total = len(a_values) * len(b_values)
    print(f"{total} round pairs (a {args.a_max}..{args.a_min}, b {args.b_max}..{args.b_min}), "
          f"{TEST_NAME} test, {args.streams} stream(s) x {args.bits} bits, alpha = {ALPHA}")

    results: dict[tuple[int, int], float] = {}
    done = 0
    t_all = time.time()
    for a in a_values:
        for b in b_values:
            t0 = time.time()
            p = run_pair(a, b, args.streams, args.bits, args.tmp, args.timeout)
            results[(a, b)] = p
            done += 1
            print(f"[{done:>3}/{total}] a={a:>2} b={b:>2}  p = {p:.6f}  "
                  f"{'PASS' if p >= ALPHA else 'FAIL'}  ({time.time() - t0:.0f}s)", flush=True)
    print(f"done in {time.time() - t_all:.0f}s")

    # grid sheet: rows a, columns b
    grid = [["a \\ b"] + [f"b={b}" for b in b_values]]
    for a in a_values:
        grid.append([f"a={a}"] + [round(results[(a, b)], 6) for b in b_values])
    grid.append([])
    grid.append([f"Frequency test (NIST STS 2.1.2), {args.streams} stream x {args.bits} bits "
                 f"per pair, alpha = {ALPHA}; PASS = p >= {ALPHA}"])

    long_rows = [["a", "b", "test", "streams", "bits", "p_value", "verdict"]]
    for a in a_values:
        for b in b_values:
            p = results[(a, b)]
            long_rows.append([a, b, TEST_NAME, args.streams, args.bits,
                              round(p, 6), "PASS" if p >= ALPHA else "FAIL"])

    write_xlsx(args.out, [("p-values grid", grid), ("all runs", long_rows)])
    csv_path = os.path.splitext(args.out)[0] + ".csv"
    with open(csv_path, "w", newline="") as fh:
        csv.writer(fh).writerows(long_rows)
    shutil.rmtree(args.tmp, ignore_errors=True)
    print(f"wrote {args.out} and {csv_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
