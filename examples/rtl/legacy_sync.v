// Verilog-1995 style ports and a UDP
primitive mux_udp (y, s, a, b);
  output y;
  input s, a, b;
  table
    0 0 ? : 0;
    0 1 ? : 1;
    1 ? 0 : 0;
    1 ? 1 : 1;
  endtable
endprimitive

module legacy_sync (clk, d, q, q_n);
  parameter STAGES = 2;
  input clk;
  input d;
  output q;
  output q_n;
  reg [STAGES-1:0] sr;
  wire q;
  always @(posedge clk) sr <= {sr[STAGES-2:0], d};
  assign q = sr[STAGES-1];
  not u_inv (q_n, q);
endmodule
