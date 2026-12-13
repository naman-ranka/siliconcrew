module fp_add_e8f23_reg (input wire clk,
  input wire [31:0] a,
  input wire [31:0] b,
  output reg [31:0] y);
  reg [31:0] a_q; //[31:0] a_d;
  reg [31:0] b_q; //[31:0] b_d;
  wire [31:0] y_c;
  fp_add_e8f23 u_core (.a(a_q), .b(b_q), .y(y_c));
  always @(posedge clk) begin
    a_q <= a;
    b_q <= b;
    y <= y_c;
  end
endmodule
