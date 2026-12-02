# 06 — DFT: Scan Insertion and Stuck-at ATPG

> A small, reproducible open-source DFT flow for the default 4×4 core (`llm_decode_top`, N = 4):
> scan-chain insertion, stuck-at ATPG with a coverage report, and checks that the inserted DFT does not break
> function. **Every number in this document was produced by the scripts in `dft/` (`make dft`, `make dft-extras`)
> and is quoted from their logs.** `rtl/` is not modified; the flow works on the gate-level netlist.
> Not implemented, so not claimed: MBIST, compression, transition/at-speed ATPG, STA or hold-fixing, ATE-ready
> pattern formats, multiple scan chains, a BSDL file.

---

## 1. Flow at a glance

```
rtl/*.v ──Yosys 0.33──▶ llm_decode_top.nomem.v   sky130_fd_sc_hd netlist, 4 SRAMs cut out, SRAM pins = ports
                              │
                              ├──Fault chain──▶ llm_decode_top.scan.v   1 scan chain, boundary-scan collar
                              │                       │
                              │                       ├─ cocotb tests, scan off ........ function unchanged?
                              │                       └─ shift / capture / shift-out .... patterns apply?
                              └──Fault cut ─▶ nl2bench ─▶ Atalanta ─▶ patterns + coverage
```

| Stage | Tool | Output (`build/dft/`) |
|-------|------|----------------------|
| `dft-synth` | Yosys 0.33, `dft/synth.tcl` | `llm_decode_top.nomem.v`, `synth_stat.rpt`, `sram_map.txt` |
| `dft-chain` | Fault 0.9.4 `chain` (Yosys-based) | `llm_decode_top.scan.v`, `chain.log` (Fault verifies the chain by shifting a pattern through it) |
| `dft-atpg` | Fault `cut` → `nl2bench` → Atalanta 2.0 | `atpg/core.test` (patterns + expected responses), `atpg/atalanta.log` |
| `dft-verify-func` | Icarus + the **unchanged** `tb/test_llm_core.py` | `gl_noscan_tests.log`, `gl_scan_tests.log` |
| `dft-verify-scan` | `dft/scan_apply.py` + Icarus | `scan_apply.log` |
| `dft-report` | `dft/report.py` | `dft_report.txt` |

Extras (`make dft-extras`): a higher-effort ATPG run, a JTAG TAP, and a single-PE cross-check with fault injection.

---

## 2. Toolchain and feasibility

Nothing was preinstalled. What was checked and what was used:

| Tool | Status here | Used for |
|------|-------------|----------|
| Yosys 0.33, Icarus 12.0 (Ubuntu packages) | installed with `apt` | synthesis, gate-level simulation |
| **Fault 0.9.4** (AUCOHL, PyPI wheel `fault-dft`) | installed with `pip`; runs end to end | scan chain, boundary scan, JTAG TAP, netlist cut |
| **Atalanta 2.0** (`hsluoyz/Atalanta`, commit `a8e07fe`) | built from source with `g++` | deterministic stuck-at ATPG (FAN) and fault simulation |
| sky130_fd_sc_hd Liberty (`tt_025C_1v80`, from OpenROAD-flow-scripts `58710a4`) + SkyWater functional Verilog models (PyPI `sky130==1.0.0`) | downloaded by `dft/setup_tools.sh` | technology mapping, simulation models |
| OSS CAD Suite | **not usable**: GitHub release downloads are blocked in this environment | — (Yosys/Icarus come from `apt`, so SymbiYosys/`make formal` were not run here) |
| OpenROAD scan insertion | **not evaluated**: the only PyPI `openroad` wheel is an unverified 0.0.1 build with no metadata, and no other OpenROAD build was available | — |

**Fault's own ATPG** (random-pattern generation graded by Icarus fault simulation) works but does not scale to the
core: on one PE (679 gates, 2 670 fault sites) it needs 15–29 s; the core has about 30× the gates and 115 396
collapsed faults (I did not run it on the core; I expect hours). So the full-core ATPG engine is Atalanta, fed with the
combinational model that Fault's `cut` produces. With `-m 0`, Fault's `atpg` aborted with `Illegal instruction` (it traps in
its compaction step after writing an empty vector list), so that option is not used.

