# 05 — Formal Verification

Two complementary formal layers sit next to the cocotb regressions (doc 03):

| Layer | Tool | Subject | Script |
|-------|------|---------|--------|
| **A. Z3 bit-vector proofs** | Z3 (Python API) | Datapath arithmetic and pointer logic, modelled from the RTL expressions and cross-checked against `tb/golden_model.py` | `fv/test_formal_golden.py` |
| **B. RTL proofs** | Yosys (`read_slang`) + SymbiYosys + Z3 (`smtbmc`) | The **actual `rtl/*.v` source**, cycle-accurately, with external SVA attached by `bind` | `fv/test_formal_rtl.py` |

```bash
python tb/run_tests.py formal              # both layers          (make formal)
python fv/test_formal_golden.py            # layer A only
python fv/test_formal_rtl.py               # layer B only
pytest fv -v                               # both, as test cases
```

`python tb/run_tests.py all` runs the four cocotb targets and then `formal`.

Layer B needs the OSS CAD Suite tools (`yosys` with the slang plugin, `sby`, `z3`). The runner finds them
on `PATH`, or under `$OSS_CAD_SUITE`, or in `~/oss-cad-suite`.

---

## 1. Layer A — Z3 bit-vector proofs (`fv/test_formal_golden.py`)

Each proof asserts that the **negation** of a property is UNSAT (reachability goals assert SAT). The symbolic
models copy names and widths from the RTL and are also checked against the golden model, so the results
transfer to the model the cocotb tests use. 19 proof groups:

| Group | Property proved |
|-------|-----------------|
| `quant4_rtl_equals_spec` | The RTL quantiser (round-half-up, clamp to INT4) equals the specification for all 256 × 8 `(x, shift)` inputs |
| `quant4_symbolic_matches_golden_model` | Symbolic RTL and spec agree with `golden_model.quant4` on all 2048 concrete cases |
| `quant4_shift_clamp` | Shifts 5, 6, 7 behave exactly like shift 4 |
| `quant4_sign_and_monotonic` | Sign is preserved and the quantiser is monotonic in `x` for every shift |
| `quant4_nibble_always_in_range_and_saturation` | Output is always a valid INT4 and saturates (never wraps) at both extremes |
| `dequant_rtl_equals_golden_spec` | `sext4to8(nib) << min(shift,4)` (8-bit) equals the wide-arithmetic spec for all 16 × 8 inputs |
| `dequant_overflow_free_exactly_because_of_clamp` | With the clamp the 8-bit lane never wraps; without it (shift 5) an overflow witness exists, so the clamp is necessary |
| `pack_unpack_roundtrip_and_lane_isolation` | Lane `e` depends only on nibble `e`; byte layout is `{e(2b+1), e(2b)}`; pack → unpack at shift 0 is the identity |
| `quant_dequant_error_bound` | Inside the INT4 grid the round-trip error is ≤ 2^(sh−1) (0 at sh = 0); outside it saturates |
| `pointer_invariant_inductive` | The `sink_fill / win_fill / head_ptr` invariant holds after reset and is preserved by every step |
| `write_address_bounds_and_sink_immutability` | Every write address is inside the 68-row cache; sink rows are never overwritten once filled |
| `window_pointer_ring_continuity_across_wraparound` | `slot(head+1)` is the ring successor of `slot(head)` for all 32-bit `head`, including `0xFFFFFFFF → 0` |
| `full_cache_reachability_cover` | **Cover:** all 68 rows (4 sinks + 64 window) are reachable |
| `read_phase_a_sinks` | Phase A addresses are exactly `0 .. sink_fill−1`, burst length `sink_fill` |
| `read_phase_b_window_order_and_bounds` | Phase B visits the window oldest-first, inside bounds, with correct `win_start / win_last` |
| `read_fsm_cosim_against_golden_model` | The RTL read FSM matches `KVCacheModel` for every fill level, including wraparound |
| `append_never_collides_with_read_burst` | While a read burst runs no append stage is active, so the SRAM write port never touches a row being read |
| `pe_product_fits_int16_exactly` | INT8 × INT8 always fits INT16 (worst case −128 × −128 = 16384) |
| `pe_accumulator_overflow_free_over_max_context` | The INT32 accumulator never wraps over the maximum reduction length (inductive bound `|acc| ≤ k·16384`) |

---

## 2. Layer B — RTL proofs with Yosys / SymbiYosys / Z3 (`fv/test_formal_rtl.py`)

### 2.1 Structure

```
fv/
  sva/pp_props.sv      SVA for ping_pong_buffer      (module pp_props)
  sva/pp_bind.sv       bind ping_pong_buffer pp_props ...
  sva/axis_props.sv    AXI4-Stream master monitor    (module axis_props)
  sva/axis_bind.sv     bind llm_decode_top axis_props ...
  pp_buffer.sby        tasks: prove, cover
  llm_axis.sby         tasks: prove (N=2), prove_full (default parameters), cover
  test_formal_rtl.py   runner: prove + cover + mutation tests
```

* `rtl/*.v` is unchanged, pure synthesizable Verilog-2001. The assertions live in separate SystemVerilog
  modules and are attached to the real module with `bind`, so they see the RTL's own internal nets
  (`state0`, `do_wr`, `cap_full_q`, …).
* Front end: `read_slang` (the slang plugin of Yosys). It accepts clocked **boolean** concurrent
  assertions but not the implication / sequence operators (`|->`, `|=>`, `##`), so every property is an
  expression of the form `!rst_n || !antecedent || consequent`, with explicit one-cycle history registers where
  a two-cycle relation is needed.
