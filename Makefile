# Shortcuts for the cocotb regressions and the Z3 formal proofs.
# Every target is a one-liner you can also run directly (see README).
#
# PYTHON must be the interpreter that has cocotb, pytest and z3-solver installed:
#   make check PYTHON=C:/Users/hayla/cpython312/tools/python.exe
PYTHON ?= python

.PHONY: sim sim_kv sim_top sim_top8 sim_top_w1 formal check clean

sim_kv:
	$(PYTHON) tb/run_tests.py kv

sim_top:
	$(PYTHON) tb/run_tests.py top

sim_top8:
	$(PYTHON) tb/run_tests.py top8

sim_top_w1:
	$(PYTHON) tb/run_tests.py top_w1

sim: sim_kv sim_top sim_top8 sim_top_w1

# Z3 bit-vector proofs + Yosys/SymbiYosys RTL proofs (needs the OSS CAD Suite tools)
formal:
	$(PYTHON) tb/run_tests.py formal

# Everything: cocotb regressions + formal proofs (same as run_tests.py all)
check:
	$(PYTHON) tb/run_tests.py all

clean:
	$(PYTHON) -c "import shutil; shutil.rmtree('sim_build', ignore_errors=True)"

# ---- DFT: scan insertion + ATPG (see dft/README.md, docs/06_dft.md) ----
# make dft-setup && make dft     (needs yosys, iverilog, g++, git; builds into build/dft)
include dft/dft.mk
