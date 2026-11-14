#!/usr/bin/env python3
"""
test_formal_rtl.py -- cycle-accurate formal verification of the *actual RTL* with
Yosys + SymbiYosys (sby) + Z3, using external SystemVerilog assertions attached by `bind`.

Run:  python fv/test_formal_rtl.py          (prints a proof table)
      pytest fv/test_formal_rtl.py -v       (same checks as test cases)

Files (rtl/*.v stay pure Verilog-2001; nothing is added to them):
  fv/sva/pp_props.sv + pp_bind.sv     properties of rtl/ping_pong_buffer.v
  fv/sva/axis_props.sv + axis_bind.sv AXI4-Stream master monitor on llm_decode_top.m_axis
  fv/pp_buffer.sby, fv/llm_axis.sby   sby configs (engine: smtbmc z3)

Checks
  * prove  : unbounded proof by k-induction (base case + induction step) -> PASS
  * cover  : every cover goal is reached (non-vacuity, all FSM states reachable)
  * mutate : deliberately broken copies of the RTL must make `prove` FAIL, which shows
             the properties can actually detect bugs.

Tooling: needs yosys (with the slang plugin), sby and z3 -- all in the OSS CAD Suite.
Set OSS_CAD_SUITE to its root if it is not on PATH.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FV = ROOT / "fv"
RTL = ROOT / "rtl"
SVA = FV / "sva"
WORK = ROOT / "build" / "formal"


# ---------------------------------------------------------------------------
# Tool discovery
# ---------------------------------------------------------------------------
def _tool_env() -> dict:
    env = dict(os.environ)
    candidates = []
    if env.get("OSS_CAD_SUITE"):
        candidates.append(Path(env["OSS_CAD_SUITE"]))
    candidates += [Path.home() / "oss-cad-suite", Path("C:/oss-cad-suite")]
    for c in candidates:
        if (c / "bin" / "sby.exe").exists() or (c / "bin" / "sby").exists():
            # bin + lib: the suite's tools load their DLLs/shared libs from lib
            env["PATH"] = os.pathsep.join([str(c / "bin"), str(c / "lib"), env["PATH"]])
            break
    return env


ENV = _tool_env()


def _require_tools() -> None:
    for tool in ("sby", "yosys", "z3"):
        assert shutil.which(tool, path=ENV["PATH"]), (
            f"'{tool}' not found; install the OSS CAD Suite or set OSS_CAD_SUITE")


# ---------------------------------------------------------------------------
# sby driver
# ---------------------------------------------------------------------------
def run_sby(sby_file: str, task: str, tag: str, rtl_dir: Path = RTL, timeout: int = 900):
    """Run one sby task in build/formal/<tag> against `rtl_dir`; return (rc, log_text)."""
    _require_tools()
    wd = WORK / tag
    shutil.rmtree(wd, ignore_errors=True)
    wd.mkdir(parents=True)
    text = (FV / sby_file).read_text()
    # point [files] at absolute paths so mutated RTL copies can be substituted
    text = text.replace("../rtl/", rtl_dir.as_posix() + "/")
    text = re.sub(r"^(sva/)", SVA.as_posix() + "/", text, flags=re.M)
    cfg = wd / sby_file
    cfg.write_text(text)
    proc = subprocess.run(
        ["sby", "-f", "-d", str(wd / "run"), str(cfg), task],
        cwd=wd, env=ENV, capture_output=True, text=True, timeout=timeout,
    )
    log = proc.stdout + proc.stderr
    (wd / "sby.log").write_text(log)
    return proc.returncode, log


def expect_pass(sby_file: str, task: str, tag: str):
    rc, log = run_sby(sby_file, task, tag)
    assert rc == 0, f"{sby_file}:{task} did not pass (rc={rc})\n" + "\n".join(log.splitlines()[-25:])
    return log


def reached_covers(log: str) -> set:
    # the per-engine lines list every goal (the final summary elides all but a few)
    return set(re.findall(r"Reached cover statement in step \d+ at \S+ \S*?\.(c_\w+)", log))


# ---------------------------------------------------------------------------
# Proofs on ping_pong_buffer
# ---------------------------------------------------------------------------
PP_ASSERTS = [
    "a_inv_fill0", "a_inv_fill1", "a_inv_compute0", "a_inv_compute1",
    "a_not_both_filling", "a_not_both_compute",
    "a_no_write_compute0", "a_no_write_compute1",
    "a_write_only_open0", "a_write_only_open1",
    "a_compute_hold0", "a_compute_hold1",
    "a_no_deadlock",
]
PP_COVERS = [
    "c_b0_empty", "c_b0_filling", "c_b0_ready", "c_b0_compute",
    "c_b1_empty", "c_b1_filling", "c_b1_ready", "c_b1_compute",
    "c_overlap0", "c_overlap1", "c_b0_loop", "c_b1_loop",
]


def test_ping_pong_prove():
    """Bank exclusion, no write to a COMPUTE bank, deadlock freedom: k-induction."""
    log = expect_pass("pp_buffer.sby", "prove", "pp_prove")
    assert "successful proof by k-induction" in log
    src = (SVA / "pp_props.sv").read_text()
    for name in PP_ASSERTS:                       # guard against a silently dropped assert
        assert re.search(rf"\b{name}:\s*assert property", src), name


def test_ping_pong_cover_all_states():
    """Every FSM state of both banks is reachable, ping-pong overlap and full loop occur."""
    log = expect_pass("pp_buffer.sby", "cover", "pp_cover")
    got = reached_covers(log)
    missing = [c for c in PP_COVERS if c not in got]
    assert not missing, f"unreached cover goals: {missing}"


# ---------------------------------------------------------------------------
# Proofs on llm_decode_top m_axis
# ---------------------------------------------------------------------------
def test_axis_backpressure_prove_reduced():
    """tdata / tlast stable and tvalid held while tvalid && !tready (N=2 build)."""
    log = expect_pass("llm_axis.sby", "prove", "axis_prove")
    assert "successful proof by k-induction" in log


def test_axis_backpressure_prove_default_params():
    """Same proof on the shipped default parameters (N=4, HEAD_DIM=16, 68-row cache)."""
    log = expect_pass("llm_axis.sby", "prove_full", "axis_prove_full")
    assert "successful proof by k-induction" in log


def test_axis_cover_nonvacuous():
    """A stall followed by a transfer, two consecutive stalls and a TLAST beat all occur."""
    log = expect_pass("llm_axis.sby", "cover", "axis_cover")
    got = reached_covers(log)
    for c in ("c_stall_then_xfer", "c_two_stalls", "c_last_beat"):
        assert c in got, f"unreached cover goal {c}"


# ---------------------------------------------------------------------------
# Mutation tests: broken RTL must be rejected
# ---------------------------------------------------------------------------
# (id, file, regex-free old text, new text, sby file, expected failing assertion(s))
MUTANTS = [
    ("pp_write_into_compute", "ping_pong_buffer.v",
     "assign wr_ready   = (wr_state == S_EMPTY) || (wr_state == S_FILLING);",
     "assign wr_ready   = (wr_state == S_EMPTY) || (wr_state == S_FILLING) || (wr_state == S_COMPUTE);",
     "pp_buffer.sby", ("a_write_only_open", "a_no_write_compute")),
    ("pp_acquire_ignores_rd_bank", "ping_pong_buffer.v",
     "S_READY:   if (is_rd_bank && f_acquire)       next_state = S_COMPUTE;",
     "S_READY:   if (f_acquire)                     next_state = S_COMPUTE;",
     "pp_buffer.sby", ("a_not_both_compute", "a_inv_compute")),
    ("pp_release_keeps_rd_bank", "ping_pong_buffer.v",
     "if (do_release) rd_bank <= ~rd_bank;",
     "if (1'b0)       rd_bank <= ~rd_bank;",
     "pp_buffer.sby", ("a_inv_compute", "a_no_deadlock", "a_write_only_open")),
    ("pp_second_bank_fills", "ping_pong_buffer.v",
     "S_EMPTY:   if (is_wr_bank && f_commit)        next_state = S_READY;\n"
     "                           else if (is_wr_bank && f_wr)      next_state = S_FILLING;",
     "S_EMPTY:   if (is_wr_bank && f_commit)        next_state = S_READY;\n"
     "                           else if (f_wr)                    next_state = S_FILLING;",
     "pp_buffer.sby", ("a_not_both_filling", "a_inv_fill")),
    ("axis_advance_without_handshake", "llm_decode_top.v",
     "end else if (m_hs) begin",
     "end else if (m_axis_tvalid) begin",
     "llm_axis.sby", ("a_data_stable", "a_valid_held", "a_last_stable")),
    ("axis_capture_overwrites_stalled_beat", "llm_decode_top.v",
     "wire cap_do  = (arr_done | hold) & !cap_full_q;",
     "wire cap_do  = (arr_done | hold);",
     "llm_axis.sby", ("a_data_stable", "a_valid_held", "a_last_stable")),
    ("axis_tlast_depends_on_tready", "llm_decode_top.v",
     "assign m_axis_tlast  = cap_end & o_lastw;",
     "assign m_axis_tlast  = cap_end & o_lastw & m_axis_tready;",
     "llm_axis.sby", ("a_last_stable",)),
]


def _mutant_dir(mid: str, fname: str, old: str, new: str) -> Path:
    d = WORK / f"mut_{mid}_rtl"
    shutil.rmtree(d, ignore_errors=True)
    shutil.copytree(RTL, d)
    p = d / fname
    src = p.read_text()
    assert src.count(old) == 1, f"mutation anchor for '{mid}' not found exactly once in {fname}"
    p.write_text(src.replace(old, new))
    return d


def test_mutants_are_caught():
    survivors = []
    for mid, fname, old, new, sby, expect in MUTANTS:
        d = _mutant_dir(mid, fname, old, new)
        rc, log = run_sby(sby, "prove", f"mut_{mid}", rtl_dir=d)
        failed = set(re.findall(r"Assert failed in \S+: \S*?\.(\w+)", log))
        hit = [f for f in failed if any(f.startswith(e) for e in expect)]
        if rc == 0 or not hit:
            survivors.append(f"{mid} (rc={rc}, failed={sorted(failed)})")
        else:
            print(f"      killed {mid:<40} by {', '.join(sorted(failed))}")
    assert not survivors, "mutants NOT detected: " + "; ".join(survivors)


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------
def _run_all() -> int:
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    tests.sort(key=lambda nf: nf[1].__code__.co_firstlineno)
    fails = 0
    print(f"Yosys/SymbiYosys + Z3 RTL formal verification ({len(tests)} groups)\n")
    for name, fn in tests:
        t0 = time.time()
        try:
            fn()
            status = "PROVED"
        except (AssertionError, subprocess.TimeoutExpired) as e:
            status, fails = "FAILED", fails + 1
            print(f"    {e}")
        print(f"  [{status:6}] {name:<54} {time.time() - t0:6.1f}s")
    print(f"\n{'ALL RTL PROOFS PASSED' if not fails else f'{fails} FAILURE(S)'}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(_run_all())
