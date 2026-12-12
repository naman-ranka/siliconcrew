module arithmetic_operations(
    input [31:0] A, B, C, D, E, F, G, H,
    output [31:0] result1, result2, result3, result4, result5, result6
);

// Shared subexpressions; all arithmetic is modulo 2^32.
// C*D and D*C are one multiplier; A+B and B+A are one adder; E-F is shared.
// result5: (C*D + B) - (F + B + A) == C*D - (F + A)   (B cancels mod 2^32)
// Multiplier operands are kept structurally identical to the original
// (up to commutation) so that bit-level equivalence checking stays easy.
wire [31:0] cd  = C * D;
wire [31:0] ab  = A + B;
wire [31:0] ef  = E - F;

assign result1 = ab + cd;
assign result2 = cd + ef;
assign result3 = ab + G + H;
assign result4 = (cd + E) * ab;
assign result5 = cd - (F + A);
assign result6 = (A + C + B) * ef;

endmodule
