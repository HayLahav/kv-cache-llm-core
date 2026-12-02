# ------------------------------------------------------------------------------
# dft/synth.tcl -- RTL -> gate-level netlist (sky130_fd_sc_hd) for the DFT flow.
#   yosys -c dft/synth.tcl
# Env: DFT_OUT (default build/dft), DFT_LIB (liberty), DFT_LIB_SYNTH (liberty with
#      dont_use cells, made by dft/filter_lib.py), DFT_SRAM_MIN_BITS (default 2048)
#
# Same mapping recipe as `fault synth` (synth, techmap, dfflibmap, abc -liberty),
# plus one extra step. Large synchronous 1R1W memories are NOT mapped to flops:
# they are cut out of the netlist and every pin of the memory becomes a port of
# llm_decode_top (sram_<name>_RD_DATA, ..._WR_DATA, ..._WR_ADDR, ...). The
# boundary-scan cells added later by `fault chain` then act as a scan collar:
# RD_DATA is driven from scan flops, WR_*/RD_ADDR/RD_EN are captured by scan flops.
# Memories below DFT_SRAM_MIN_BITS (tile register file, 2x 1-8 bit metadata) are
# mapped to ordinary flops and scanned like any other state.
# Output: $DFT_OUT/llm_decode_top.nomem.v, synth_stat.rpt,
#         sram_map.txt  (one line per SRAM: port-prefix depth width addr_bits)
# ------------------------------------------------------------------------------
proc env_or {name default} {
    if {[info exists ::env($name)] && $::env($name) ne ""} { return $::env($name) }
    return $default
}
set script_dir [file dirname [file normalize [info script]]]
set root [file dirname $script_dir]
set OUT  [file normalize [env_or DFT_OUT [file join $root build dft]]]
set LIB  [env_or DFT_LIB [file join $OUT sky130_fd_sc_hd__tt_025C_1v80.lib]]
set LIB_SYNTH [env_or DFT_LIB_SYNTH [file rootname $LIB].synth.lib]
set MINBITS [env_or DFT_SRAM_MIN_BITS 2048]
set TOP  llm_decode_top
file mkdir $OUT

yosys read_liberty -lib -ignore_miss_dir -setattr blackbox $LIB
foreach f {pe systolic_array ping_pong_buffer kv_unpack_dequant kv_cache_controller llm_decode_top} {
    yosys read_verilog -sv -DSYNTHESIS [file join $root rtl $f.v]
}
yosys hierarchy -check -top $TOP
# The existing cocotb tests peek at three internal nets; keep them so the same
# tests can run on the gate-level netlist (see dft/gl_wrapper.py). Also keep the
# FSM encodings as written (no FSM recoding), so `e_state` keeps its meaning.
foreach n {pp_wr_en pp_bank_state e_state} { yosys setattr -set keep 1 w:$n }

# ---- 1. coarse synthesis: infers $mem_v2 cells, merges read registers into them
yosys synth -top $TOP -flatten -nofsm -run :fine

# ---- 2. find the large memories and generate black-box declarations + techmap
set dumpf [file join $OUT mem_dump.txt]
yosys tee -q -o $dumpf dump t:\$mem_v2
set fh [open $dumpf r]; set txt [read $fh]; close $fh
set geoms {}
foreach blk [split [string map [list "\n  cell " "\x01"] $txt] "\x01"] {
    if {![regexp {parameter \\ABITS (\d+)} $blk -> ab]} continue
    regexp {parameter \\WIDTH (\d+)} $blk -> w
    regexp {parameter \\SIZE (\d+)} $blk -> sz
    regexp {parameter \\RD_PORTS (\d+)} $blk -> rp
    regexp {parameter \\WR_PORTS (\d+)} $blk -> wp
    if {$rp == 1 && $wp == 1 && $sz * $w >= $MINBITS} { lappend geoms [list $w $ab] }
}
set geoms [lsort -unique $geoms]
set decl [open [file join $OUT sram_bb_decl.v] w]
set tmap [open [file join $OUT mem_bb_map.v] w]
puts $tmap "(* techmap_celltype = \"\$mem_v2\" *)
module _dft_mem_to_bb #(parameter SIZE = 1, parameter ABITS = 1, parameter WIDTH = 1,
    parameter OFFSET = 0, parameter INIT = 1'bx, parameter MEMID = \"\",
    parameter RD_PORTS = 1, parameter WR_PORTS = 1,
    parameter RD_CLK_ENABLE = 1'b0, parameter WR_CLK_ENABLE = 1'b0,
    parameter RD_CLK_POLARITY = 1'b1, parameter WR_CLK_POLARITY = 1'b1,
    parameter RD_TRANSPARENCY_MASK = 1'b0, parameter RD_COLLISION_X_MASK = 1'b0,
    parameter RD_CE_OVER_SRST = 1'b0, parameter RD_WIDE_CONTINUATION = 1'b0,
    parameter WR_WIDE_CONTINUATION = 1'b0, parameter WR_PRIORITY_MASK = 1'b0,
    parameter \[WIDTH*RD_PORTS-1:0\] RD_SRST_VALUE = 1'b0,
    parameter \[WIDTH*RD_PORTS-1:0\] RD_ARST_VALUE = 1'b0,
    parameter \[WIDTH*RD_PORTS-1:0\] RD_INIT_VALUE = 1'b0
) (
    input  \[RD_PORTS-1:0\] RD_CLK, RD_EN, RD_ARST, RD_SRST,
    input  \[RD_PORTS*ABITS-1:0\] RD_ADDR,
    output \[RD_PORTS*WIDTH-1:0\] RD_DATA,
    input  \[WR_PORTS-1:0\] WR_CLK,
    input  \[WR_PORTS*WIDTH-1:0\] WR_EN,
    input  \[WR_PORTS*ABITS-1:0\] WR_ADDR,
    input  \[WR_PORTS*WIDTH-1:0\] WR_DATA
);
    // RD_SRST/ARST are not exposed: bail out (-> flops) unless they are constant 0,
    // which techmap cannot see, so require the plain pattern the RTL uses.
    wire _TECHMAP_FAIL_ = !(RD_PORTS == 1 && WR_PORTS == 1 && RD_CLK_ENABLE == 1'b1 &&
                            WR_CLK_ENABLE == 1'b1 && RD_TRANSPARENCY_MASK == 1'b0 &&
                            SIZE * WIDTH >= $MINBITS);"
