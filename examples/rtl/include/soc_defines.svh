`ifndef SOC_DEFINES_SVH
`define SOC_DEFINES_SVH

`define DATA_W 32
`define ADDR_W 16
// Comment out to remove the debug port from soc_top
`define HAS_DEBUG
`define REG(q, d, clk) always_ff @(posedge clk) q <= d;

`endif
