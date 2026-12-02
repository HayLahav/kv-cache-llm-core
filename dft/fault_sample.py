#!/usr/bin/env python3
"""Independent fault-injection check on a SMALL scan netlist (the single PE).

    fault_sample.py <scan_netlist.v> <atalanta.test> <cells.v> <work_dir> [-n 100] [--seed 1] [-j 4]

Picks n random internal nets of the gate-level scan netlist, injects a stuck-at-0 or
stuck-at-1 on each with a Verilog `force`, applies ALL Atalanta patterns through the
scan chain (dft/scan_apply.py) and counts the faults whose scan-out response differs
from the fault-free expectation (= detected). This exercises the real netlist,
scan muxes and boundary cells included, with the real shift/capture protocol, and
does not reuse Atalanta's fault simulator. The sample is random: the detected
fraction is an estimate (reported with a 95 % binomial interval), not a grade.
"""
import argparse, random, re, subprocess, sys
from concurrent.futures import ThreadPoolExecutor
from math import sqrt
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("netlist"); ap.add_argument("test"); ap.add_argument("cells"); ap.add_argument("work")
ap.add_argument("-n", type=int, default=100, help="random sample size; 0 = exhaustive (every net, stuck-at-0 and stuck-at-1)"); ap.add_argument("--seed", type=int, default=1); ap.add_argument("-j", type=int, default=4)
a = ap.parse_args()
here = Path(__file__).resolve().parent
text = Path(a.netlist).read_text()
# every net driven by a standard-cell output pin (gate outputs and flop Q): the stuck-at "stem" fault sites.
# Excluded: the clock source and the scan-out port.
raw = re.findall(r"\.(?:X|Y|Q|Q_N|SUM|COUT)\(\s*([^)]*?)\s*\)\s*[,\n]", text)
nets = sorted({n + " " if n.startswith("\\") else n for n in raw if "__clk_source__" not in n and n != "sout"})
rnd = random.Random(a.seed)
faults = [(n_, v) for n_ in nets for v in "01"] if a.n == 0 else [(rnd.choice(nets), rnd.choice("01")) for _ in range(a.n)]
work = Path(a.work); work.mkdir(parents=True, exist_ok=True)

def run(i_f):
    i, (net, val) = i_f
    d = work / f"f{i}"
    r = subprocess.run([sys.executable, str(here / "scan_apply.py"), a.netlist, a.test, a.cells, str(d),
                        "--force", f"{net} ={val}", "--run"], capture_output=True, text=True)
    status = "detected" if "SCAN_APPLY_FAIL" in r.stdout else "undetected" if "SCAN_APPLY_PASS" in r.stdout else "error"
    return i, net, val, status

with ThreadPoolExecutor(a.j) as ex:
    res = list(ex.map(run, enumerate(faults)))
errs = [r for r in res if r[3] == "error"]
res = [r for r in res if r[3] != "error"]
det = sum(1 for r in res if r[3] == "detected")
n = len(res); p = det / n
half = 0.0 if a.n == 0 else 1.96 * sqrt(p * (1 - p) / n)
print(f"fault injection on {a.netlist}: {n} {'exhaustive' if a.n == 0 else 'random'} stuck-at faults on cell-output nets ({len(nets)} nets), "
      f"all {Path(a.test).name} patterns applied through the scan chain")
print(f"detected {det}/{n} = {100*p:.2f} %" + ("" if a.n == 0 else f"  (95 % interval {100*max(0,p-half):.1f}-{100*min(1,p+half):.1f} %)"))
print(f"simulation errors (excluded): {len(errs)}")
for i, net, val, st in res:
    if st == "undetected": print(f"  not detected: {net.strip()} stuck-at-{val}")
for i, net, val, st in errs:
    print(f"  ERROR: {net.strip()} stuck-at-{val}")
sys.exit(1 if errs else 0)
