#!/usr/bin/env python3
"""Build one simulation-model file for the sky130_fd_sc_hd cells.

Inputs : the SkyWater `*.functional.v` models + UDP primitives (from the `sky130`
         PyPI wheel, unpacked by dft/setup_tools.sh) and the Liberty file.
Output : a single .v with every cell that appears in the Liberty, the UDPs
         inlined, `UNIT_DELAY defined empty (zero-delay simulation).
"""
import re, sys
from pathlib import Path

pdk_src, liberty, out = map(Path, sys.argv[1:4])
cells = sorted(set(re.findall(r'cell\s*\(\s*"?(sky130_fd_sc_hd__\w+)"?\s*\)', liberty.read_text())))

def strip(txt):
    txt = re.sub(r'^\s*`include.*$', '', txt, flags=re.M)
    txt = re.sub(r'^\s*`(timescale|default_nettype).*$', '', txt, flags=re.M)
    txt = re.sub(r'^\s*`(ifndef|define)\s+SKY130_\w+.*$', '', txt, flags=re.M)
    txt = re.sub(r'^\s*`endif\s*//\s*SKY130_\w+.*$', '', txt, flags=re.M)
    return txt

parts = ["`timescale 1ns/1ps\n`define UNIT_DELAY\n"]
# UDP primitives used by the functional models (plain, non-power-pin versions)
for d in sorted((pdk_src / "models").iterdir()):
    f = d / f"sky130_fd_sc_hd__{d.name}.v"
    if f.is_file() and "pp_pg" not in d.name:
        parts.append(strip(f.read_text()))
n = 0
for c in cells:
    base = c.split("__")[1]                    # e.g. dfxtp_1
    fam = re.sub(r'_\d+$', '', base)           # e.g. dfxtp
    f = pdk_src / "cells" / fam / f"{c}.functional.v"
    if f.is_file():
        parts.append(strip(f.read_text())); n += 1
out.write_text("\n".join(parts))
print(f"{out}: {n}/{len(cells)} liberty cells have functional models")
