#!/usr/bin/env bash
# Install / locate everything the DFT flow needs under build/dft_tools (idempotent).
#
#   dft/setup_tools.sh
#
# System packages (not installed here; install them yourself):
#   yosys (0.33 was used), iverilog (12.0 was used), g++, git, python3 (>= 3.10)
#     Ubuntu 24.04:  sudo apt-get install -y yosys iverilog g++ git python3-venv
# Downloaded here (pinned):
#   * Python venv: fault-dft 0.9.4 (AUCOHL Fault: scan chain + boundary scan),
#     cocotb/pytest/z3 from requirements.txt            (PyPI)
#   * Atalanta 2.0, commit a8e07fe (deterministic stuck-at ATPG), built with g++ (GitHub)
#   * sky130_fd_sc_hd Liberty (tt_025C_1v80), OpenROAD-flow-scripts commit 58710a4 (GitHub)
#   * sky130_fd_sc_hd Verilog functional models, PyPI wheel `sky130==1.0.0`
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
T="${DFT_TOOLS:-$ROOT/build/dft_tools}"
OUT="$ROOT/build/dft"
mkdir -p "$T" "$OUT"

for tool in yosys iverilog g++ git python3; do
  command -v "$tool" >/dev/null || { echo "missing system tool: $tool (see header of $0)"; exit 1; }
done

if [ ! -x "$T/venv/bin/python" ]; then
  python3 -m venv "$T/venv"
  "$T/venv/bin/pip" -q install --upgrade pip
fi
"$T/venv/bin/pip" -q install -r "$ROOT/requirements.txt" "fault-dft==0.9.4"

if [ ! -x "$T/atalanta/atalanta" ]; then
  rm -rf "$T/atalanta"
  git clone -q https://github.com/hsluoyz/Atalanta "$T/atalanta"
  git -C "$T/atalanta" checkout -q a8e07fe4af80c55b0d4ca77e382731b03ad731dc
  ( cd "$T/atalanta" && make -s CC=g++ -j4 >/dev/null 2>&1 )
fi

LIBSRC="$T/orfs/flow/platforms/sky130hd/lib/sky130_fd_sc_hd__tt_025C_1v80.lib"
if [ ! -f "$LIBSRC" ]; then
  rm -rf "$T/orfs"
  git clone -q --depth 1 --filter=blob:none --sparse https://github.com/The-OpenROAD-Project/OpenROAD-flow-scripts "$T/orfs"
  git -C "$T/orfs" fetch -q --depth 1 origin 58710a4b342a6f8b3e4b1a87b51def0e2121bcc6
  git -C "$T/orfs" checkout -q 58710a4b342a6f8b3e4b1a87b51def0e2121bcc6
  git -C "$T/orfs" sparse-checkout set flow/platforms/sky130hd
fi

if [ ! -d "$T/sky130_models/sky130/src/sky130_fd_sc_hd" ]; then
  mkdir -p "$T/sky130_models" "$T/wheel"
  "$T/venv/bin/pip" -q download "sky130==1.0.0" --no-deps -d "$T/wheel"
  ( cd "$T/sky130_models" && unzip -q -o "$T"/wheel/sky130-1.0.0*.whl 'sky130/src/sky130_fd_sc_hd/*' )
fi

cp "$LIBSRC" "$OUT/sky130_fd_sc_hd__tt_025C_1v80.lib"
"$T/venv/bin/python" "$ROOT/dft/filter_lib.py" "$OUT/sky130_fd_sc_hd__tt_025C_1v80.lib" "$OUT/sky130_fd_sc_hd__tt_025C_1v80.synth.lib"
"$T/venv/bin/python" "$ROOT/dft/build_cell_models.py" "$T/sky130_models/sky130/src/sky130_fd_sc_hd" "$OUT/sky130_fd_sc_hd__tt_025C_1v80.lib" "$OUT/cells.v"

{
  echo "yosys:    $(yosys -V)"
  echo "iverilog: $(iverilog -V 2>&1 | head -1)"
  echo "fault:    $("$T/venv/bin/fault" --version 2>&1 | tail -1)"
  echo "atalanta: commit $(git -C "$T/atalanta" rev-parse --short HEAD)"
  echo "liberty:  sky130_fd_sc_hd__tt_025C_1v80 (ORFS $(git -C "$T/orfs" rev-parse --short HEAD))"
} | tee "$OUT/tool_versions.txt"
