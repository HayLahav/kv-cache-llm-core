// Attach the property module to every ping_pong_buffer instance (no RTL edits).
bind ping_pong_buffer pp_props u_pp_props (
    .clk(clk), .rst_n(rst_n),
    .state0(state0), .state1(state1),
    .wr_bank(wr_bank), .rd_bank(rd_bank),
    .do_wr(do_wr), .do_commit(do_commit),
    .do_acquire(do_acquire), .do_release(do_release),
    .wr_ready(wr_ready), .rd_ready(rd_ready)
);
