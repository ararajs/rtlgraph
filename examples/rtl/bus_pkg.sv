`include "soc_defines.svh"
package bus_pkg;
  localparam int unsigned DW = `DATA_W;
  typedef enum logic [1:0] {OP_READ, OP_WRITE, OP_IDLE = 2'b11} op_e;
  typedef struct packed {
    op_e               op;
    logic [`ADDR_W-1:0] addr;
    logic [DW-1:0]     wdata;
  } req_t;
  typedef struct packed {
    logic          ok;
    logic [DW-1:0] rdata;
  } rsp_t;
endpackage
