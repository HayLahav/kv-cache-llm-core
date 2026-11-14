#!/usr/bin/env python3
"""
test_formal_golden.py -- Z3 (bit-vector) formal verification of the kv-cache-llm-core
datapath, checked against the actual RTL and tb/golden_model.py.

Run:  python fv/test_formal_golden.py        (prints a proof table)
      pytest fv/test_formal_golden.py -v     (same proofs as test cases)

RTL sources modelled (names/widths copied from rtl/):
  kv_cache_controller.v : quant4(), waddr/win_slot, sink_fill/win_fill/head_ptr update,
                          read FSM (RD_IDLE/RD_SINK/RD_WIN, idx, sink_last, win_last,
                          win_start, win_rel, win_addr, raddr), app_ready / start_go
  kv_unpack_dequant.v   : sh = min(shift,4); lane = sext4to8(nib) << sh (8-bit wrap)
  pe.v                  : INT8xINT8 -> INT16 product, INT32 accumulate (acc_nxt)

Every "proof" asserts that the negation of the property is UNSAT. Where the property
is existential (reachability) it asserts SAT. Symbolic models are additionally
cross-checked against tb/golden_model.py by exhaustive / randomised concrete runs, so
the formal results transfer to the golden model the cocotb tests use.

Deliberate differences from a naive "shift 0..7, arithmetic-shift quantiser" model:
  * RTL clamps shift to 4 (both quantiser and dequantiser).
  * RTL quantiser is round-half-up, not truncating.
  * Dequant overflow: free of overflow only BECAUSE of the clamp (proved below).
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

from z3 import (
    And, BitVec, BitVecVal, BoolVal, Bool, Concat, Extract, If, Implies, LShR, Not, Or,
    SignExt, Solver, ULE, ULT, UGE, UGT, ZeroExt, sat, simplify, substitute, unsat,
    is_true, BitVecRef,
)

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tb"))
import golden_model as gm  # noqa: E402

# ---------------------------------------------------------------------------
# Design parameters (llm_decode_top.v defaults)
# ---------------------------------------------------------------------------
HEAD_DIM = 16
SINK_COUNT = 4
WINDOW_SIZE = 64
BUF_DEPTH = 128
DEPTH = SINK_COUNT + WINDOW_SIZE          # 68
AW = 7                                    # clog2(68)
WAW = 6                                   # clog2(64)
IW = 6                                    # burst index width
CNT_W = 32
FILL_W = 16
WMASK = WINDOW_SIZE - 1


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def bv(v: int, w: int) -> BitVecRef:
    return BitVecVal(v, w)


def prove(claim, *assumptions, what: str = "") -> None:
    """Assert `claim` holds under assumptions (negation UNSAT)."""
    s = Solver()
    s.add(*assumptions)
    s.add(Not(claim))
    r = s.check()
    assert r == unsat, f"PROOF FAILED {what}: {r}; counterexample: {s.model() if r == sat else '?'}"


def cover(goal, *assumptions, what: str = ""):
    """Assert `goal` is satisfiable under assumptions; return the model."""
    s = Solver()
    s.add(*assumptions)
    s.add(goal)
    r = s.check()
    assert r == sat, f"COVER FAILED {what}: {r}"
    return s.model()


def ceval(expr, subs) -> int:
    """Evaluate a Z3 expression with concrete values: subs = [(var, BitVecVal), ...]."""
    return simplify(substitute(expr, *subs)).as_long()


# ---------------------------------------------------------------------------
# RTL models (kv_cache_controller.quant4, kv_unpack_dequant lane)
# ---------------------------------------------------------------------------
def rtl_quant4(x, s):
    """x: 8-bit, s: 3-bit  ->  4-bit.  Bit-for-bit copy of kv_cache_controller.quant4."""
    sc = If(UGT(s, 4), bv(4, 3), s)
    sc8 = ZeroExt(5, sc)
    sh = x >> sc8                                       # $signed(x) >>> sc  (arithmetic)
    rb = If(sc == 0, bv(0, 1), Extract(0, 0, LShR(x, sc8 - 1)))   # x[sc-1]
    hi = Extract(6, 3, sh)
    lo = Extract(2, 0, sh)
    sgn = Extract(7, 7, sh)
    pos_ovf = And(sgn == 0, hi != 0)
    neg_ovf = And(sgn == 1, hi != 0xF)
    at_max = And(sgn == 0, hi == 0, lo == 7)
    return If(Or(pos_ovf, And(at_max, rb == 1)), bv(7, 4),
              If(neg_ovf, bv(8, 4),                     # 4'b1000
                 Extract(3, 0, sh) + ZeroExt(3, rb)))


def spec_quant4(x, s):
    """Mathematical spec (= golden_model.quant4): clamp(floor((x + 2^(sc-1)) / 2^sc), -8, 7)."""
    sc = If(UGT(s, 4), bv(4, 3), s)
    sc16 = ZeroExt(13, sc)
    rnd = If(sc == 0, bv(0, 16), bv(1, 16) << (sc16 - 1))
    t = (SignExt(8, x) + rnd) >> sc16
    t = If(t > 7, bv(7, 16), If(t < -8, bv(-8, 16), t))
    return Extract(3, 0, t)


def rtl_dequant_lane(nib, shift):
    """kv_unpack_dequant lane: ext = sext4to8(nib); out = ext << min(shift,4) (8-bit)."""
    sh = If(UGT(shift, 4), bv(4, 3), shift)
    return SignExt(4, nib) << ZeroExt(5, sh)


def spec_dequant_lane(nib, shift):
    """Wide-arithmetic spec (= golden_model.dequant4): exact 16-bit shift, truncated to 8 bits."""
    sh = If(UGT(shift, 4), bv(4, 3), shift)
    return Extract(7, 0, SignExt(12, nib) << ZeroExt(13, sh))


def rtl_unpack_row(word, shift):
    """16 lanes, lane e at [8e+7:8e] from nibble e at [4e+3:4e]."""
    lanes = [rtl_dequant_lane(Extract(4 * e + 3, 4 * e, word), shift) for e in range(HEAD_DIM)]
    return lanes


# ===========================================================================
# 1. Quantiser (INT8 -> INT4)
# ===========================================================================
def test_quant4_rtl_equals_spec():
    """RTL bit-logic quantiser == round-half-up/clamp spec for ALL 256 x 8 inputs."""
    x, s = BitVec("x", 8), BitVec("s", 3)
    prove(rtl_quant4(x, s) == spec_quant4(x, s), what="quant4 rtl==spec")


def test_quant4_symbolic_matches_golden_model():
    """Exhaustive concrete check: symbolic RTL & spec == tb/golden_model.quant4 (2048 cases)."""
    x, s = BitVec("x", 8), BitVec("s", 3)
    r_expr, s_expr = rtl_quant4(x, s), spec_quant4(x, s)
    for xv in range(-128, 128):
        for sv in range(8):
            subs = [(x, bv(xv & 0xFF, 8)), (s, bv(sv, 3))]
            g = gm.quant4(xv, sv) & 0xF
            assert ceval(r_expr, subs) == g, (xv, sv)
            assert ceval(s_expr, subs) == g, (xv, sv)


def test_quant4_shift_clamp():
    """Shifts 5,6,7 behave exactly like shift 4 (clamp)."""
    x, s = BitVec("x", 8), BitVec("s", 3)
    prove(Implies(UGT(s, 4), rtl_quant4(x, s) == rtl_quant4(x, bv(4, 3))), what="clamp")


def test_quant4_sign_and_monotonic():
    """Sign preservation (x>=0 -> q>=0, x<0 -> q<=0) and monotonicity in x for every shift."""
    x, y, s = BitVec("x", 8), BitVec("y", 8), BitVec("s", 3)
    qx, qy = rtl_quant4(x, s), rtl_quant4(y, s)
    prove(Implies(x >= 0, SignExt(4, qx) >= 0), what="sign>=0")
    prove(Implies(x < 0, SignExt(4, qx) <= 0), what="sign<0")
    prove(Implies(x <= y, SignExt(4, qx) <= SignExt(4, qy)), what="monotonic")
    # exact zero preservation, and symmetric-ish: x=0 -> q=0
    prove(rtl_quant4(bv(0, 8), s) == 0, what="zero")


def test_quant4_nibble_always_in_range_and_saturation():
    """Output is a valid INT4 and saturates (never wraps) at both extremes."""
    s = BitVec("s", 3)
    prove(rtl_quant4(bv(127, 8), bv(0, 3)) == 7, what="127@0")
    prove(rtl_quant4(bv(-128 & 0xFF, 8), bv(0, 3)) == bv(8, 4), what="-128@0 -> -8")
    prove(rtl_quant4(bv(127, 8), s) == 7, what="127 -> +7 for every shift (rounding cannot wrap)")
    prove(SignExt(4, rtl_quant4(bv(-128 & 0xFF, 8), s)) <= 0, what="-128 stays negative")


# ===========================================================================
# 2. Pack / unpack / dequant
# ===========================================================================
def test_dequant_rtl_equals_golden_spec():
    """sext4to8 << min(shift,4) (8-bit RTL) == wide-arith spec, all 16 x 8 inputs."""
    n, s = BitVec("n", 4), BitVec("s", 3)
    prove(rtl_dequant_lane(n, s) == spec_dequant_lane(n, s), what="dequant")
    # and against the Python golden for every concrete input
    e = rtl_dequant_lane(n, s)
    for nv in range(16):
        for sv in range(8):
            g = gm.unpack_nibble(nv, sv) & 0xFF
            assert ceval(e, [(n, bv(nv, 4)), (s, bv(sv, 3))]) == g, (nv, sv)


def test_dequant_overflow_free_exactly_because_of_clamp():
    """With the clamp (<=4) the 8-bit lane equals the exact value q*2^sh (no wrap);
    without the clamp (shift 5) an overflow witness exists -> the clamp is necessary."""
    n, s = BitVec("n", 4), BitVec("s", 3)
    sh = If(UGT(s, 4), bv(4, 3), s)
    exact16 = SignExt(12, n) << ZeroExt(13, sh)
    prove(SignExt(8, rtl_dequant_lane(n, s)) == exact16, what="no wrap with clamp")
    prove(And(exact16 >= -128, exact16 <= 112), what="range [-128,112]")
    cover(SignExt(12, n) << bv(5, 16) != SignExt(8, SignExt(4, n) << bv(5, 8)),
          what="unclamped shift 5 overflows")


def test_pack_unpack_roundtrip_and_lane_isolation():
    """16-lane row: lane e depends ONLY on nibble e (all shifts), byte layout {e(2b+1),e(2b)},
    and pack->unpack at shift 0 is the identity on signed INT4."""
    w, w2, s = BitVec("w", HEAD_DIM * 4), BitVec("w2", HEAD_DIM * 4), BitVec("s", 3)
    lanes, lanes2 = rtl_unpack_row(w, s), rtl_unpack_row(w2, s)
    for e in range(HEAD_DIM):
        nib = Extract(4 * e + 3, 4 * e, w)
        # lane value is a pure function of its own nibble
        prove(lanes[e] == rtl_dequant_lane(nib, s), what=f"lane {e} function")
        # flipping any other nibble does not move this lane
        same = nib == Extract(4 * e + 3, 4 * e, w2)
        prove(Implies(same, lanes[e] == lanes2[e]), what=f"lane {e} isolation")
    for b in range(HEAD_DIM // 2):
        prove(Extract(8 * b + 7, 8 * b, w) ==
              Concat(Extract(8 * b + 7, 8 * b + 4, w), Extract(8 * b + 3, 8 * b, w)),
              what="byte layout")
    # round trip: pack 16 signed INT4 then unpack with shift 0 recovers sign-extended values
    qs = [BitVec(f"q{e}", 4) for e in range(HEAD_DIM)]
    packed = Concat(*reversed(qs))                       # element e at bits [4e+3:4e]
    out = rtl_unpack_row(packed, bv(0, 3))
    prove(And(*[out[e] == SignExt(4, qs[e]) for e in range(HEAD_DIM)]), what="roundtrip")
    # matches golden pack order for a concrete vector
    vec = [(e % 16) - 8 for e in range(HEAD_DIM)]
    word = gm.pack_int4_row(vec)
    cw = [ceval(rtl_dequant_lane(Extract(4 * e + 3, 4 * e, w), bv(0, 3)),
                [(w, bv(word, HEAD_DIM * 4))]) for e in range(HEAD_DIM)]
    assert [gm.to_signed(c, 8) for c in cw] == gm.unpack_int4_row(word, HEAD_DIM, 0) == vec


def test_quant_dequant_error_bound():
    """For x representable in the INT4 grid (-8<<s <= x <= 7<<s) the quantise->dequantise
    error is <= 2^(sh-1) (0 for sh=0); outside the grid the quantiser saturates."""
    x, s = BitVec("x", 8), BitVec("s", 3)
    sh = If(UGT(s, 4), bv(4, 3), s)
    sh16 = ZeroExt(13, sh)
    xv = SignExt(8, x)
    q = rtl_quant4(x, s)
    deq = SignExt(12, q) << sh16                          # exact (see no-wrap proof)
    err = If(xv >= deq, xv - deq, deq - xv)
    inside = And(xv >= (bv(-8, 16) << sh16), xv <= (bv(7, 16) << sh16))
    half = If(sh == 0, bv(0, 16), bv(1, 16) << (sh16 - 1))
    prove(Implies(inside, err <= half), what="error bound")


# ===========================================================================
# 3. KV cache: pointers, addressing, sinks
# ===========================================================================
def inv(sf, wf, head):
    """Inductive invariant of {sink_fill (16b), win_fill (16b), head_ptr (32b)}."""
    return And(
        ULE(sf, SINK_COUNT),
        ULE(wf, WINDOW_SIZE),
        Implies(ULT(sf, SINK_COUNT), And(wf == 0, head == 0)),
        Implies(ULT(wf, WINDOW_SIZE), head == ZeroExt(CNT_W - FILL_W, wf)),
    )


def step(sf, wf, head):
    """One accepted append (do_app) on the counters, exactly as kv_cache_controller."""
    to_sink = ULT(sf, SINK_COUNT)
    sf2 = If(to_sink, sf + 1, sf)
    head2 = If(to_sink, head, head + 1)
    wf2 = If(to_sink, wf, If(wf != WINDOW_SIZE, wf + 1, wf))
    return to_sink, sf2, wf2, head2


def waddr_of(sf, head):
    to_sink = ULT(sf, SINK_COUNT)
    win_slot = bv(SINK_COUNT, CNT_W) + (head & bv(WMASK, CNT_W))
    return If(to_sink, Extract(AW - 1, 0, sf), Extract(AW - 1, 0, win_slot))


def test_pointer_invariant_inductive():
    sf, wf, head = BitVec("sf", FILL_W), BitVec("wf", FILL_W), BitVec("head", CNT_W)
    # base: after reset / clear
    prove(inv(bv(0, FILL_W), bv(0, FILL_W), bv(0, CNT_W)), what="inv base")
    # step (covers 2^32 head_ptr wrap, e.g. head = 0xFFFFFFFF with win_fill = 64)
    _, sf2, wf2, head2 = step(sf, wf, head)
    prove(inv(sf2, wf2, head2), inv(sf, wf, head), what="inv step")


def test_write_address_bounds_and_sink_immutability():
    sf, wf, head = BitVec("sf", FILL_W), BitVec("wf", FILL_W), BitVec("head", CNT_W)
    I = inv(sf, wf, head)
    to_sink, sf2, wf2, head2 = step(sf, wf, head)
    wa = waddr_of(sf, head)
    # every write lands inside [0, 67] for every reachable (sf, wf, head)
    prove(ULT(wa, DEPTH), I, what="waddr < 68")
    # window writes can never touch a sink slot, for ALL 2^32 head_ptr values
    prove(Implies(Not(to_sink), And(UGE(wa, SINK_COUNT), ULE(wa, DEPTH - 1))), I, what="window never < 4")
    # sink slot a is written only when sink_fill == a, and sink_fill strictly passes it
    # -> each sink slot is written exactly once between clears (immutable afterwards)
    for a in range(SINK_COUNT):
        prove(Implies(wa == a, And(to_sink, sf == a, sf2 == a + 1)), I, what=f"sink {a} once")
    # after prefill, sink_fill is frozen
    prove(Implies(Not(to_sink), sf2 == sf), I, what="sink_fill frozen")
    prove(Implies(to_sink, And(head2 == head, wf2 == wf)), I, what="sinks leave window state alone")


def test_window_pointer_ring_continuity_across_wraparound():
    """slot(head+1) is the ring successor of slot(head) for ALL 32-bit head values,
    including 0xFFFFFFFF -> 0 (works because 2^32 is a multiple of WINDOW_SIZE)."""
    head = BitVec("head", CNT_W)
    slot = lambda h: SINK_COUNT + (h & bv(WMASK, CNT_W))
    succ = lambda a: SINK_COUNT + ((a - SINK_COUNT + 1) & bv(WMASK, CNT_W))
    prove(slot(head + 1) == succ(slot(head)), what="ring successor")
    # explicit wrap point
    prove(slot(bv(0, CNT_W)) == succ(slot(bv(0xFFFFFFFF, CNT_W))), what="wrap point")


def test_full_cache_reachability_cover():
    """COVER: every one of the 68 rows (4 sinks + 64 window) is reachable."""
    sf, wf, head = BitVec("sf", FILL_W), BitVec("wf", FILL_W), BitVec("head", CNT_W)
    I = inv(sf, wf, head)
    for a in range(DEPTH):
        cover(waddr_of(sf, head) == a, I, what=f"row {a}")
    # head_ptr beyond 2^32 wrap with a full window is a reachable-by-invariant state
    cover(And(head == 0xFFFFFFFF, wf == WINDOW_SIZE), I, what="wrap state")

    # concrete unrolling from reset (RTL counter semantics, 32-bit wrap): first 68 appends
    # touch each row exactly once, then the window loops over 4..67 forever.
    sfv, wfv, hv = 0, 0, 0
    written = []
    for _ in range(DEPTH + 3 * WINDOW_SIZE):
        to_sink = sfv < SINK_COUNT
        written.append(sfv if to_sink else SINK_COUNT + (hv & WMASK))
        if to_sink:
            sfv += 1
        else:
            hv = (hv + 1) & 0xFFFFFFFF
            wfv = min(wfv + 1, WINDOW_SIZE)
    assert written[:DEPTH] == list(range(DEPTH))
    assert set(written[DEPTH:]) == set(range(SINK_COUNT, DEPTH))
    assert min(written[SINK_COUNT:]) == SINK_COUNT


# ===========================================================================
# 4. Two-phase read FSM
# ===========================================================================
def test_read_phase_a_sinks():
    """Phase A addresses are exactly 0..sink_fill-1 (< SINK_COUNT), burst length = sink_fill."""
    sf, wf, head = BitVec("sf", FILL_W), BitVec("wf", FILL_W), BitVec("head", CNT_W)
    idx = BitVec("idx", IW)
    I = And(inv(sf, wf, head), ULT(bv(0, FILL_W), sf))     # RD_SINK only entered if sink_fill != 0
    sink_last = Extract(IW - 1, 0, sf - 1)                  # registered at burst start
    raddr = ZeroExt(AW - IW, idx)                           # (rd_state==RD_SINK) ? idx : ...
    prove(Implies(ULE(idx, sink_last), ULT(ZeroExt(FILL_W - AW, raddr), sf)), I, what="phase A < sink_fill")
    prove(ULT(raddr, SINK_COUNT), I, ULE(idx, sink_last), what="phase A < 4")
    prove(ZeroExt(FILL_W - IW, sink_last) + 1 == sf, I, what="phase A row count")
    # idx increment never wraps before sink_done
    prove(Implies(And(ULE(idx, sink_last), idx != sink_last), ULT(idx, idx + 1)), I, what="no idx wrap A")


def read_win_addr(wf, head, idx):
    win_start = Extract(WAW - 1, 0, head) - Extract(WAW - 1, 0, wf)
    win_rel = win_start + Extract(WAW - 1, 0, idx)
    return Extract(AW - 1, 0, bv(SINK_COUNT, CNT_W) + ZeroExt(CNT_W - WAW, win_rel))


def test_read_phase_b_window_order_and_bounds():
    sf, wf, head = BitVec("sf", FILL_W), BitVec("wf", FILL_W), BitVec("head", CNT_W)
    idx = BitVec("idx", IW)
    I = And(inv(sf, wf, head), UGE(wf, 1), ULE(wf, WINDOW_SIZE))
    win_last = Extract(IW - 1, 0, wf - 1)
    in_burst = ULE(idx, win_last)
    wa = read_win_addr(wf, head, idx)
    # (a) address is always inside the window region [4, 67]; sinks are never re-read in phase B
    prove(Implies(in_burst, And(UGE(wa, SINK_COUNT), ULE(wa, DEPTH - 1))), I, what="phase B in [4,67]")
    # (b) burst length is exactly win_fill (also for win_fill == 64 where win_last = 63)
    prove(ZeroExt(FILL_W - IW, win_last) + 1 == wf, I, what="phase B row count")
    # (c) idx increment cannot wrap before win_done
    prove(Implies(And(in_burst, idx != win_last), ZeroExt(1, idx) + 1 == ZeroExt(1, idx + 1)),
          I, what="no idx wrap B")
    # (d) OLDEST-FIRST: read #idx fetches the row written k = win_fill - idx appends ago,
    #     for any head_ptr (including wraparound).
    k = ZeroExt(CNT_W - FILL_W, wf) - ZeroExt(CNT_W - IW, idx)           # 32-bit, 1..64
    wr_slot = lambda kk: Extract(AW - 1, 0, bv(SINK_COUNT, CNT_W) + ((head - kk) & bv(WMASK, CNT_W)))
    prove(Implies(in_burst, wa == wr_slot(k)), I, what="oldest-first")
    # (e) the rows read were never overwritten: no newer write (k' < k <= 64) shares the slot
    k1, k2 = BitVec("k1", CNT_W), BitVec("k2", CNT_W)
    prove(Implies(And(UGE(k2, 1), ULT(k2, k1), ULE(k1, WINDOW_SIZE)),
                  wr_slot(k1) != wr_slot(k2)), what="no overwritten read")
    # (f) all window rows distinct within one burst (no duplicates, full coverage when wf == 64)
    j = BitVec("j", IW)
    prove(Implies(And(in_burst, ULE(j, win_last), idx != j),
                  read_win_addr(wf, head, idx) != read_win_addr(wf, head, j)), I, what="distinct rows")


def test_read_fsm_cosim_against_golden_model():
    """Concrete co-simulation of the RTL read FSM (idx/sink_last/win_last/win_start/has_win,
    m_last/m_phase) against golden_model.KVCacheModel for every fill level, with wraparound."""

    def rtl_burst(sf, wf, head):
        sink_last, win_last = (sf - 1) & 63, (wf - 1) & 63
        has_win = wf != 0
        win_start = ((head & 63) - (wf & 63)) & 63
        state = 1 if sf else (2 if wf else 0)
        idx, out = 0, []
        for _ in range(300):
            if state == 0:
                return out
            sink_done = state == 1 and idx == sink_last
            win_done = state == 2 and idx == win_last
            is_last = win_done or (sink_done and not has_win)
            raddr = idx if state == 1 else (SINK_COUNT + ((win_start + idx) & 63)) & 0x7F
            out.append((raddr, is_last, state == 2))
            if state == 1:
                if sink_done:
                    idx, state = 0, (2 if has_win else 0)
                else:
                    idx += 1
            else:
                if win_done:
                    idx, state = 0, 0
                else:
                    idx += 1
        raise AssertionError("FSM did not terminate")

    def check(kv, sf, wf, head):
        out = rtl_burst(sf, wf, head)
        assert [a for a, _, _ in out] == kv.read_order()
        assert [l for _, l, _ in out] == [False] * (len(out) - 1) + [True] * (1 if out else 0)
        assert [p for _, _, p in out] == [False] * kv.sink_fill + [True] * kv.win_fill
        if kv.tok_mem[0] is not None and all(kv.tok_mem[a] is not None for a in kv.read_order()):
            assert kv.context_token_ids() == kv.expected_token_ids()

    # (1) from reset, 0..300 appends (window wraps ~4x)
    kv = gm.KVCacheModel(HEAD_DIM, SINK_COUNT, WINDOW_SIZE)
    sf = wf = head = 0
    check(kv, sf, wf, head)
    for t in range(300):
        to_sink = sf < SINK_COUNT
        rtl_addr = sf if to_sink else SINK_COUNT + (head & WMASK)
        g_addr = kv.append([t & 7] * HEAD_DIM, [0] * HEAD_DIM, 0)
        assert rtl_addr == g_addr, (t, rtl_addr, g_addr)
        if to_sink:
            sf += 1
        else:
            head = (head + 1) & 0xFFFFFFFF
            wf = min(wf + 1, WINDOW_SIZE)
        assert (sf, wf) == (kv.sink_fill, kv.win_fill) and head == kv.head_ptr & 0xFFFFFFFF
        check(kv, sf, wf, head)

    # (2) head_ptr straddling 2^32 with a full window (a state reachable after 2^32 appends)
    kv = gm.KVCacheModel(HEAD_DIM, SINK_COUNT, WINDOW_SIZE)
    kv.sink_fill, kv.win_fill, kv.head_ptr = SINK_COUNT, WINDOW_SIZE, 0xFFFFFFFC
    sf, wf, head = SINK_COUNT, WINDOW_SIZE, 0xFFFFFFFC
    for t in range(200):
        check(kv, sf, wf, head)
        assert SINK_COUNT + (head & WMASK) == kv.append([0] * HEAD_DIM, [0] * HEAD_DIM, 0)
        head = (head + 1) & 0xFFFFFFFF


def test_append_never_collides_with_read_burst():
    """Inductive proof: while rd_state != IDLE, no append-pipeline stage (w1/w2/w3) is active, so the
    SRAM write port never writes a row the read port streams, and pointers are frozen during a burst."""
    idle, w1, w2, w3 = Bool("idle"), Bool("w1"), Bool("w2"), Bool("w3")
    sp, rd_start, clear, app_valid = Bool("sp"), Bool("rd_start"), Bool("clear"), Bool("app_valid")
    has_data, stays_busy, rst_n = Bool("has_data"), Bool("stays_busy"), Bool("rst_n")

    wr_inflight = Or(w1, w2, w3)
    start_req = Or(rd_start, sp)
    start_go = And(idle, start_req, Not(wr_inflight))
    app_ready = And(idle, Not(start_req), Not(clear), Not(w1))
    do_app = And(app_valid, app_ready)

    reset = Or(Not(rst_n), clear)
    w1n = If(reset, False, do_app)
    w2n = If(reset, False, w1)
    w3n = If(reset, False, w2)
    # rd_state: leave IDLE only via start_go with data; otherwise busy states may stay or return
    idlen = If(reset, True, If(idle, Not(And(start_go, has_data)), Not(stays_busy)))

    J = lambda i, a, b, c: Implies(Not(i), And(Not(a), Not(b), Not(c)))
    prove(J(idlen, w1n, w2n, w3n), J(idle, w1, w2, w3), what="no write during burst")
    # pointers frozen: do_app implies idle (so sink_fill/win_fill/head_ptr captured at start_go stay valid)
    prove(Implies(do_app, idle), what="app only when idle")
    # an in-flight write forbids burst start (start_go requires !wr_inflight): burst sees committed data
    prove(Implies(start_go, Not(wr_inflight)), what="burst after drain")


# ===========================================================================
# 5. Systolic PE accumulator
# ===========================================================================
def test_pe_product_fits_int16_exactly():
    a, b = BitVec("a", 8), BitVec("b", 8)
    prod16 = Extract(15, 0, SignExt(8, a) * SignExt(8, b))     # prod_s1 <= a_s0 * b_s0
    exact = SignExt(24, a) * SignExt(24, b)
    prove(SignExt(16, prod16) == exact, what="INT16 holds INT8xINT8")
    prove(And(exact >= -128 * 127, exact <= 128 * 128), what="product bounds")
    cover(exact == 128 * 128, what="(-128)*(-128)=16384 attained")


def test_pe_accumulator_overflow_free_over_max_context():
    """acc_nxt = acc + prod_ext never wraps INT32.  Inductive invariant |acc| <= k*16384 for
    k products; checked at the exact worst case and for the system's max reduction length."""
    M = 128 * 128                                    # largest |product|
    L_SYS = max(BUF_DEPTH, HEAD_DIM)                 # longest reduction: BUF_DEPTH words (7-bit address)
    safe_max = (2 ** 31 - 1) // M                    # 131071 products

    acc = BitVec("acc", 32)
    k = BitVec("k", 64)
    prod = BitVec("prod", 32)                        # prod_ext (sign-extended INT16)
    prod_ok = And(prod >= -128 * 127, prod <= M)

    acc64, prod64 = SignExt(32, acc), SignExt(32, prod)
    bound = lambda kk: And(acc64 >= -(kk * M), acc64 <= kk * M)
    wide_sum = acc64 + prod64

    def step_ok(kmax):
        # for any k < kmax: invariant(k) & valid product -> no INT32 wrap and invariant(k+1)
        prove(Implies(And(bound(k), prod_ok, k >= 0, k < kmax),
                      And(SignExt(32, acc + prod) == wide_sum,          # no wrap
                          wide_sum >= -((k + 1) * M), wide_sum <= (k + 1) * M)),
              what=f"acc step k<{kmax}")

    step_ok(safe_max)                                  # sound for any reduction up to 131071 beats
    step_ok(L_SYS)                                     # system bound (128): max |acc| = 2^21
    assert L_SYS * M == 2 ** 21 < 2 ** 31
    # first beat re-initialises (f_s1): acc_nxt = prod_ext, trivially in range
    prove(And(prod >= -(2 ** 31), prod <= 2 ** 31 - 1), prod_ok, what="first beat")
    # tightness: at k = 131071 saturating worst case the NEXT product (+16384) overflows -> bound is exact
    worst = bv(safe_max * M, 32)
    assert safe_max * M + M == 2 ** 31                 # 2^31 > INT32_MAX
    cover(And(acc == worst, prod == M, SignExt(32, acc + prod) != wide_sum),
          what="overflow exists beyond 131071 beats")
    # cross-check against golden strict-INT32 GEMM: worst-case vector pass through gemm_int32
    n = L_SYS
    assert gm.gemm_int32([[-128] * n], [[-128]] * n) == [[n * M]]


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------
def _run_all() -> int:
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    tests.sort(key=lambda nf: nf[1].__code__.co_firstlineno)
    fails = 0
    print(f"Z3 formal verification of kv-cache-llm-core ({len(tests)} proof groups)\n")
    for name, fn in tests:
        t0 = time.time()
        try:
            fn()
            status = "PROVED"
        except AssertionError as e:
            status, fails = "FAILED", fails + 1
            print(f"    {e}")
        print(f"  [{status:6}] {name:<62} {time.time() - t0:6.2f}s")
    print(f"\n{'ALL PROOFS PASSED' if not fails else f'{fails} FAILURE(S)'}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(_run_all())
