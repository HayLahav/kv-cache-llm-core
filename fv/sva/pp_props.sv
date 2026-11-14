// -----------------------------------------------------------------------------
// pp_props.sv -- external SVA properties for rtl/ping_pong_buffer.v
//
// Attached with `bind` (see pp_bind.sv); the RTL itself stays plain Verilog-2001.
// All signals are the RTL's own internal nets, so the proofs are cycle-accurate
// on the real implementation, not on a model of it.
//
// Style note: Yosys' read_slang front end accepts clocked boolean concurrent
// assertions but not the implication / sequence operators, so every property is
// written as a boolean expression, with explicit past-value registers where a
// two-cycle relation is needed.
// -----------------------------------------------------------------------------
module pp_props (
    input wire       clk,
    input wire       rst_n,
    input wire [1:0] state0,
    input wire [1:0] state1,
    input wire       wr_bank,
    input wire       rd_bank,
    input wire       do_wr,
    input wire       do_commit,
    input wire       do_acquire,
    input wire       do_release,
    input wire       wr_ready,
    input wire       rd_ready
);
    localparam [1:0] S_EMPTY = 2'd0, S_FILLING = 2'd1, S_READY = 2'd2, S_COMPUTE = 2'd3;

    // reset only in the very first cycle, so every later cycle is a reachable state
    reg init_done = 1'b0;
    always @(posedge clk) init_done <= 1'b1;
    assume property (@(posedge clk) init_done || !rst_n);
    assume property (@(posedge clk) !init_done || rst_n);

    // one-cycle history
    reg        past_ok = 1'b0;                 // previous cycle was a valid (post-reset) cycle
    reg [1:0]  p_state0, p_state1;
    reg        p_rel;
    always @(posedge clk) begin
        past_ok  <= rst_n && init_done;
        p_state0 <= state0;
        p_state1 <= state1;
        p_rel    <= do_release;
    end

    wire [1:0] rd_state = rd_bank ? state1 : state0;
    wire wen0 = do_wr && !wr_bank;            // write enable of the bank-0 SRAM
    wire wen1 = do_wr &&  wr_bank;            // write enable of the bank-1 SRAM

    // ---------------- structural invariants (strengthen the induction) ----------------
    // FILLING exists only on the producer's bank, COMPUTE only on the consumer's bank.
    a_inv_fill0:    assert property (@(posedge clk) !rst_n || state0 != S_FILLING || !wr_bank);
    a_inv_fill1:    assert property (@(posedge clk) !rst_n || state1 != S_FILLING ||  wr_bank);
    a_inv_compute0: assert property (@(posedge clk) !rst_n || state0 != S_COMPUTE || !rd_bank);
    a_inv_compute1: assert property (@(posedge clk) !rst_n || state1 != S_COMPUTE ||  rd_bank);

    // ---------------- safety ----------------
    // P1: the two banks are never both FILLING, never both COMPUTE
    a_not_both_filling: assert property (@(posedge clk)
        !rst_n || !(state0 == S_FILLING && state1 == S_FILLING));
    a_not_both_compute: assert property (@(posedge clk)
        !rst_n || !(state0 == S_COMPUTE && state1 == S_COMPUTE));

    // P2: a COMPUTE bank is never written; a written bank is EMPTY or FILLING
    a_no_write_compute0: assert property (@(posedge clk)
        !rst_n || !(state0 == S_COMPUTE && wen0));
    a_no_write_compute1: assert property (@(posedge clk)
        !rst_n || !(state1 == S_COMPUTE && wen1));
    a_write_only_open0: assert property (@(posedge clk)
        !rst_n || !wen0 || state0 == S_EMPTY || state0 == S_FILLING);
    a_write_only_open1: assert property (@(posedge clk)
        !rst_n || !wen1 || state1 == S_EMPTY || state1 == S_FILLING);

    // P3: a COMPUTE bank only leaves COMPUTE through release (checked one cycle later)
    a_compute_hold0: assert property (@(posedge clk)
        !rst_n || !past_ok || !(p_state0 == S_COMPUTE && !p_rel) || state0 == S_COMPUTE);
    a_compute_hold1: assert property (@(posedge clk)
        !rst_n || !past_ok || !(p_state1 == S_COMPUTE && !p_rel) || state1 == S_COMPUTE);

    // ---------------- deadlock freedom ----------------
    // Some FSM action is always enabled: the producer can write, the consumer can
    // acquire, or a COMPUTE bank is waiting for its release.
    a_no_deadlock: assert property (@(posedge clk)
        !rst_n || wr_ready || rd_ready || rd_state == S_COMPUTE);

    // ---------------- cover: every FSM state is reachable ----------------
    c_b0_empty:   cover property (@(posedge clk) rst_n && state0 == S_EMPTY);
    c_b0_filling: cover property (@(posedge clk) rst_n && state0 == S_FILLING);
    c_b0_ready:   cover property (@(posedge clk) rst_n && state0 == S_READY);
    c_b0_compute: cover property (@(posedge clk) rst_n && state0 == S_COMPUTE);
    c_b1_empty:   cover property (@(posedge clk) rst_n && state1 == S_EMPTY);
    c_b1_filling: cover property (@(posedge clk) rst_n && state1 == S_FILLING);
    c_b1_ready:   cover property (@(posedge clk) rst_n && state1 == S_READY);
    c_b1_compute: cover property (@(posedge clk) rst_n && state1 == S_COMPUTE);
    // true ping-pong overlap: one bank computes while the other fills
    c_overlap0:   cover property (@(posedge clk) rst_n && state0 == S_COMPUTE && state1 == S_FILLING);
    c_overlap1:   cover property (@(posedge clk) rst_n && state1 == S_COMPUTE && state0 == S_FILLING);
    // each bank closes the loop COMPUTE -> EMPTY (the FSM cycle does not stall)
    c_b0_loop:    cover property (@(posedge clk)
        rst_n && past_ok && p_state0 == S_COMPUTE && p_rel && state0 == S_EMPTY);
    c_b1_loop:    cover property (@(posedge clk)
        rst_n && past_ok && p_state1 == S_COMPUTE && p_rel && state1 == S_EMPTY);
endmodule