* Engine: `smtbmc z3`. `prove` runs **base case + k-induction**, so a pass is an unbounded proof; `cover`
  runs bounded reachability and must reach every goal.
* Reset model: reset is asserted only in the first cycle (assumed), so every checked cycle is reachable.
  Assertions are inactive while `rst_n = 0`.
* The ping-pong buffer is checked at `WIDTH=4, DEPTH=4, AW=2`. Storage width and depth do not
  influence the bank FSM, which is where the properties live.

### 2.2 `rtl/ping_pong_buffer.v` (task `prove`, k-induction)

| Assertion | Property |
|-----------|----------|
| `a_not_both_filling` | Bank A and bank B are never both `FILLING` |
| `a_not_both_compute` | Bank A and bank B are never both `COMPUTE` |
| `a_no_write_compute0/1` | A bank in `COMPUTE` never has its SRAM write enable (`do_wr` on that bank) asserted |
| `a_write_only_open0/1` | Any SRAM write targets a bank in `EMPTY` or `FILLING` |
| `a_compute_hold0/1` | A bank leaves `COMPUTE` only through `rd_release` |
| `a_no_deadlock` | In every reachable state at least one action is enabled: `wr_ready`, `rd_ready`, or a `COMPUTE` bank waiting for release |
| `a_inv_fill0/1`, `a_inv_compute0/1` | Structural invariants used to make the induction step close: `FILLING` exists only on `wr_bank`, `COMPUTE` only on `rd_bank` |

### 2.3 `rtl/ping_pong_buffer.v` (task `cover`)

Twelve goals, all reached (witness traces in `build/formal/pp_cover/run/engine_0/`):

* each bank in each state: `c_b{0,1}_{empty,filling,ready,compute}` (8 goals)
* `c_overlap0/1`: one bank in `COMPUTE` while the other is `FILLING`, the actual ping-pong overlap
* `c_b0_loop`, `c_b1_loop`: a bank goes `COMPUTE → EMPTY` through `rd_release`, so the FSM cycle closes

Together with `a_no_deadlock` this shows that every state is reachable and none is a dead end.

### 2.4 `rtl/llm_decode_top.v`, `m_axis` AXI4-Stream backpressure

The monitor `axis_props` is bound to `m_axis_tdata / tvalid / tready / tlast` only.

| Assertion | Property |
|-----------|----------|
| `a_valid_held` | `tvalid && !tready` in one cycle implies `tvalid` in the next |
| `a_data_stable` | `tvalid && !tready` implies `m_axis_tdata` is unchanged in the next cycle |
| `a_last_stable` | `tvalid && !tready` implies `m_axis_tlast` is unchanged in the next cycle |

Both `prove` (N = 2 reduced build) and `prove_full` (the shipped default parameters: N = 4, HEAD_DIM = 16, 68-row
cache) close by k-induction without extra invariants. The cover task reaches `c_stall_then_xfer`,
`c_two_stalls` and `c_last_beat`, so the properties are not vacuous.

The reason the proof is short: `m_axis_tvalid = cap_full_q`, `cap_full_q` clears only on `m_hs`, and the
capture register, `o_i`, `o_j`, `cap_rows` and `cap_end` change only on `cap_do` (which requires
`!cap_full_q`) or `m_hs`.

---

## 3. Mutation tests (does the proof catch a bug?)

### 3.1 RTL formal mutants (run by `test_mutants_are_caught`)

Each mutant is a temporary copy of `rtl/` with one edit (`build/formal/mut_*_rtl/`). The `prove` task must
**fail** on one of the listed assertions; a mutant that still passes fails the test.

| Mutant | Edit | Killed by |
|--------|------|-----------|
| `pp_write_into_compute` | `wr_ready` also true when the write bank is `COMPUTE` | `a_no_write_compute0`, `a_write_only_open0` |
| `pp_acquire_ignores_rd_bank` | `READY → COMPUTE` without checking `is_rd_bank` | `a_not_both_compute`, `a_inv_compute1` |
| `pp_release_keeps_rd_bank` | `rd_bank` no longer toggles on release | `a_no_deadlock` |
| `pp_second_bank_fills` | `EMPTY → FILLING` without checking `is_wr_bank` | `a_not_both_filling`, `a_inv_fill0/1` |
| `axis_advance_without_handshake` | serializer advances on `tvalid` instead of `m_hs` | `a_valid_held` |
| `axis_capture_overwrites_stalled_beat` | `cap_do` loses its `!cap_full_q` guard | `a_data_stable` |
| `axis_tlast_depends_on_tready` | `tlast = cap_end & o_lastw & tready` | `a_last_stable` |

### 3.2 Simulation mutants

See doc 03 §4.4: zero-extending unpacker and a missing window wrap mask, both caught by the cocotb tests.

---

## 4. Results

| Suite | Result |
|-------|--------|
| Z3 golden proofs (`fv/test_formal_golden.py`) | 19 / 19 proved, about 2 s |
| RTL formal (`fv/test_formal_rtl.py`) | 6 / 6 groups pass: ping-pong prove + cover, AXI prove (reduced and default parameters), AXI cover, 7 / 7 mutants killed; about 90 s |

## 5. Limits

* Properties are proved for the parameterisations above. The ping-pong FSM is independent of width and
  depth; the AXI argument depends only on how `cap_full_q`, `o_i`, `o_j` and `cap_data` are updated, which
  `prove_full` checks at the default parameters. Other `N` / `OUT_LANES` values are covered by simulation only.
* Formal checks the stream **protocol** (stability under backpressure), not the numerical values of the results; those are the job of
  the cocotb golden-model comparison and the Z3 datapath proofs.
* The slang front end restricts assertions to boolean concurrent form (see §2.1).