Atalanta has two quirks that the flow works around (`dft/fix_bench.py`, `dft.mk`): it rejects the `VDD()/VSS()`
tie cells and floating inputs that `nl2bench` emits, and its default random seed is the clock, so runs differ
slightly; the flow pins `-s 1` (a clean re-run reproduced every number below).

---

## 3. Design choices

### 3.1 Memories: black boxes with a scan collar (chosen), not flops

The core has seven inferred memories (Yosys `$mem_v2`):

| Memory | Size | Treatment |
|--------|------|-----------|
| `u_kv.kmem`, `u_kv.vmem` (KV cache) | 68 × 64 b each | **black box** |
| `u_pp.mem0`, `u_pp.mem1` (ping-pong banks) | 128 × 32 b each | **black box** |
| `tile_row` (tile former, async read) | 4 × 128 b | flops, scanned |
| `meta_end`, `meta_rows` | 2 × 1 b, 2 × 8 b | flops, scanned |

The rule is "synchronous 1R1W memory of at least 2 048 bits" (`DFT_SRAM_MIN_BITS`). **Why not map them to flops:** the four
SRAMs hold 16 896 bits. A plain Yosys `synth` with every memory mapped to flops gives 21 257 flops (the netlist here has 4 167), and a full-scan ATPG model of the SRAM arrays says nothing about how a real SRAM macro fails; nobody scans
bit-cell arrays. **How the black boxes are handled:** `dft/synth.tcl` replaces each array with a black box and promotes
every pin to a port of `llm_decode_top` (`sram_u_kv_kmem_RD_DATA[63:0]`, `..._WR_ADDR`, `..._WR_EN`, …). `fault chain` puts a
boundary-scan cell on every port, so the SRAM interface becomes a **scan collar**: the 192 read-data bits are
*driven* from scan flops during test, and the 256 write-data/address/enable/read-enable bits are *captured* by scan
flops. Logic between the SRAMs and the rest of the core is therefore fully controllable and observable. The clock of the memory is not
exposed. The SRAM read register is inside the memory macro (Yosys merged it into the memory port), so no functional
flop is lost.

**Limitations of this choice**
* The bit-cell arrays, address decoders and sense paths of the four SRAMs are **not tested at all**. That is what
  **MBIST** is for; it is future work and was not implemented.
* The collar costs a mux in each SRAM read-data path (transparent when `test = 0`), plus 448 boundary flops.
* Treating read data as freely controllable is the standard assumption when the memory is tested separately.
* The functional gate-level simulations put a behavioural SRAM model (`dft/sram_model.v`) back behind the ports.

### 3.2 Scan architecture

* **One chain**, 4 910 bits, in the order Fault records in the netlist metadata: `sin` → 323 input-boundary cells (131 functional
  inputs + 192 SRAM read-data bits) → 4 167 internal flops → 420 output-boundary cells (164 functional outputs + 256 SRAM
  write/address/enable bits) → `sout`. Fault supports one chain only.
* **Cell style:** Fault keeps the library flop (`dfxtp_1`) and puts a `mux2` in front of its D pin; it does not use the
  library scan flop (`sdfxtp_1`: 26.28 µm² against 20.02 + 11.26 = 31.28 µm² for flop + `mux2_1`).
* **Ports added:** `sin`, `sout`, `shift`, `test`, `tck`.

| Mode | `test` | `shift` | Behaviour |
|------|:------:|:-------:|-----------|
| Functional | 0 | 0 | boundary cells transparent; flops capture functional D |
| Shift | 1 | 1 | the chain shifts one position per `clk`/`tck` pulse |
| Capture | 1 | 0 | one pulse: internal flops capture functional D, output cells capture the core outputs, input cells hold |

Boundary cells are clocked by `tck`, internal flops by `clk`; the testbench pulses both together.

### 3.3 Clock and reset

* One clock domain (`clk`); no clock gating, latches, or multiple domains in the design, so there is nothing to
  handle for clock muxing, lock-up latches or CDC.
* All functional resets are **synchronous** (`if (!rst_n)` in logic). The 743 boundary flops are `dfrtp_1` cells with
  an asynchronous reset from `rst_n`, so `rst_n` cannot toggle between shift and capture. **`rst_n` is held inactive
  (1) during test, and the ATPG model ties it to 1** (`fix_bench.py --tie1 rst_n`). Faults that need `rst_n = 0` are
  therefore untestable under this constraint; the effect is quantified in §4.3.

