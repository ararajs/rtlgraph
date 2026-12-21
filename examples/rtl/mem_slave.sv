module mem_slave (simple_bus_if.slave bus, output logic [7:0] hits);
  always_ff @(posedge bus.clk) if (bus.valid) hits <= hits + 1;
  assign bus.ready = 1'b1;
endmodule