set k 0
foreach g $geoms {
    lassign $g w ab
    puts $decl "(* blackbox *) module dft_sram_bb_w${w}_a${ab} #(parameter SIZE = 1) (input RD_EN, input \[[expr {$ab-1}]:0\] RD_ADDR, output \[[expr {$w-1}]:0\] RD_DATA, input WR_EN, input \[[expr {$ab-1}]:0\] WR_ADDR, input \[[expr {$w-1}]:0\] WR_DATA); endmodule"
    puts $tmap "    generate if (WIDTH == $w && ABITS == $ab) begin : g$k
        (* keep *) dft_sram_bb_w${w}_a${ab} #(.SIZE(SIZE)) mem (.RD_EN(RD_EN), .RD_ADDR(RD_ADDR), .RD_DATA(RD_DATA),
            .WR_EN(WR_EN\[0\]), .WR_ADDR(WR_ADDR), .WR_DATA(WR_DATA));
    end endgenerate"
    incr k
}
puts $tmap "endmodule"
close $decl; close $tmap
yosys read_verilog -sv [file join $OUT sram_bb_decl.v]

# ---- 3. replace them by black boxes, then promote every black-box pin to a port
yosys techmap -map [file join $OUT mem_bb_map.v]
# name each black box after its memory: u_kv.kmem.g1.mem -> sram_u_kv_kmem
set lst [file join $OUT bb_cells.txt]
yosys tee -q -o $lst select -list t:dft_sram_bb_*
set fh [open $lst r]; set txt [read $fh]; close $fh
set bbd [file join $OUT bb_dump.txt]
yosys tee -q -o $bbd dump t:dft_sram_bb_*
set fh [open $bbd r]; set bbtxt [read $fh]; close $fh
foreach blk [split [string map [list "\n  cell " "\x01"] $bbtxt] "\x01"] {
    if {[regexp {^\\dft_sram_bb_w(\d+)_a(\d+)\s+\\(\S+)} $blk -> w ab nm] && [regexp {parameter \\SIZE (\d+)} $blk -> sz]} {
        set GEOM($nm) "$sz $w $ab"
    }
}
yosys cd $TOP
set map_txt ""
foreach line [split $txt "\n"] {
    if {![regexp {^[^/]+/(.+)$} [string trim $line] -> old]} continue
    regsub {\.g\d+\.mem$} $old "" base
    set new "sram_[string map {. _} $base]"
    yosys rename $old $new
    append map_txt "$new $GEOM($old)\n"
}
yosys cd ..
yosys expose -evert -sep _ c:sram_*
set fh [open [file join $OUT sram_map.txt] w]; puts $fh $map_txt; close $fh

# ---- 4. rest of the flow (as in `fault synth`)
yosys synth -top $TOP -nofsm -run fine:
yosys techmap
yosys flatten
yosys dfflibmap -liberty $LIB
yosys abc -liberty $LIB_SYNTH
yosys splitnets
yosys opt_clean -purge
yosys tee -o [file join $OUT synth_stat.rpt] stat -liberty $LIB
yosys write_verilog -noexpr -noattr -nohex -nodec -defparam [file join $OUT $TOP.nomem.v]
puts "== wrote [file join $OUT $TOP.nomem.v] =="
