`timescale 1ns/1ps
`define MK_INST(T, N) T u_``N (.a(N), .y(N``_y));
`define W(x) [(x)-1:0]
import tricky_pkg::*;

package tricky_pkg;
  typedef logic [7:0] byte_t;
  typedef struct packed { byte_t lo; byte_t hi; } word_t;
  typedef union packed { word_t w; logic [15:0] raw; } word_u;
  class helper; function void f(); begin end endfunction endclass
  function automatic int add(int a, int b); return a + b; endfunction
endpackage

module leaf #(parameter type T = logic [3:0], parameter N = 2) (input T a, output T y);
  assign y = a;
endmodule

(* keep_hierarchy = "yes" *)
module tricky_top #(parameter int N = 4, parameter W = 8)
(
  input  wire                  clk, rst,
  input  logic `W(W)           a [N],
  input  tricky_pkg::word_t    w_in,
  output word_u                w_out,
`ifdef EXTRA_PORTS
  output logic                 extra,
`elsif OTHER
  output logic                 other,
`else
  output logic                 neither,
`endif
  inout  wire [1:0]            pad,
  output logic signed [W:0]    s
);
  localparam int DEPTH = 2 ** N;
  typedef enum {IDLE, RUN} st_e;
  st_e st;

  function automatic logic f(input logic x);
    begin
      if (x) return 1'b1;
      else return 1'b0;
    end
  endfunction

  always_ff @(posedge clk) begin : p_seq
    case (st)
      IDLE: begin st <= RUN; end
      default: st <= IDLE;
    endcase
  end

  property p_a; @(posedge clk) rst |-> ##1 !st; endproperty
  a_p: assert property (p_a) else $error("x");
  cover property (@(posedge clk) st == RUN);

  generate
    if (N > 2) begin : g_big
      leaf #(.T(logic [7:0])) u_leaf_big (.a(a[0]), .y());
    end else begin : g_small
      leaf u_leaf_small (.a(), .y());
    end
    for (genvar i = 0; i < N; i++) begin : g_arr
      leaf #(.N(i)) u_leaf (.*);
    end
    case (W)
      8: leaf u_case8 (.a(a[1]), .y());
      16, 32: begin : g_wide
        leaf u_case_wide (.a(a[2]), .y());
      end
      default: begin
        leaf u_case_def (.a(), .y());
      end
    endcase
  endgenerate

  `MK_INST(leaf, inst0)
  leaf u_arr [3:0] (.a(a[3]), .y());
  \esc$name[0]  u_esc (.a(1'b0));
  defparam u_case8.N = 3;
  bufif1 (strong0, weak1) #(1,2) b1 (pad[0], s[0], rst);
  CELL_X1 \u_reg[0]  ( .A(\n[3] ), .Y(net_1) );
  nand (n1, a[0][0], a[0][1]);
  assign s = $signed({1'b0, w_in});
endmodule : tricky_top

module ansi_mixed(a, b, c);
  input [3:0] a;
  output reg [3:0] b;
  output c;
  wire [7:0] c;
endmodule
