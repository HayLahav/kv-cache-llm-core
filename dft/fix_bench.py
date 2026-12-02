#!/usr/bin/env python3
"""Make an nl2bench .bench file digestible by Atalanta, and constrain inputs.

usage: fix_bench.py in.bench out.bench [--tie1 NAME ...]

1. nl2bench emits tie cells as `X = VDD()` / `X = VSS()`, which Atalanta's parser
   rejects. Unused ties are dropped (Atalanta also rejects floating nets); used
   ones are rewritten as OR(in, ~in) / AND(in, ~in) of the first primary input.
2. --tie1 NAME: remove `INPUT(NAME)` and drive NAME from a constant-1 structure
   OR(in, ~in). This models an input that the tester holds inactive during
   capture (here rst_n: on the scan netlist it also drives the async reset of the
   boundary-scan flops, so it cannot toggle between shift and capture). Faults
   that need NAME=0 become untestable under this constraint; Atalanta reports
   them as redundant. The x|~x structure itself also adds a few redundant faults.
"""
import re, sys

args = sys.argv[1:]
src_path, dst_path = args[0], args[1]
ties1 = [args[i + 1] for i, a in enumerate(args) if a == "--tie1"]
src = open(src_path).read().splitlines()
first_in = next(re.match(r"INPUT\((.*)\)", l).group(1) for l in src
                if l.startswith("INPUT(") and re.match(r"INPUT\((.*)\)", l).group(1) not in ties1)

def used(net, skip):
    pat = re.compile(r"[(,\s]" + re.escape(net) + r"\s*[,)]")
    return any(x is not skip and pat.search(x) for x in src)

out, need_inv, dropped = [], False, 0
for l in src:
    m = re.match(r"INPUT\((.*)\)", l)
    if m and m.group(1) in ties1:
        out.append(f"{m.group(1)} = OR({first_in}, __tie_n__)"); need_inv = True; continue
    m = re.match(r"(\S+)\s*=\s*(VDD|VSS)\(\s*\)", l)
    if not m:
        out.append(l); continue
    if not used(m.group(1), l):
        dropped += 1; continue
    need_inv = True
    out.append(f"{m.group(1)} = {'OR' if m.group(2)=='VDD' else 'AND'}({first_in}, __tie_n__)")
if need_inv:
    out.append(f"__tie_n__ = NOT({first_in})")
open(dst_path, "w").write("\n".join(out) + "\n")
print(f"{dst_path}: unused tie cells dropped: {dropped}; inputs tied to 1: {ties1 or '-'}")
