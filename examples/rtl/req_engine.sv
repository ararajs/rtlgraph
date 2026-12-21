module req_engine
  import bus_pkg::*;
(
  input  logic   clk,
  input  logic   rst_n,
  input  req_t   req,
  input  logic   req_valid,
  output rsp_t   rsp,
  output logic   rsp_valid,
  simple_bus_if.master bus
);
  assign bus.valid = req_valid;
  assign bus.addr  = req.addr;
  assign bus.data  = req.wdata;
  assign rsp.ok    = bus.ready;
  assign rsp.rdata = '0;
  `REG(rsp_valid, req_valid & bus.ready, clk)
endmodule
