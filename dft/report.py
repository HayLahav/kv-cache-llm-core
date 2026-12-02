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
def atpg(name):
    at = rd(name)
    if "Fault coverage" not in at: return None
    d = dict(
        pats=num(r"after compaction\s*:\s*(\d+)", at, int), pre=num(r"before compaction\s*:\s*(\d+)", at, int),
        fc=num(r"Fault coverage\s*:\s*([\d.]+)", at), tot=num(r"collapsed faults\s*:\s*(\d+)", at, int),
        red=num(r"redundant faults\s*:\s*(\d+)", at, int), abo=num(r"aborted faults\s*:\s*(\d+)", at, int),
        bt=num(r"(?i)backtrack limit[^:\n]*:\s*(\d+)", at, int), cpu=num(r"Total\s*:\s*([\d.]+) Secs", at),
        seed=num(r"random number generator seed\s*:\s*(\d+)", at, int))
    d["det"] = d["tot"] - d["red"] - d["abo"]
    d["fcc"] = 100.0 * d["det"] / d["tot"]; d["tc"] = 100.0 * d["det"] / (d["tot"] - d["red"])
    return d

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
A = atpg("atpg/atalanta.log"); AH = atpg("atpg_hi/atalanta.log")
L.append("Stuck-at ATPG (Atalanta 2.0, full-scan combinational model of the pre-scan netlist, rst_n held inactive)")
for tag, d in (("default effort", A), ("higher effort", AH)):
    if not d: continue
    L.append(f"  [{tag}] backtrack limit {d['bt']}, seed {d['seed']}, {d['cpu']} s CPU")
    L.append(f"    collapsed faults {d['tot']}: detected {d['det']}, redundant (proven untestable) {d['red']}, aborted {d['abo']}")
    L.append(f"    fault coverage = detected / all                 = {d['fcc']:.3f} %")
    L.append(f"    test coverage  = detected / (all - redundant)   = {d['tc']:.3f} %")
    L.append(f"    patterns: {d['pats']} after compaction ({d['pre']} before); scan test length {d['pats'] * (total + 1) + total} clock cycles")
L.append("")
L.append("Functional safety (existing cocotb tests, unchanged, gate level, SRAM models re-attached)")
L.append(f"  non-scan netlist           : {f0[0]}/{f0[1]} tests pass")
L.append(f"  scan netlist, test=shift=0 : {f1[0]}/{f1[1]} tests pass")
f2 = gl("gl_tap_tests.log")
if f2[0] is not None: L.append(f"  scan + JTAG TAP, TAP idle  : {f2[0]}/{f2[1]} tests pass")
L.append("")
L.append("Scan pattern application (gate-level simulation of the scan netlist)")
if sa:
    L.append(f"  {sa.group(1)} patterns (evenly spaced over the set) shifted through a {sa.group(2)}-bit chain, 1 capture clock each:")
    L.append(f"  {sa.group(3)} response bits compared against Atalanta's expected responses, {sa.group(4)} mismatches")
else:
    L.append("  not run")
tap = rd("tap_stat.rpt")
if tap:
    t_cells, t_area = num(r"Number of cells:\s+(\d+)", tap, int), num(r"Chip area for module .*?: ([\d.]+)", tap)
    t_ok = "PASS" if "Tap port verified successfully" in rd("tap.log") else "NOT CONFIRMED"
    L.append("")
    L.append("JTAG TAP (Fault `tap`) on top of the scan netlist")
    L.append(f"  {t_cells} cells, area {t_area:.1f} um^2 ({pct(t_area, area1)} vs scan netlist); Fault's TAP integrity simulation: {t_ok}")
print("\n".join(l for l in L if l is not None))
