module fp_mul_e5f10_reg (input wire clk,
  input wire [15:0] a,
  input wire [15:0] b,
  output reg [15:0] y);
  reg [15:0] a_q; //[15:0] a_d;
  reg [15:0] b_q; //[15:0] b_d;
  wire [15:0] y_c;
  fp_mul_e5f10 u_core (.a(a_q), .b(b_q), .y(y_c));
  always @(posedge clk) begin
    a_q <= a;
    b_q <= b;
    y <= y_c;
  end
endmodule