### 3.4 ATPG model and coverage definitions

`fault cut` turns every flop into a pseudo-primary input (Q) and output (D); `nl2bench` rewrites the netlist as AND/OR/NOT/BUF
gates; Atalanta generates **stuck-at-0/1 patterns for the collapsed fault list of that model** and fault-simulates them
itself. The fault list belongs to the *pre-scan* combinational logic. Definitions used below:

* **fault coverage** = detected / all collapsed faults (this is the number Atalanta prints);
* **test coverage** = detected / (all − redundant), where *redundant* = proven untestable by Atalanta. Atalanta prints
  only the first; the second is computed from its printed counts.
* *Aborted* faults (backtrack limit reached) count as not detected in both.

---

## 4. Results

### 4.1 Netlist and DFT overhead (sky130_fd_sc_hd, Yosys 0.33 + ABC; SRAM arrays excluded)

| | Cells | Flops | Area (µm²) |
|---|------:|------:|-----------:|
| Non-scan netlist | 20 469 | 4 167 | 197 366.8 |
| Scan netlist (internal chain + boundary collar) | 26 664 | 4 167 `dfxtp` + 743 `dfrtp` = 4 910 | 274 701.0 |
| **Overhead** | **+30.3 %** | **+743 flops** | **+39.2 %** |
| + JTAG TAP (optional, §4.7) | 26 844 | +70 | 276 823.0 (+0.8 % over scan) |

Chain: **1 chain, 4 910 scan elements = 4 167 internal flops + 743 boundary/collar cells** (131 + 164 = 295 functional
I/O bits, 192 SRAM read-data bits, 256 SRAM write/address/enable bits). The 743 `dfrtp_1` flops alone are 743 × 25.02 =
18 593 µm². The remainder of the +77 334 µm² is the scan/boundary muxes; Fault re-synthesises after chaining, so I
did not split it further. The boundary collar is a large part of this core's overhead because the core has a wide
I/O and four SRAM interfaces.

### 4.2 Scan chain integrity (Fault)

```
Internal scan chain successfully constructed. Length: 4167
Boundary scan cells successfully chained. Length:  743
Total scan-chain length:  4910
Verifying scan chain integrity…
Scan chain verified successfully.
```

### 4.3 Stuck-at ATPG (Atalanta, `rst_n` tied inactive)

| | Default effort (`make dft`) | Higher effort (`make dft-atpg-hi`) |
|---|---:|---:|
| Atalanta options | `-s 1` (backtrack limit 10) | `-s 1 -b 100 -B 100` (backtrack limit 100 in both phases) |
| Collapsed faults | 115 396 | 115 396 |
| Detected | 114 073 | 114 301 |
| Redundant (proven untestable) | 974 | 993 |
| Aborted | 349 | 102 |
| **Fault coverage** (detected / all) | **98.854 %** | **99.051 %** |
| **Test coverage** (detected / (all − redundant)) | **99.695 %** | **99.911 %** |
| Patterns after compaction (before) | 8 672 (18 104) | 8 601 (18 200) |
| Scan test length (patterns × (4 910 + 1) + 4 910) | 42 593 102 cycles | 42 244 421 cycles |
| Atalanta CPU time | 331 s | 441 s |

```
3. Test pattern generation results      (default effort)
   Number of test patterns before compaction : 18104
   Number of test patterns after compaction  : 8672
   Fault coverage                            : 98.854 %
   Number of collapsed faults                : 115396
   Number of identified redundant faults     : 974
   Number of aborted faults                  : 349
```

**Why not 100 %.** The shortfall is 1 323 faults at default effort: 974 proved redundant plus 349 aborted.
* **Reset constraint.** An exploratory run with `rst_n` left as a free input (clock-based seed, so not reproducible by
  `make`) gave 773 redundant faults and 99.028 % fault coverage, i.e. the constraint costs about 200 more untestable
  faults and 0.17 points. 179 of the 1 323 faults in Atalanta's `-u -v` list sit on `rst_n` branches.
