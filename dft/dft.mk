# DFT flow: scan insertion + stuck-at ATPG + verification. Run from the repo root:
#   make dft            # everything (about 15 min on 4 cores, mostly ATPG and gate-level simulation)
#   make dft-setup      # one-time tool install under build/dft_tools
# Individual stages: dft-synth dft-chain dft-atpg dft-verify-func dft-verify-scan dft-report
# Extras (not part of `make dft`): dft-atpg-hi (higher ATPG effort), dft-tap (JTAG TAP), dft-xcheck-pe
DFT_TOOLS ?= build/dft_tools
B         := build/dft
LIB       := $(B)/sky130_fd_sc_hd__tt_025C_1v80.lib
PYV       := $(abspath $(DFT_TOOLS))/venv/bin
export PATH := $(PYV):$(abspath $(DFT_TOOLS))/atalanta:$(PATH)
# patterns applied through the scan chain in gate-level simulation (evenly spaced
# across the whole pattern set); each costs ~4.9k shift cycles
DFT_APPLY_K ?= 64
# Atalanta: fixed random seed (its default seed is the clock), write the redundant (-v) and
# aborted (-u) fault lists. Tool-default effort (backtrack limit 10). The higher-effort run
# in docs/06 is: make dft-atpg DFT_ATALANTA_OPTS="-s 1 -u -v -b 100 -B 100"
DFT_ATALANTA_OPTS ?= -s 1 -u -v
DFT_FAULT_FILTER = grep -v -iE "LALR|shift/reduce|SyntaxWarning|re.match"

.PHONY: dft dft-extras dft-setup dft-synth dft-chain dft-atpg dft-atpg-hi dft-tap dft-verify-func dft-verify-scan dft-report dft-xcheck-pe dft-clean

dft: dft-synth dft-chain dft-atpg dft-verify-func dft-verify-scan dft-report

dft-extras: dft-atpg-hi dft-tap dft-xcheck-pe dft-report

dft-setup:
	./dft/setup_tools.sh

# RTL -> sky130 gate-level netlist, SRAMs cut out (pins become ports)
dft-synth:
	yosys -c dft/synth.tcl > $(B)/synth.log 2>&1
	@grep -E "Number of cells|Chip area|dfxtp" $(B)/synth_stat.rpt; cat $(B)/sram_map.txt

# scan chain + boundary-scan collar with Fault; Fault verifies the chain by shifting a pattern through it
dft-chain:
	cd $(B) && fault chain -l sky130_fd_sc_hd__tt_025C_1v80.lib -c cells.v --clock clk --reset rst_n \
	    --reset-active-low -d sky130_fd_sc_hd__dfxtp_1 -o llm_decode_top.scan.v llm_decode_top.nomem.v 2>&1 \
	    | $(DFT_FAULT_FILTER) | tee chain.log
	cd $(B) && yosys -q -p "read_liberty -lib -ignore_miss_dir -setattr blackbox sky130_fd_sc_hd__tt_025C_1v80.lib; \
	    read_verilog -sv llm_decode_top.scan.v; hierarchy -top llm_decode_top; \
	    tee -o scan_stat.rpt stat -liberty sky130_fd_sc_hd__tt_025C_1v80.lib" > /dev/null
	@grep -E "Number of cells|Chip area" $(B)/scan_stat.rpt

# combinational (full-scan) model -> bench -> Atalanta; rst_n held inactive
dft-atpg:
	cd $(B) && fault cut --clock clk --reset rst_n --reset-active-low -d sky130_fd_sc_hd__dfxtp_1 \
	    -o llm_decode_top.cut.v llm_decode_top.nomem.v 2>&1 | $(DFT_FAULT_FILTER) | tail -2
	cd $(B) && nl2bench -l sky130_fd_sc_hd__tt_025C_1v80.lib -b clk -o llm_decode_top.bench llm_decode_top.cut.v 2>&1 | tail -1
	mkdir -p $(B)/atpg
	python3 dft/fix_bench.py $(B)/llm_decode_top.bench $(B)/atpg/core.bench --tie1 rst_n
	cd $(B)/atpg && atalanta $(DFT_ATALANTA_OPTS) core.bench > atalanta.log 2>&1
	@grep -E "after compaction|Fault coverage|collapsed|redundant|aborted" $(B)/atpg/atalanta.log

# same bench, higher Atalanta effort (backtrack limit 100, two-phase search); ~6 min
dft-atpg-hi:
	mkdir -p $(B)/atpg_hi && cp $(B)/atpg/core.bench $(B)/atpg_hi/core.bench
	cd $(B)/atpg_hi && atalanta -s 1 -u -v -b 100 -B 100 core.bench > atalanta.log 2>&1
	@grep -E "after compaction|Fault coverage|collapsed|redundant|aborted" $(B)/atpg_hi/atalanta.log

# optional: JTAG TAP (Fault) on top of the scan chain, then the same cocotb regression with the TAP idle
dft-tap:
	cd $(B) && fault tap -l sky130_fd_sc_hd__tt_025C_1v80.lib -c cells.v --clock clk --reset rst_n \
	    --reset-active-low -o llm_decode_top.tap.v llm_decode_top.scan.v 2>&1 | $(DFT_FAULT_FILTER) | tee tap.log | tail -3
	cd $(B) && yosys -q -p "read_liberty -lib -ignore_miss_dir -setattr blackbox sky130_fd_sc_hd__tt_025C_1v80.lib; \
	    read_verilog -sv llm_decode_top.tap.v; hierarchy -top llm_decode_top; \
	    tee -o tap_stat.rpt stat -liberty sky130_fd_sc_hd__tt_025C_1v80.lib" > /dev/null
	python3 dft/gl_wrapper.py $(B)/llm_decode_top.tap.v $(B)/sram_map.txt $(B)/gl_tap
	python dft/run_gl_tests.py $(B)/gl_tap 2>&1 | tee $(B)/gl_tap_tests.log | grep -E "PASS|FAIL|passed"

# existing cocotb regression, unchanged, on the netlists (SRAM models re-attached)
dft-verify-func:
	python3 dft/gl_wrapper.py $(B)/llm_decode_top.nomem.v $(B)/sram_map.txt $(B)/gl_noscan
	python3 dft/gl_wrapper.py $(B)/llm_decode_top.scan.v $(B)/sram_map.txt $(B)/gl_scan
	python dft/run_gl_tests.py $(B)/gl_noscan 2>&1 | tee $(B)/gl_noscan_tests.log | grep -E "PASS|FAIL|passed"
	python dft/run_gl_tests.py $(B)/gl_scan   2>&1 | tee $(B)/gl_scan_tests.log   | grep -E "PASS|FAIL|passed"

# Atalanta patterns shifted into the real scan chain, one capture clock, shifted out, compared
dft-verify-scan:
	python3 dft/scan_apply.py $(B)/llm_decode_top.scan.v $(B)/atpg/core.test $(B)/cells.v $(B)/scan_apply \
	    -k $(DFT_APPLY_K) --run 2>&1 | tee $(B)/scan_apply.log

dft-report:
	python3 dft/report.py $(B) | tee $(B)/dft_report.txt

# optional cross-check on one PE: Fault's own random ATPG vs Atalanta
dft-xcheck-pe:
	./dft/xcheck_pe.sh

dft-clean:
	rm -rf $(B)
