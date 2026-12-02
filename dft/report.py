#!/usr/bin/env python3
"""Collect the numbers of one `make dft` run into a short report.  usage: report.py build/dft

Every figure is parsed from a log/report file written by the flow itself;
nothing is computed here except sums/ratios of those parsed numbers.
"""
import re, sys
from pathlib import Path

B = Path(sys.argv[1])
def rd(name):
    p = B / name
    return p.read_text() if p.exists() else ""
def num(pat, text, cast=float, default=None):
    m = re.search(pat, text)
    return cast(m.group(1).replace(",", "")) if m else default

syn, scn = rd("synth_stat.rpt"), rd("scan_stat.rpt")
cells0, cells1 = num(r"Number of cells:\s+(\d+)", syn, int), num(r"Number of cells:\s+(\d+)", scn, int)
area0, area1 = num(r"Chip area for module .*?: ([\d.]+)", syn), num(r"Chip area for module .*?: ([\d.]+)", scn)
ff0 = num(r"dfxtp_1\s+(\d+)", syn, int)
ff1, bff = num(r"dfxtp_1\s+(\d+)", scn, int), num(r"dfrtp_1\s+(\d+)", scn, int, 0)
chain = rd("chain.log")
internal, boundary, total = (num(p, chain, int) for p in (r"Internal scan chain successfully constructed. Length:\s+(\d+)",
                                                           r"Boundary scan cells successfully chained. Length:\s+(\d+)",
                                                           r"Total scan-chain length:\s+(\d+)"))
at = rd("atpg/atalanta.log")
pats = num(r"after compaction\s*:\s*(\d+)", at, int); pre = num(r"before compaction\s*:\s*(\d+)", at, int)
fc = num(r"Fault coverage\s*:\s*([\d.]+)", at); tot = num(r"collapsed faults\s*:\s*(\d+)", at, int)
red = num(r"redundant faults\s*:\s*(\d+)", at, int); abo = num(r"aborted faults\s*:\s*(\d+)", at, int)
det = tot - red - abo if None not in (tot, red, abo) else None
tc = 100.0 * det / (tot - red) if det is not None else None
bt = num(r"backtrack limit\s*:\s*(\d+)", at, int)

def gl(name):
    t = rd(name)
    m = re.search(r"TESTS=(\d+) PASS=(\d+) FAIL=(\d+)", t)
    s = re.search(r"SIM TIME.*?\n.*?\n((?:.*?PASS.*?\n)+)", t)
    return (int(m.group(2)), int(m.group(1))) if m else (None, None)
f0, f1 = gl("gl_noscan_tests.log"), gl("gl_scan_tests.log")
sa = re.search(r"SCAN_APPLY patterns=(\d+) chain_len=(\d+) checked_bits=(\d+) mismatches=(\d+)", rd("scan_apply.log"))
srams = [l.split() for l in rd("sram_map.txt").splitlines() if l.strip()]
sram_bits = sum(int(d) * int(w) for _, d, w, _a in srams)

def pct(a, b): return f"{100.0 * (a - b) / b:+.1f} %" if None not in (a, b) and b else "n/a"
L = []
L.append("DFT report (all values parsed from the logs in %s)" % B)
L.append(rd("tool_versions.txt").rstrip())
L.append("")
L.append("Netlist (sky130_fd_sc_hd, Yosys 0.33 + ABC; SRAM arrays excluded)")
L.append(f"  non-scan : {cells0} cells, {ff0} flops, area {area0:.1f} um^2")
L.append(f"  scan     : {cells1} cells, {ff1} dfxtp + {bff} dfrtp flops, area {area1:.1f} um^2   (area {pct(area1, area0)}, cells {pct(cells1, cells0)})")
L.append(f"  SRAMs cut out ({len(srams)}, {sram_bits} bits): " + ", ".join(f"{n} {d}x{w}" for n, d, w, _a in srams))
L.append("")
L.append("Scan chain (Fault 0.9.4)")
L.append(f"  chains: 1   internal scan flops: {internal}   boundary/collar cells: {boundary}   total length: {total}")
L.append(f"  integrity test (Fault): {'PASS' if 'Scan chain verified successfully' in chain else 'NOT CONFIRMED'}")
L.append("")
L.append("Stuck-at ATPG (Atalanta 2.0, full-scan combinational model, rst_n held inactive)")
L.append(f"  collapsed faults: {tot}   detected: {det}   redundant (proven untestable): {red}   aborted: {abo}   backtrack limit: {bt}")
L.append(f"  fault coverage  = detected / all          = {100.0*det/tot:.3f} %   (Atalanta reports {fc} %)" if det is not None else "  n/a")
L.append(f"  test coverage   = detected / (all - redundant) = {tc:.3f} %" if tc is not None else "")
L.append(f"  patterns: {pats} after compaction ({pre} before)   scan cycles to apply all: {pats * (total + 1) if pats and total else 'n/a'} (+ last unload)")
L.append("")
L.append("Functional safety (existing cocotb tests, unchanged, gate level, SRAM models re-attached)")
L.append(f"  non-scan netlist           : {f0[0]}/{f0[1]} tests pass")
L.append(f"  scan netlist, test=shift=0 : {f1[0]}/{f1[1]} tests pass")
L.append("")
L.append("Scan pattern application (gate-level simulation of the scan netlist)")
if sa:
    L.append(f"  {sa.group(1)} patterns (evenly spaced over the set) shifted through a {sa.group(2)}-bit chain, 1 capture clock each:")
    L.append(f"  {sa.group(3)} response bits compared against Atalanta's expected responses, {sa.group(4)} mismatches")
else:
    L.append("  not run")
print("\n".join(l for l in L if l is not None))
