// Attach the AXI4-Stream monitor to the m_axis port of llm_decode_top.
bind llm_decode_top axis_props #(.DW(OUT_LANES*32)) u_axis_props (
    .clk(clk), .rst_n(rst_n),
    .tdata(m_axis_tdata), .tvalid(m_axis_tvalid),
    .tready(m_axis_tready), .tlast(m_axis_tlast)
);
