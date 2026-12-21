module debug_unit #(parameter int W = 32) (
  input  logic         clk,
  input  logic [W-1:0] probe,
  output logic         trig
);
  assign trig = ^probe;
endmodule
