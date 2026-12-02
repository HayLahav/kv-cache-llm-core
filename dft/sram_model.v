// Behavioural model of the SRAMs that dft/synth.tcl cuts out of the netlist.
// Matches the Yosys $mem_v2 semantics of the RTL arrays: one synchronous write
// port, one synchronous read port with enable, read-old-data on a same-address
// collision (non-blocking assignments), no reset, contents undefined (X) until
// written -- exactly like the `reg [..] mem [..]` in rtl/.
module dft_sram_model #(
    parameter DEPTH = 128,
    parameter WIDTH = 32,
    parameter ABITS = 7
) (
    input                  clk,
    input                  RD_EN,
    input      [ABITS-1:0] RD_ADDR,
    output reg [WIDTH-1:0] RD_DATA,
    input                  WR_EN,
    input      [ABITS-1:0] WR_ADDR,
    input      [WIDTH-1:0] WR_DATA
);
    reg [WIDTH-1:0] mem [0:DEPTH-1];
    always @(posedge clk) begin
        if (WR_EN) mem[WR_ADDR] <= WR_DATA;
        if (RD_EN) RD_DATA      <= mem[RD_ADDR];
    end
endmodule
