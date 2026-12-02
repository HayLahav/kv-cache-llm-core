# dft/ — scan insertion, stuck-at ATPG and checks

Open-source DFT flow for the default 4×4 core (`llm_decode_top`, N = 4). Netlist-level and script
driven: **`rtl/` is not modified.** Full write-up, results and limitations: [docs/06_dft.md](../docs/06_dft.md).

```
RTL ──yosys──▶ sky130 netlist (4 SRAMs cut out, pins → ports) ──Fault chain──▶ scan netlist
                      │                                                         │
                      └─Fault cut─▶ nl2bench ─▶ Atalanta (stuck-at ATPG)        ├─ cocotb regression (scan off)
                                          │                                     └─ patterns shifted through the chain
                                          └──── patterns ───────────────────────────▶ compared with expected response
```

## Run

```bash
make dft-setup      # once: venv (fault-dft 0.9.4, cocotb), Atalanta, sky130 Liberty + cell models -> build/dft_tools
make dft            # synth, scan chain, ATPG, gate-level checks, report   (~15 min on 4 cores)
make dft-extras     # optional: higher-effort ATPG, JTAG TAP, single-PE cross-check + fault injection
```

System prerequisites (not installed by the script): `yosys` (0.33 used), `iverilog` (12 used), `g++`,
`git`, `python3` ≥ 3.10. The setup downloads from PyPI and GitHub (pinned versions/commits).
Results land in `build/dft/` (gitignored); `build/dft/dft_report.txt` is the summary.

| File | Role |
|------|------|
| `setup_tools.sh` | pinned tool install, Liberty + cell-model preparation |
| `filter_lib.py`, `build_cell_models.py` | mark non-logic cells `dont_use`; one simulation file with all sky130_fd_sc_hd cells |
| `synth.tcl` (+ generated techmap) | RTL → gate level; large SRAMs → black boxes whose pins become ports |
| `dft.mk` | make targets (included from the top-level `Makefile`) |
| `fix_bench.py` | make nl2bench output digestible by Atalanta; tie `rst_n` inactive |
| `sram_model.v`, `gl_wrapper.py`, `run_gl_tests.py` | re-attach SRAM models and run the **unchanged** cocotb tests on a netlist |
| `scan_apply.py` | map ATPG patterns onto the scan chain, shift/capture/shift testbench, compare every bit |
| `fault_sample.py` | stuck-at injection into a (small) scan netlist; patterns must expose each fault |
| `report.py` | collects the numbers from the logs |
| `xcheck_pe.sh` | one processing element: Fault's own random ATPG vs Atalanta, plus fault injection |

Knobs: `DFT_TOOLS` (tool dir), `DFT_APPLY_K` (patterns applied through the chain, default 64),
`DFT_ATALANTA_OPTS` (default `-s 1 -u -v`; `-b 100 -B 100` is the higher-effort run).