* **Aborts** are an effort limit: raising the backtrack limit from 10 to 100 cut them from 349 to 102 and added 0.2 points.
* **The remaining redundant faults** (roughly 770, the unconstrained figure) are structural redundancy in the mapped logic
  (saturation/clamp logic and constants left by ABC are the likely sources). I did not analyse them individually. In
  Atalanta's model a complex cell expands into several gates, and many listed faults are on internal nodes of such cells
  (names like `_14740_.1.0.0 /1`).
* The tie structure that `fix_bench.py` builds for the `rst_n` constraint adds a few redundant faults of its own.
* **Not covered by this number:** the scan muxes, boundary cells, TAP and SRAM collar are not in the ATPG fault list
  (it is built on the pre-scan netlist). They are exercised by the chain integrity test and the pattern-application run
  below, but they are not fault-graded.

### 4.4 Function is preserved (existing cocotb tests, unchanged, gate level)

The same `tb/test_llm_core.py` that checks the RTL bit-exactly against `tb/golden_model.py` runs against the netlists
through a generated wrapper named `llm_decode_top` (same parameters and ports; behavioural SRAM models re-attached; scan
ports tied low).

| DUT | Result | Simulated time |
|-----|--------|---------------:|
| RTL (`python tb/run_tests.py top`, for reference) | 4/4 pass | 752 200 ns |
| Gate-level, non-scan netlist | **4/4 pass** | 752 200 ns |
| Gate-level, **scan netlist**, `test = shift = 0` | **4/4 pass** | 752 200 ns |
| Gate-level, scan + JTAG TAP, TAP idle | **4/4 pass** | 752 200 ns |

```
** test_llm_core.test_autoregressive_decode   PASS      648440.00
** test_llm_core.test_corner_cases            PASS       95980.00
** test_llm_core.test_pingpong_prefetch       PASS        5720.00
** test_llm_core.test_empty_and_reconfig      PASS        2060.00
** TESTS=4 PASS=4 FAIL=0 SKIP=0                         752200.00
```

That is 120 decode steps and 31 208 INT32 results compared bit-exactly, per netlist. Three nets that the tests read
(`pp_wr_en`, `e_state`, `pp_bank_state`) are kept by `synth.tcl` (`keep` attribute, FSM recoding off) so the tests run unmodified.
Gate-level simulation is about 15× slower than RTL (about 2.5 min against 11 s for the main test).

### 4.5 Do the patterns actually apply? (scan shift / capture simulation)

`dft/scan_apply.py` maps Atalanta's patterns onto the real chain (order from the netlist's `FAULT METADATA`), generates a
testbench that for each pattern shifts 4 910 bits in (while shifting the previous response out), pulses one capture
clock with `shift = 0`, and compares **every defined response bit** against Atalanta's expected response. It runs on the
scan netlist with the cell models, i.e. at gate level. 64 patterns, evenly spaced across the 8 672, were applied (each
costs about 4.9 k cycles of simulation; all 8 672 would take hours):

```
build/dft/scan_apply: L=4910 chain bits, 64 of 8672 patterns, ...
SCAN_APPLY patterns=64 chain_len=4910 checked_bits=314240 mismatches=0
SCAN_APPLY_PASS
```

