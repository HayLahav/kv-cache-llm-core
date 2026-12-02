#!/usr/bin/env python3
"""Mark cells that must not be used for ordinary logic as `dont_use : true`.

Yosys 0.33's `abc` has no -dont_use option, but ABC's liberty reader honours the
attribute. Marked: lpflow_* (low-power-flow cells needing isolation/always-on
rails), clkdlybuf*/dlygate*/dlymetal* (delay cells), probe*/conb (not logic),
and the physical-only cells (decap/fill/tap/diode).
usage: filter_lib.py in.lib out.lib
"""
import re, sys
src = open(sys.argv[1]).read()
pat = re.compile(r'(cell\s*\(\s*"?sky130_fd_sc_hd__(?:lpflow_\w*|clkdlybuf\w*|dlygate\w*|dlymetal\w*|probe\w*|decap\w*|fill\w*|tap\w*|diode\w*)"?\s*\)\s*\{)')
n = len(pat.findall(src))
out = pat.sub(lambda m: m.group(1) + "\n    dont_use : true;", src)
open(sys.argv[2], "w").write(out)
print(f"{sys.argv[2]}: {n} cells marked dont_use")
