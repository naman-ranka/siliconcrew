// Optimized drop-in replacement for module `example`.
// - ADD (000) and ADDReverse (111) compute the same 8-bit sum: one adder tree.
// - The 4-operand sum is built as (a+c)+(b+d), so the partial sums are reused
//   by SEL_SUM (sel ? a+c : b+d) instead of two extra adders.
// - opcode[3]=1 (values 8..15) always yields 0, exactly as the original default.
module example(
    input [7:0] input_a,
    input [7:0] input_b,
    input [7:0] input_c,
    input [7:0] input_d,
    input [3:0] opcode,
    input sel,
    output reg [7:0] result,
    output zero_flag
);
wire [7:0] p    = input_a + input_c;
wire [7:0] q    = input_b + input_d;
wire [7:0] s4   = p + q;
wire [7:0] diff = input_a - input_b;
always @(*) begin
    if (opcode[3]) result = 8'b0;
    else case (opcode[2:0])
        3'b000, 3'b111: result = s4;
        3'b001: result = diff;
        3'b010: result = input_a & input_b;
        3'b011: result = input_a | input_b;
        3'b100: result = input_a ^ input_b;
        3'b101: result = ~input_a;
        default: result = sel ? p : q;   // 3'b110 SEL_SUM
    endcase
end
assign zero_flag = ~|result;
endmodule
