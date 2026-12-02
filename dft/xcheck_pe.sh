#!/usr/bin/env bash
# Cross-check on ONE processing element (rtl/pe.v, ~680 gates, 119 flops):
#   * Fault's own random-pattern ATPG with iverilog fault simulation (swift generator)
#   * Atalanta deterministic ATPG on the same cut netlist
#   * Atalanta patterns applied through the scan chain of the PE netlist
#   * fault injection: every gate-output net forced stuck-at-0/1 in the scan netlist, all
#     patterns applied, a fault counts as detected if any scan-out bit differs (XCHECK_FI=0 skips)
# The whole core is too big for Fault's simulator-driven fault grading (see docs/06_dft.md).
# Run from the repo root after `make dft-setup`.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"; cd "$ROOT"
T="${DFT_TOOLS:-build/dft_tools}"; export PATH="$ROOT/$T/venv/bin:$ROOT/$T/atalanta:$PATH"
B=build/dft/xcheck_pe; mkdir -p "$B"; LIB=$ROOT/build/dft/sky130_fd_sc_hd__tt_025C_1v80.lib; CELLS=$ROOT/build/dft/cells.v
F() { "$@" 2>&1 | { grep -v -iE "LALR|shift/reduce|SyntaxWarning|re.match" || true; }; }
cd "$B"
F fault synth -l "$LIB" -t pe -o pe.syn.v "$ROOT/rtl/pe.v" | tail -1
F fault chain -l "$LIB" -c "$CELLS" --clock clk --reset rst_n --reset-active-low -d sky130_fd_sc_hd__dfxtp_1 -o pe.chain.v pe.syn.v | grep -E "length|Length|verified"
F fault cut --clock clk --reset rst_n --reset-active-low -d sky130_fd_sc_hd__dfxtp_1 -o pe.cut.v pe.syn.v | tail -1
echo "--- Fault random ATPG (iverilog fault simulation)"
F fault atpg -c "$CELLS" --clock clk --reset rst_n --reset-active-low -v 100 -r 100 -m 95 --ceiling 2000 -o pe.tv.json pe.cut.v \
   | grep -E "fault sites|Coverage|Initial TV|Time elapsed" | tee fault_atpg.log
echo "--- Atalanta ATPG (rst_n tied inactive)"
nl2bench -l "$LIB" -b clk -o pe.bench pe.cut.v > /dev/null 2>&1
python3 "$ROOT/dft/fix_bench.py" pe.bench pe_a.bench --tie1 rst_n
atalanta -s 1 pe_a.bench > atalanta.log 2>&1
grep -E "after compaction|Fault coverage|collapsed|redundant|aborted" atalanta.log
echo "--- Atalanta patterns through the PE scan chain"
python3 "$ROOT/dft/scan_apply.py" pe.chain.v pe_a.test "$CELLS" scan_apply --run | tail -3
if [ "${XCHECK_FI:-1}" = 1 ]; then
  echo "--- fault injection on the PE scan netlist: every cell-output net, stuck-at-0 and stuck-at-1"
  python3 "$ROOT/dft/fault_sample.py" pe.chain.v pe_a.test "$CELLS" fi_all -n 0 -j 4 | tee fault_injection.log
  echo "--- harness controls: a no-op force must NOT be detected (PASS), rst_n stuck low must be (FAIL)"
  # scan_apply exits non-zero when it sees a mismatch; that is the expected outcome for the second control
  for c in "ctl_noop rst_n =1 (fault-free value)" "ctl_rst rst_n =0 (stuck-at-0)"; do
    set -- $c; d=$1; net="$2 $3"; shift 3
    r=$(python3 "$ROOT/dft/scan_apply.py" pe.chain.v pe_a.test "$CELLS" "$d" --force "$net" --run 2>&1 | grep -E "SCAN_APPLY_(PASS|FAIL)" || true)
    echo "  force $net $*: $r"
  done
fi
