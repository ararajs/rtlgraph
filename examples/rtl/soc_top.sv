`include "soc_defines.svh"
module soc_top
  import bus_pkg::*;
#(
  parameter int LANES = 2
) (
  input  logic              clk,
  input  logic              rst_n,
  input  req_t              req,
  input  logic              req_valid,
  output rsp_t              rsp,
  output logic              rsp_valid,
  input  logic [`DATA_W-1:0] din,
  output logic [`DATA_W-1:0] dout,
`ifdef HAS_DEBUG
  output logic              dbg_trig,
`endif
  input  logic              async_in,
  output logic              sync_out
);
  simple_bus_if #(.AW(`ADDR_W), .DW(`DATA_W)) u_bus (.clk(clk));

  req_engine u_eng (
    .clk, .rst_n, .req, .req_valid, .rsp, .rsp_valid,
    .bus(u_bus.master)
  );

  mem_slave u_mem (.bus(u_bus.slave), .hits());

  logic full, empty, gated, muxed;
  sync_fifo #(.WIDTH(`DATA_W), .DEPTH(32)) u_fifo (
    .clk   (clk),
    .rst_n (rst_n),
    .push  (req_valid),
    .wdata (din),
    .full  (full),
    .pop   (!empty),
    .rdata (dout),
    .empty (empty),
    .count ()
  );

  genvar g;
  generate
    for (g = 0; g < LANES; g++) begin : g_lane
      legacy_sync #(3) u_sync (clk, async_in, , );
    end
  endgenerate

  legacy_sync u_sync_out (.clk(clk), .d(async_in), .q(sync_out), .q_n());
  and u_and (gated, req_valid, rst_n);
  mux_udp u_mux (muxed, req_valid, full, empty);

  // a little glue logic
  logic        busy;
  logic [`DATA_W-1:0] din_q;
  assign busy = full | !empty;
  always_ff @(posedge clk or negedge rst_n) begin : p_din_q
    if (!rst_n) din_q <= '0;
    else if (busy) din_q <= din;
  end

`ifdef HAS_DEBUG
  debug_unit #(.W(`DATA_W)) u_dbg (.clk(clk), .probe(din_q), .trig(dbg_trig));
`endif
endmodule