This confirms that the chain order, the cut model, the `nl2bench` translation and the capture protocol agree for those 64 patterns
(it is a consistency check of the pattern *application*; fault grading is Atalanta's). The check is discriminating:
on the single-PE netlist the same script with the wrong bit order for buses reports 260 mismatches, and a no-op fault is
not flagged while `rst_n` stuck low is (§4.6).

### 4.6 Cross-check on one processing element (`make dft-xcheck-pe`)

The PE (`rtl/pe.v`: 679 gates, 119 flops, 71 boundary cells, chain length 190) is small enough for Fault's own
fault simulation and for exhaustive fault injection.

| Engine | Fault universe | Result |
|--------|---------------|--------|
| Fault random ATPG (100 vectors, compacted to 18–19 in two runs; Icarus fault simulation) | 2 670 fault sites | 99.326 % |
| Atalanta, `rst_n` tied | 4 516 collapsed faults, 34 redundant, 18 aborted | fault coverage 98.849 %, test coverage 99.598 %, 339 patterns |
| All 339 Atalanta patterns through the PE scan chain | 64 410 bits | 0 mismatches |
| **Fault injection into the PE scan netlist** (`fault_sample.py`) | every gate-output net (1 125 nets, scan glue included) forced stuck-at-0 and stuck-at-1 = 2 250 faults | **2 250 / 2 250 detected**, 0 simulation errors |
| Harness controls | `rst_n` forced to its fault-free value 1 → not detected; `rst_n` stuck-at-0 → detected | as expected |

The two ATPG numbers use different fault universes and cannot be compared directly. The fault-injection result is
an independent check on the real scan netlist (it does not reuse Atalanta's fault simulator), but it covers only
**stem faults on gate and flop outputs**: input-pin (branch) faults and faults inside complex cells, where most of
Atalanta's redundant faults live, are not injected. So 100 % there does not contradict 98.85 % / 99.60 % in Atalanta's
fault model. It was not run on the core (each fault needs a full pattern run).

### 4.7 JTAG TAP (optional, `make dft-tap`)

`fault tap` adds a TAP controller (`tck`, `tms`, `tdi`, `tdo`, `trst`) in front of the scan netlist. Fault's own integrity simulation
(preload chain instruction, shift the whole 4 910-bit chain through TDI/TDO) passes
(`Tap port verified successfully`), and the cocotb regression passes with the TAP idle (§4.4). Patterns were **not**
applied through JTAG, and no BSDL file or custom IDCODE is provided.

---

## 5. Known limitations

* **Memories are not tested** (§3.1): bit-cell arrays, decoders and sense paths. MBIST is future work.
* **Fault model:** single stuck-at only. No transition/at-speed or bridging faults, no IDDQ.
* **Fault universe:** Atalanta's collapsed faults on a primitive-gate model of the *pre-scan* netlist. The DFT logic itself
  (scan muxes, boundary cells, TAP, collar) is not fault-graded. The numbers are not comparable with a commercial tool's
  cell-pin fault list or its test-coverage definition.
* **Coverage is Atalanta's own fault simulation.** It was cross-checked by applying 64 of 8 672 patterns through the
  chain (response match) and by fault injection on one PE only. The full pattern set was not applied in gate-level simulation.
* **Reset:** `rst_n` is tied inactive in test (§3.3); reset-path faults are untestable.
* **Test time:** 8 672 uncompressed patterns × 4 911 cycles ≈ 42.6 M clock cycles on a single 4 910-bit chain.
  No compression (EDT/XOR), no chain balancing, no multiple chains.
* **Timing is not analysed:** no STA, no hold fixing on the scan path, no scan-enable buffering, no clock-tree or
  power analysis. The mapped netlist is not placed or routed. The library technology is sky130 only because it has an open Liberty
  (the project's FPGA results are in doc 04).
* **Scan cell:** Fault builds scan flops from `dfxtp_1` + `mux2_1`, not the library scan flop, and always adds boundary
  scan to every port bit except `clk` and `rst_n`, which inflates the overhead for a core with wide I/O.
* **Synthesis tool:** Yosys 0.33 from Ubuntu (the existing `docs/04` flow used Yosys 0.69); the gate-level numbers here are
  not comparable with the FPGA numbers in doc 04.

---

## 6. Reproduce

```bash
make dft-setup          # ~20 s: venv, Fault 0.9.4, Atalanta, sky130 Liberty + models (build/dft_tools)
make dft                # ~15 min on 4 cores: synth, chain, ATPG, gate-level regression x2, scan check, report
make dft-extras         # ~20 min: higher-effort ATPG, JTAG TAP + regression, single-PE cross-check + fault injection
cat build/dft/dft_report.txt
```

Prerequisites: `yosys`, `iverilog`, `g++`, `git`, `python3` ≥ 3.10 (e.g. `sudo apt-get install yosys iverilog g++ git python3-venv`).
Single stages: `make dft-synth dft-chain dft-atpg dft-verify-func dft-verify-scan dft-report`. Knobs: `DFT_APPLY_K`
(patterns applied through the chain, default 64), `DFT_ATALANTA_OPTS` (default `-s 1 -u -v`).
Timing of the clean-room runs used for this document: `make dft` 14 min 34 s, `make dft-extras` 19 min 44 s.

## 7. Future work

MBIST for the four SRAMs (March test engine behind the collar); scan compression and multiple balanced chains; library scan
flops and an OpenROAD-based insertion with timing-aware ordering; transition-fault ATPG; STA with scan constraints; applying
the full pattern set through JTAG; a BSDL file.
