"""Check the SP 800-22 p-value formulas by hand against the STS binary."""
import math
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from gen_bits import make_bitfile
from run_sweep import run_assess, read_pvalues, ensure_assess
from test_ascon import igamc

N_BITS = 1_000_000
tmp = tempfile.mkdtemp()
bin_path = os.path.join(tmp, "bits.bin")
make_bitfile(bin_path, 1, N_BITS, a=1, b=1)
raw = open(bin_path, "rb").read()
bits = [(byte >> (7 - i)) & 1 for byte in raw for i in range(8)]
n = len(bits)
print(f"n = {n} bits, ones = {sum(bits)}")

def normal_cdf(x):
    return 0.5 * math.erfc(-x / math.sqrt(2.0))

# ---- 1. Frequency (monobit) ------------------------------------------------
s_n = sum(2 * b - 1 for b in bits)
s_obs = abs(s_n) / math.sqrt(n)
p_freq = math.erfc(s_obs / math.sqrt(2.0))
print(f"\n[1] Frequency: S_n = {s_n}, S_obs = {s_obs:.6f}, p = {p_freq:.6f}")

# ---- 2. Block frequency, M = 128 ------------------------------------------
M = 128
N = n // M
chi2 = 4.0 * M * sum((sum(bits[i * M:(i + 1) * M]) / M - 0.5) ** 2 for i in range(N))
p_block = igamc(N / 2.0, chi2 / 2.0)
print(f"[2] BlockFrequency: M = {M}, N = {N}, chi2 = {chi2:.4f}, p = {p_block:.6f}")

# ---- 3. Cumulative sums ----------------------------------------------------
S = sup = inf = 0
z = zrev = 0
for b in bits:
    S += 1 if b else -1
    if S > sup:
        sup += 1
    if S < inf:
        inf -= 1
    z = sup if sup > -inf else -inf
    zrev = sup - S if sup - S > S - inf else S - inf

def cusum_p(z):
    q = n // z
    s1 = 0.0
    for k in range(int((-q + 1) / 4), int((q - 1) / 4) + 1):
        s1 += normal_cdf((4 * k + 1) * z / math.sqrt(n)) - normal_cdf((4 * k - 1) * z / math.sqrt(n))
    s2 = 0.0
    for k in range(int((-q - 3) / 4), int((q - 1) / 4) + 1):
        s2 += normal_cdf((4 * k + 3) * z / math.sqrt(n)) - normal_cdf((4 * k + 1) * z / math.sqrt(n))
    return 1.0 - s1 + s2

p_cusum_f, p_cusum_r = cusum_p(z), cusum_p(zrev)
print(f"[3] CumulativeSums: z = {z}, zrev = {zrev}, p = {p_cusum_f:.6f}, {p_cusum_r:.6f}")

# ---- 4. Runs ---------------------------------------------------------------
pi = sum(bits) / n
V = 1 + sum(1 for i in range(1, n) if bits[i] != bits[i - 1])
arg = abs(V - 2.0 * n * pi * (1 - pi)) / (2.0 * pi * (1 - pi) * math.sqrt(2 * n))
p_runs = math.erfc(arg)
print(f"[4] Runs: pi = {pi:.6f}, V = {V}, arg = {arg:.6f}, p = {p_runs:.6f}")

# ---- 5. Longest run of ones, M = 10000 ------------------------------------
M, K = 10000, 6
N = n // M
Vc = [10, 11, 12, 13, 14, 15, 16]
pic = [0.0882, 0.2092, 0.2483, 0.1933, 0.1208, 0.0675, 0.0727]
nu = [0] * 7
for i in range(N):
    run = best = 0
    for b in bits[i * M:(i + 1) * M]:
        if b:
            run += 1
            best = max(best, run)
        else:
            run = 0
    if best < Vc[0]:
        nu[0] += 1
    for j in range(K + 1):
        if best == Vc[j]:
            nu[j] += 1
    if best > Vc[K]:
        nu[K] += 1
chi2 = sum((nu[i] - N * pic[i]) ** 2 / (N * pic[i]) for i in range(K + 1))
p_long = igamc(K / 2.0, chi2 / 2.0)
print(f"[5] LongestRun: N = {N}, nu = {nu}, chi2 = {chi2:.4f}, p = {p_long:.6f}")

# ---- 6. Rank, 32 x 32 -----------------------------------------------------
def rank32(rows):
    rank = 0
    for col in range(31, -1, -1):
        pivot = next((r for r in range(rank, 32) if (rows[r] >> col) & 1), None)
        if pivot is None:
            continue
        rows[rank], rows[pivot] = rows[pivot], rows[rank]
        for r in range(32):
            if r != rank and (rows[r] >> col) & 1:
                rows[r] ^= rows[rank]
        rank += 1
    return rank

