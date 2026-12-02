# Edge LLM Decode Core

![RTL](https://img.shields.io/badge/RTL-Verilog--2001-blue)
![Simulation](https://img.shields.io/badge/cocotb-16%2F16%20PASS-brightgreen)
![Formal Golden](https://img.shields.io/badge/Z3%20Formal%20Golden-19%2F19%20PROVED-brightgreen)
![Formal RTL](https://img.shields.io/badge/SymbiYosys%20RTL-6%2F6%20UNBOUNDED-brightgreen)
![Mutation](https://img.shields.io/badge/Mutation%20Testing-9%2F9%20Mutants%20Caught-brightgreen)
![DFT](https://img.shields.io/badge/DFT-scan%20chain%20%2B%20stuck--at%20ATPG-blue)

**A synthesizable Verilog-2001 StreamingLLM decode accelerator: Attention-Sink + circular sliding-window
KV cache (fixed 68 rows), on-the-fly INT8→INT4 quantisation, a dual-bank ping-pong buffer that hides operand
prefetch behind compute, and an INT8 4×4 systolic array with INT32 accumulators (8×8 also verified).**
It is verified by a 3-tier stack: cocotb against a bit-exact Python golden model, Z3 bit-vector proofs of the
datapath, and Yosys/SymbiYosys **unbounded** proofs on the real RTL through `bind`-attached SVA, all cross-checked by mutation testing.

Decode is limited by memory bandwidth, not compute. Every generated token re-reads the whole
KV cache for a handful of multiply-accumulates. This core combines an INT8 systolic array with a
KV-cache controller that attacks the **memory wall** from two sides:

| Lever | Mechanism in RTL | Effect |
|-------|------------------|--------|
| **Bound the cache** | Attention Sinks (4 pinned prompt tokens) + power-of-2 circular sliding window (64 tokens), `slot = SINK + (head_ptr & (W−1))` | Fixed 68-row cache, so decoding can run forever with no out-of-memory stall and no re-allocation. Softmax stays stable because the sink tokens keep their share of the normaliser (StreamingLLM) |
| **Shrink every byte** | Sub-byte **INT4** storage (two signed nibbles per byte), hardware quantise-on-write and sign-extend/dequantise-on-read | 50 % KV storage and read bandwidth, 2× attention arithmetic intensity, half the SRAM bit-lines toggled per row |
| **Hide the external memory** | Ping-pong (double-buffered) operand banks | The next step's Q/P operands stream in while the array computes |

Everything is verified bit-exactly against a Python golden model with cocotb, and taken through
synthesis and place & route with open-source tools.

---

## Streaming Datapath

```mermaid
flowchart LR
    S["s_axis<br/>AXI4-Stream in"] --> P["Command parser<br/>CFG / APPEND / LOAD / SCORE / CONTEXT / CLEAR"]
    P -- "APPEND (k_t, v_t)" --> Q["INT8 to INT4<br/>round-half-up quantiser<br/>+ nibble pack"]
    Q --> KV
    subgraph KV["kv_cache_controller: 68-row K and V SRAM"]
        direction TB
        SK["Rows 0..3<br/>Immutable Attention Sinks"]
        WN["Rows 4..67<br/>64-row circular window<br/>slot = SINK + (head and 63)"]
    end
    KV --> U["INT4 to INT8 dequantiser<br/>sign-extend, shift = min(sigma, 4)"]
    P -- "LOAD (Q / P operands)" --> PP
    subgraph PP["ping_pong_buffer"]
        direction TB
        BA["Bank A: FILLING<br/>(prefetch of next operand)"]
        BB["Bank B: COMPUTE<br/>(feeding the array)"]
        BA <-. "swap on commit / release" .-> BB
    end
    U --> SA["4x4 systolic array<br/>INT8 x INT8, INT32 accumulators"]
    PP --> SA
    SA --> CAP["capture + serializer"]
    CAP --> M["m_axis<br/>AXI4-Stream out (INT32)"]
```

The ping-pong banks carry the Q / P operands, so the next operand streams in while the array computes on
the other bank. K and V reach the array through the quantised cache and the unpacker.

## Verification Architecture

```mermaid
flowchart TB
    G["Golden Python model<br/>tb/golden_model.py<br/>bit-exact reference"]
    subgraph T1["Tier 1: simulation"]
        C["cocotb RTL regression<br/>Icarus, 16 tests, 4 configs<br/>random valid / ready"]
    end
    subgraph T2["Tier 2: Z3 SMT bit-vector proofs"]
        Z["fv/test_formal_golden.py<br/>19 proof groups<br/>quantiser, overflow, pointers, read FSM"]
    end
    subgraph T3["Tier 3: RTL formal"]
        Y["Yosys read_slang + SymbiYosys + Z3<br/>SVA attached with bind<br/>k-induction + cover"]
    end
    R[("rtl/*.v<br/>pure Verilog-2001")]
    M{{"Mutation testing<br/>9 broken RTL / model variants"}}
    G <--> C
    G <--> Z
    C --> R
    Y --> R
    Z -. "models RTL expressions" .-> R
    M -. "each mutant must be rejected" .-> C
    M -. "each mutant must be rejected" .-> Y
```

### Formal verification and mutation highlights

| Area | What is proved | Method |
|------|----------------|--------|
| Ping-pong buffer (RTL) | Banks never both `FILLING` or both `COMPUTE`; a `COMPUTE` bank is never written; a `COMPUTE` bank leaves only through release; deadlock-free; all 8 bank/state combinations, the A/B overlap and the full loop reachable | SymbiYosys k-induction (**unbounded**) + cover |
| `m_axis` backpressure (RTL) | While `tvalid && !tready`: `tvalid` held, `tdata` and `tlast` unchanged; proved at N=2 and at the default N=4 build | SymbiYosys k-induction (**unbounded**) + cover |
| Cache pointers | `slot(head+1)` is the ring successor for every 32-bit `head`, including the `2^32` wrap (`0xFFFFFFFF → 0`); all writes stay in the 68 rows; sinks are never overwritten | Z3 |
| Dequantiser | `shift ≤ 4` is exactly what makes the 8-bit lane overflow-free: proved safe with the clamp, and an overflow witness exists at shift 5 | Z3 |
| Quantiser, PE, read FSM | RTL quantiser equals spec for all 2048 inputs; INT8×INT8 fits INT16; INT32 accumulator never wraps; read FSM matches the golden model | Z3 + co-simulation |
| Mutation testing | **9/9 mutants caught**: 7 RTL mutants rejected by the formal assertions, 2 simulation mutants rejected by cocotb | `fv/test_formal_rtl.py`, [doc 03 §4.4](docs/03_verification_guide.md) |

Full property list, mutant table and limits: [`docs/05_formal_verification.md`](docs/05_formal_verification.md).

---

## Architecture at a Glance

```
             s_axis (d_k×8 b)                                          m_axis (N×32 b INT32 row)
                  │                                                               ▲
         ┌────────▼────────┐  LOAD (prefetch)   ┌──────────────────────┐          │
         │ Command parser  ├───────────────────►│ ping_pong_buffer     │          │
         │ CFG APPEND LOAD │                    │ Bank A ◄─► Bank B    │          │
         │ SCORE CONTEXT   │                    └──────────┬───────────┘          │
         │ CLEAR           │                               │ Qᵀ / Pᵀ column       │
         └──┬──────────┬───┘                               ▼                      │
     APPEND │          │ SCORE/CONTEXT          ┌──────────────────────┐   ┌──────┴──────┐
   ┌────────▼──────────▼─────────┐              │ feed: operand align, │   │ capture +   │
   │ kv_cache_controller         │              │ first/last tagging   │   │ serializer  │
   │ INT8→INT4 quantise + pack   │              └──────────┬───────────┘   └──────▲──────┘
   │ K SRAM 68×64b │ V SRAM      │                         ▼                      │
   │ [S0..S3 | circular W=64]    │              ┌──────────────────────┐          │
   │ Read FSM: sinks → window    ├──► unpack ──►│ systolic_array N×N   ├──────────┘
   └─────────────────────────────┘   INT4→INT8  │ INT8×INT8→INT32 PEs  │
                                     sext ≪ σ   └──────────────────────┘
```

* **SCORE** computes `S[τ][h] = Σ_d K[τ][d]·Q[h][d]`, the attention logits of N grouped-query heads
  over the whole cached context (N tokens × N heads per tile).
* **CONTEXT** computes `O[h][c] = Σ_τ P[h][τ]·V[τ][c]`, the attention-weighted value sum
  (N heads × N dims per pass).
* The softmax runs on the host between the two (a scalar, low-bandwidth, non-linear step), so
  the array stays a pure, bit-exact integer engine.

Dataflow for one decode step:
`APPEND(k_t, v_t) → LOAD Qᵀ → SCORE → host softmax → LOAD Pᵀ → CONTEXT`.
The LOAD for the next operand overlaps the current compute through the ping-pong banks.

---

## Repository Layout

```
rtl/                      synthesizable Verilog-2001
  pe.v                    INT8 MAC, 3-stage pipeline, operand isolation, INT32 accumulator
  systolic_array.v        N×N output-stationary mesh, ingress + skew registers, zero padding
  ping_pong_buffer.v      dual-bank SRAM, EMPTY/FILLING/READY/COMPUTE bank FSM
  kv_unpack_dequant.v     packed INT4×2 → sign-extended, shifted INT8 lanes
  kv_cache_controller.v   sink/window addressing, INT4 quantise+pack, two-phase read FSM
  llm_decode_top.v        AXI4-Stream wrapper, parser, compute engine, capture/serializer
tb/
  golden_model.py         bit-exact reference (quantiser, packing, cache, INT32 GEMM, protocol)
  test_kv_cache.py        KV cache + unpacker unit tests
  test_llm_core.py        end-to-end AXI tests (decode loop, corners, ping-pong, reconfig)
  tb_utils.py             AXI4-Stream source/sink with random valid/ready
  kv_cache_tb_top.v       KV test harness;  vcd_dump.v  optional VCD dumper
  run_tests.py            cocotb + formal runner (no make required)
fv/
  test_formal_golden.py   Z3 bit-vector proofs of the datapath
  test_formal_rtl.py      Yosys/SymbiYosys runner: RTL proofs, covers, mutation tests
  sva/                    external SystemVerilog assertions + bind files
  pp_buffer.sby           SymbiYosys config, ping_pong_buffer
  llm_axis.sby            SymbiYosys config, llm_decode_top m_axis
scripts/
  synth.tcl               Yosys (xc7 + ECP5 + nextpnr) / Vivado non-project synthesis
  llm_decode_top.gtkw     GTKWave signal layout
dft/                      open-source DFT flow: scan insertion + stuck-at ATPG (netlist level, rtl/ untouched)
  synth.tcl               RTL -> sky130 netlist, SRAM arrays cut out (pins become ports = scan collar)
  setup_tools.sh          pinned install: Fault 0.9.4, Atalanta 2.0, sky130 Liberty + cell models
  dft.mk                  make dft-* targets (included by the Makefile)
  scan_apply.py           ATPG patterns -> scan shift/capture testbench, bit-by-bit response check
  gl_wrapper.py, run_gl_tests.py, sram_model.v   unchanged cocotb tests on the gate-level netlists
  fix_bench.py, fault_sample.py, report.py, xcheck_pe.sh   Atalanta glue, fault injection, report, PE cross-check
  README.md               one-page usage
docs/                     design documentation (see the index below)
Makefile                  sim_kv / sim_top / sim_top8 / formal / check / wave / synth / clean
                          dft-setup / dft / dft-extras (+ dft-synth dft-chain dft-atpg dft-atpg-hi dft-tap
                          dft-verify-func dft-verify-scan dft-report dft-xcheck-pe dft-clean)
```

---

## Quickstart

### 1. Tools

| Tool | Purpose | Install |
|------|---------|---------|
| Icarus Verilog ≥ 12, Yosys, nextpnr-ecp5, GTKWave | simulation, synthesis, P&R, waves | Easiest: one [OSS CAD Suite](https://github.com/YosysHQ/oss-cad-suite-build/releases) download (Linux/macOS/Windows) |
| Python ≥ 3.9 + cocotb 2.x | testbench | `python -m pip install -r requirements.txt` |
| GNU make (optional) | shortcuts | Every target is a one-line command you can run directly |

```bash
# Linux / macOS
source /path/to/oss-cad-suite/environment
python -m pip install -r requirements.txt
```

```powershell
# Windows PowerShell (use a regular CPython for cocotb; the suite supplies iverilog/yosys)
. C:\path\to\oss-cad-suite\environment.ps1
python -m pip install -r requirements.txt
```

### 2. Run the tests

```bash
python tb/golden_model.py            # golden-model self-test
python tb/run_tests.py kv            # KV cache unit tests          (make sim_kv)
python tb/run_tests.py top           # end-to-end, 4x4 array        (make sim_top)
python tb/run_tests.py top8          # end-to-end, 8x8 array        (make sim_top8)
python tb/run_tests.py top_w1        # end-to-end, 32-bit result port (make sim_top_w1)
python tb/run_tests.py formal        # Z3 + Yosys/SymbiYosys proofs (make formal)
python tb/run_tests.py all           # all sims + formal            (make check)
```

Expected tail:

```
[run_tests] .../sim_build/kv/results.xml: 4/4 passed
[run_tests] .../sim_build/top/results.xml: 4/4 passed
[run_tests] .../sim_build/top8/results.xml: 4/4 passed
[run_tests] .../sim_build/top_w1/results.xml: 4/4 passed
[run_tests] formal: test_formal_golden.py: PASS
[run_tests] formal: test_formal_rtl.py: PASS
[run_tests] OVERALL: PASS
```

The `formal` target runs `fv/test_formal_golden.py` (Z3 bit-vector proofs) and `fv/test_formal_rtl.py`
(Yosys + SymbiYosys + Z3 on the RTL, with `bind`-attached SVA). The second needs `yosys` (slang plugin),
`sby` and `z3` from the OSS CAD Suite; the runner also looks in `$OSS_CAD_SUITE` and `~/oss-cad-suite`.

Knobs: `CORE_SEED=<n>` changes the random stimulus, and `CORE_STEPS=<n>` sets the decode-loop length
(minimum 100).

### 3. Open waveforms

```bash
make wave
# or, without make:
python tb/run_tests.py top --waves --testcase test_empty_and_reconfig
gtkwave sim_build/top/dump.vcd scripts/llm_decode_top.gtkw
```

### 4. Synthesize

```bash
yosys -c scripts/synth.tcl                         # make synth   (N=4)
SYNTH_N=8 SYNTH_OUT=build/synth_n8 yosys -c scripts/synth.tcl   # make synth8
vivado -mode batch -source scripts/synth.tcl       # make vivado  (if Vivado is installed)
```

Reports land in `build/synth/`: `yosys_xc7_*.rpt` (Xilinx 7-series resources),
`yosys_ecp5_util.rpt`, and `nextpnr_ecp5.log` (placed-and-routed Fmax and critical path).

### 5. DFT: scan chain + stuck-at ATPG

```bash
make dft-setup     # once, ~20 s: Fault 0.9.4, Atalanta, sky130 Liberty (needs yosys, iverilog, g++, git)
make dft           # ~15 min: synth, scan insertion, ATPG, gate-level checks -> build/dft/dft_report.txt
make dft-extras    # optional: higher-effort ATPG, JTAG TAP, single-PE cross-check + fault injection
```

Details, design choices and limitations: [docs/06_dft.md](docs/06_dft.md).

---

## Results

### Verification (all passing)

| Suite | Tests | Highlights |
|-------|-------|------------|
| KV cache (`kv`) | 4/4 | All 16 INT4 codes × all lanes × 8 shift settings; all 256 INT8 inputs quantised × 5 scales; sinks unchanged across 3+ window wraps; read/write collision guard never violated |
| Core 4×4 (`top`) | 4/4 | 120 decode steps, **31 208 INT32 results bit-exact** under random `tvalid` gaps and 45 % `tready` stalls; saturation / zero / alternating-polarity corners; ping-pong backpressure |
| Core 8×8 (`top8`) | 4/4 | Same suite, **62 416 results bit-exact** |
| Core 4×4, 32-bit result port (`top_w1`) | 4/4 | Same suite through the narrow port (`OUT_LANES = 1`) |
| Formal, Z3 (`fv/test_formal_golden.py`) | 19/19 | Quantiser / dequantiser equivalence, no-overflow, cache pointer invariants, read-FSM co-simulation against the golden model, PE and accumulator bounds |
| Formal, RTL (`fv/test_formal_rtl.py`) | 6/6 | Yosys + SymbiYosys + Z3 on the real RTL via `bind`ed SVA: ping-pong banks never both `FILLING` / `COMPUTE`, no write into a `COMPUTE` bank, deadlock-free, every FSM state covered; `m_axis` `tdata` / `tlast` / `tvalid` stable under backpressure (k-induction, unbounded); 7/7 RTL mutants caught |

### DFT: scan insertion + stuck-at ATPG (sky130_fd_sc_hd, open-source flow)

Gate-level, 4×4 core, produced by `make dft` / `make dft-extras` (details and caveats in [docs/06_dft.md](docs/06_dft.md)).

| Item | Result |
|------|--------|
| Scan structure | 1 chain, 4 910 scan elements = 4 167 internal flops + 743 boundary/collar cells; Fault's chain-integrity test passes |
| Memories | the four SRAMs (16 896 bits) are cut out and their pins scanned as a collar; the arrays themselves are **not tested** (MBIST is future work) |
| Area overhead | 197 367 → 274 701 µm² (**+39.2 %**), cells 20 469 → 26 664 (+30.3 %), SRAM arrays excluded |
| Stuck-at ATPG (Atalanta, 115 396 collapsed faults, `rst_n` tied inactive) | **98.854 % fault coverage / 99.695 % test coverage**, 8 672 patterns (higher effort: 99.051 % / 99.911 %, 8 601 patterns) |
| Function preserved | the unchanged cocotb suite passes **4/4** on the gate-level scan netlist with scan off (also on the non-scan netlist and with a JTAG TAP idle) |
| Patterns apply | 64 patterns shifted through the 4 910-bit chain in gate-level simulation: 314 240 response bits, 0 mismatches |
| Independent check (one PE) | all 2 250 stuck-at faults on gate-output nets of the PE scan netlist are detected by its patterns |

Not implemented: MBIST, compression, transition ATPG, STA, multiple chains.

### Post-route FPGA PPA (Lattice ECP5 LFE5UM-85F, speed 8)

Yosys `synth_ecp5` + nextpnr-ecp5, 200 MHz target, default 4×4 core (`build/synth`):

| Resource | Used | Notes |
|----------|------|-------|
| `LUT4` | 3 966 | 4 890 `TRELLIS_COMB` including carry / wide-mux sites |
| `TRELLIS_FF` | 4 495 | |
| `DP16KD` block RAM | 6 | 4 hold the INT4 K/V cache, 2 the ping-pong banks |
| `MULT18X18D` DSP | 16 | one per PE |
| Fmax | 140.3 MHz (reported run); 135.5–142.4 MHz across 6 seeds | 200 MHz target **not met**, bounded by EBR clock-to-out and a combinational MULT18 (docs/04 §4) |

Reproduce: `python tb/run_tests.py all` (sims + formal), then `yosys -c scripts/synth.tcl` (reports in `build/synth/`).

### Implementation

See [`docs/04_ppa_and_synthesis.md`](docs/04_ppa_and_synthesis.md) for the full tables. All figures
are from Yosys/nextpnr runs of this RTL.

| Metric | 4×4 core | 8×8 core |
|--------|----------|----------|
| Multipliers | 16 DSP48E1 / 16 MULT18 | 64 DSP48E1 / 64 MULT18 |
| LUT / FF (Xilinx 7-series, Yosys) | 2 995 / 3 596 | 8 378 / 9 819 |
| Block RAM (Xilinx / ECP5) | 2 RAMB36 + 2 RAMB18 / 6 DP16KD | 4 RAMB36 / 8 DP16KD |
| Post-route Fmax, ECP5-85F speed 8 (nextpnr, 6 seeds) | 135.5–142.4 MHz | 108.2–122.0 MHz¹ |
| Decode step, full 68-token context (measured cycles) | 675 cycles, 81 % MAC utilisation | 421 cycles, 65 % (453 / 60 % with the 4-lane port used for P&R) |
| Sustained throughput at the reported Fmax | 3.62 GOPS (peak 4.49) | 8.31 GOPS (peak 13.84), 4-lane P&R build |
| INT4 saving | KV cache: 2 RAMB36 instead of 4 (−50 %), for ≈ 690 LUTs of quantiser + unpacker | same |

The result port is `OUT_LANES × 32` bits, default one array row (N INT32s) per beat. Widening it
from 32 bits halved the 8×8 decode step (837 → 421 cycles) for +21 % LUTs.

¹ The ECP5 place-and-route of the 8×8 core uses a 4-lane (128-bit) result port, because a 256-bit
port needs more pins than the ECP5-85F package has.

The 200 MHz target is not met on ECP5. The remaining critical paths are bounded by ECP5 hard blocks
(EBR clock-to-out and a combinational MULT18), and docs/04 §4 has the closure log and next steps.
Vivado was not available when these reports were produced; `make vivado` runs the provided
non-project flow.

---

## Documentation Index

| Document | Contents |
|----------|----------|
| [01 — System Architecture](docs/01_system_architecture.md) | Single-query attention math, GQA mapping, arithmetic-intensity proof and roofline (why decode is memory-bound), attention-sink softmax stability, INT4 quantisation and packing, block diagrams, host protocol |
| [02 — Microarchitecture & RTL](docs/02_microarchitecture_and_rtl.md) | Module hierarchy, signal dictionaries, parser/engine FSMs, tile-overlap rules, **measured** cycle-by-cycle timeline, synthesis guidelines (latches, resets, memory collisions) |
| [03 — Verification Guide](docs/03_verification_guide.md) | cocotb ↔ VPI bridge, golden model, every test and what it proves, VCD/GTKWave guide, coverage matrix, assertion checklist, mutation checks |
| [04 — PPA & Synthesis](docs/04_ppa_and_synthesis.md) | Resource utilisation, INT4 BRAM savings vs. unpacker/quantiser LUT cost, critical-path analysis and the timing-closure log, sustained GOPS and effective GB/s, scaling to 8×8 |
| [05 — Formal Verification](docs/05_formal_verification.md) | Every proven property: Z3 bit-vector proofs and Yosys/SymbiYosys RTL proofs (bank exclusion, deadlock freedom, AXI backpressure), covers, mutation tests, limits |
| [06 — DFT: Scan & ATPG](docs/06_dft.md) | Open-source scan-insertion and stuck-at ATPG flow (Yosys, Fault, Atalanta, sky130): memory handling, scan architecture, coverage and overhead results, gate-level function checks, JTAG TAP, limitations, exact reproduction commands |

---

## Design Parameters

| Parameter | Default | Constraint |
|-----------|---------|------------|
| `N` | 4 | Array is N×N; tested at 4 and 8 |
| `HEAD_DIM` | 16 | Multiple of N, even |
| `SINK_COUNT` | 4 | ≥ 1 |
| `WINDOW_SIZE` | 64 | Power of two, ≥ 2 |
| `BUF_DEPTH` / `BUF_AW` | 128 / 7 | ≥ max(HEAD_DIM, SINK_COUNT + WINDOW_SIZE) |
| `PP_OUT_REG` | 1 | Ping-pong BRAM output register (timing) |
| `OUT_LANES` | N | INT32 results per m_axis beat; must divide N |
