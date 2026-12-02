#!/usr/bin/env python3
"""Run the *unchanged* cocotb regression (tb/test_llm_core.py) on a gate-level netlist.

    python dft/run_gl_tests.py <gl_dir> [--testcase NAME]

<gl_dir> holds llm_decode_top_gl.v + llm_decode_top_wrap.v (dft/gl_wrapper.py) and
cells.v is taken from the same build dir. Same parameters / environment as the
`top` target of tb/run_tests.py, so the test code and its bit-exact checks against
tb/golden_model.py are identical to the RTL run; only the DUT sources differ.
"""
import argparse, os, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tb"))
os.environ["PYTHONPATH"] = os.pathsep.join([str(ROOT / "tb")] + ([os.environ["PYTHONPATH"]] if os.environ.get("PYTHONPATH") else []))
import run_tests as rt   # noqa: E402  (tb/run_tests.py)

ap = argparse.ArgumentParser()
ap.add_argument("gl_dir")
ap.add_argument("--testcase", default=None)
args = ap.parse_args()
gl = Path(args.gl_dir).resolve()
cells = gl.parent / "cells.v"
cfg = rt.TARGETS["top"]

env = dict(cfg["env"])
for key in ("CORE_SEED", "CORE_STEPS"):
    if key in os.environ:
        env[key] = os.environ[key]
build = ROOT / "sim_build" / ("gl_" + gl.name)
runner = rt.IcarusVcd()
runner.build(
    sources=[cells, gl / "llm_decode_top_gl.v", gl / "llm_decode_top_wrap.v", ROOT / "dft" / "sram_model.v"],
    hdl_toplevel="llm_decode_top",
    parameters=cfg["params"],
    build_dir=build,
    timescale=("1ns", "1ps"),
    always=True,
)
res = runner.test(hdl_toplevel="llm_decode_top", test_module=cfg["module"], test_dir=build,
                  build_dir=build, extra_env=env, testcase=args.testcase, test_args=[])
ok = rt._all_passed(res)
print("[run_gl_tests]", gl.name, "OVERALL:", "PASS" if ok else "FAIL")
sys.exit(0 if ok else 1)
