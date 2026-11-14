// -----------------------------------------------------------------------------
// axis_props.sv -- AXI4-Stream master-side compliance monitor for llm_decode_top.m_axis
// Uses only the module ports, so it is a pure protocol checker.
// (Boolean-only SVA: Yosys' read_slang does not take |-> / ##; see pp_props.sv.)
// -----------------------------------------------------------------------------
module axis_props #(
    parameter DW = 128
) (
    input wire          clk,
    input wire          rst_n,
    input wire [DW-1:0] tdata,
    input wire          tvalid,
    input wire          tready,
    input wire          tlast
);
    reg init_done = 1'b0;
    always @(posedge clk) init_done <= 1'b1;
    assume property (@(posedge clk) init_done || !rst_n);
    assume property (@(posedge clk) !init_done || rst_n);

    reg          past_ok = 1'b0;     // previous cycle was a valid post-reset cycle
    reg          p_stall = 1'b0;     // previous cycle: TVALID && !TREADY
    reg          p_stall2 = 1'b0;    // two cycles ago was also a stall
    reg [DW-1:0] p_tdata;
    reg          p_tlast;
    always @(posedge clk) begin
        past_ok  <= rst_n && init_done;
        p_stall  <= tvalid && !tready;
        p_stall2 <= p_stall && past_ok;
        p_tdata  <= tdata;
        p_tlast  <= tlast;
    end

    // AXI4-Stream: once TVALID is asserted it stays asserted until the handshake,
    // and the payload / TLAST are held while the master is stalled.
    a_valid_held:  assert property (@(posedge clk)
        !rst_n || !past_ok || !p_stall || tvalid);
    a_data_stable: assert property (@(posedge clk)
        !rst_n || !past_ok || !p_stall || tdata == p_tdata);
    a_last_stable: assert property (@(posedge clk)
        !rst_n || !past_ok || !p_stall || tlast == p_tlast);

    // non-vacuity (run by the cover task)
    c_stall_then_xfer: cover property (@(posedge clk)
        rst_n && past_ok && p_stall && tvalid && tready);
    c_two_stalls: cover property (@(posedge clk)
        rst_n && past_ok && p_stall2 && p_stall && tvalid && tready);
    c_last_beat: cover property (@(posedge clk) rst_n && tvalid && tready && tlast);
endmodule