N = n // 1024
F32 = F31 = 0
for k in range(N):
    rows = []
    for r in range(32):
        val = 0
        for c in range(32):
            val = (val << 1) | bits[k * 1024 + r * 32 + c]
        rows.append(val)
    R = rank32(rows)
    if R == 32:
        F32 += 1
    elif R == 31:
        F31 += 1
F30 = N - F32 - F31

def rank_prob(r):
    product = 1.0
    for i in range(r):
        product *= ((1 - 2 ** (i - 32)) ** 2) / (1 - 2 ** (i - r))
    return 2 ** (r * (64 - r) - 1024) * product

p32, p31 = rank_prob(32), rank_prob(31)
p30 = 1 - (p32 + p31)
chi2 = ((F32 - N * p32) ** 2 / (N * p32) + (F31 - N * p31) ** 2 / (N * p31)
        + (F30 - N * p30) ** 2 / (N * p30))
p_rank = math.exp(-chi2 / 2.0)
print(f"[6] Rank: N = {N}, F32 = {F32}, F31 = {F31}, F30 = {F30}, chi2 = {chi2:.4f}, p = {p_rank:.6f}")

# ---- 7. DFT ---------------------------------------------------------------
try:
    import numpy as np
    X = np.array([2 * b - 1 for b in bits], dtype=float)
    mag = np.abs(np.fft.fft(X)[: n // 2])
    T = math.sqrt(2.995732274 * n)
    N_l = int((mag < T).sum())
    N_o = 0.95 * n / 2.0
    d = (N_l - N_o) / math.sqrt(n / 4.0 * 0.95 * 0.05)
    p_dft = math.erfc(abs(d) / math.sqrt(2.0))
    print(f"[7] DFT: T = {T:.2f}, N_l = {N_l}, N_o = {N_o:.1f}, d = {d:.6f}, p = {p_dft:.6f}")
except ImportError:
    p_dft = None
    print("[7] DFT: numpy is not installed, skipped")

# ---- 11. Approximate entropy, m = 10 --------------------------------------
def phi(m):
    mask = (1 << m) - 1
    cnt = [0] * (1 << m)
    key = 0
    for j in range(m - 1):
        key = (key << 1) | bits[j]
    for i in range(n):
        key = ((key << 1) | bits[(i + m - 1) % n]) & mask
        cnt[key] += 1
    return sum(c * math.log(c / n) for c in cnt if c) / n

m = 10
apen = phi(m) - phi(m + 1)
chi2 = 2.0 * n * (math.log(2) - apen)
p_apen = igamc(2 ** (m - 1), chi2 / 2.0)
print(f"[11] ApproximateEntropy: m = {m}, ApEn = {apen:.9f}, chi2 = {chi2:.4f}, p = {p_apen:.6f}")

# ---- 14. Serial, m = 16 ---------------------------------------------------
def psi2(m):
    mask = (1 << m) - 1
    cnt = [0] * (1 << m)
    key = 0
    for j in range(m - 1):
        key = (key << 1) | bits[j]
    for i in range(n):
        key = ((key << 1) | bits[(i + m - 1) % n]) & mask
        cnt[key] += 1
    return sum(c * c for c in cnt) * (1 << m) / n - n

m = 16
p0, p1, p2 = psi2(m), psi2(m - 1), psi2(m - 2)
del1 = p0 - p1
del2 = p0 - 2.0 * p1 + p2
p_ser1 = igamc(2 ** (m - 1) / 2.0, del1 / 2.0)
p_ser2 = igamc(2 ** (m - 2) / 2.0, del2 / 2.0)
print(f"[14] Serial: psi16 = {p0:.4f}, psi15 = {p1:.4f}, psi14 = {p2:.4f}, "
      f"del1 = {del1:.4f}, del2 = {del2:.4f}, p = {p_ser1:.6f}, {p_ser2:.6f}")

# ---- compare with the STS binary -----------------------------------------
ensure_assess()
mine = {1: [p_freq], 2: [p_block], 3: [p_cusum_f, p_cusum_r], 4: [p_runs],
        5: [p_long], 6: [p_rank], 7: [p_dft], 11: [p_apen], 14: [p_ser1, p_ser2]}
names = {1: "Frequency", 2: "BlockFrequency", 3: "CumulativeSums", 4: "Runs",
         5: "LongestRun", 6: "Rank", 7: "FFT", 11: "ApproximateEntropy", 14: "Serial"}
print(f"\n{'test':<20} {'by hand':>12} {'STS binary':>12}  match")
for test, values in mine.items():
    if values[0] is None:
        continue
    run_assess(bin_path, 1, n, test, 1800)
    sts = read_pvalues(test)
    for i, (a, b) in enumerate(zip(values, sts), start=1):
        tag = names[test] if len(values) == 1 else f"{names[test]} #{i}"
        print(f"{tag:<20} {a:>12.6f} {b:>12.6f}  {'yes' if abs(a - b) < 1e-6 else 'NO'}")

os.remove(bin_path)
os.rmdir(tmp)
