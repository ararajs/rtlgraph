interface simple_bus_if #(parameter int AW = 16, parameter int DW = 32) (input logic clk);
  logic          valid;
  logic          ready;
  logic [AW-1:0] addr;
  logic [DW-1:0] data;

  modport master (output valid, addr, data, input ready, input clk);
  modport slave  (input valid, addr, data, output ready, input clk);
endinterface
