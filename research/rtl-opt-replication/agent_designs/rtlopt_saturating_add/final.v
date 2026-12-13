// Optimized saturating_add.
// In the original, sum = a + b is computed at 9 bits with both operands
// sign-extended, so sum[8] == a[7] when a[7]==b[7]. Hence the registered
// overflow (~a7 & ~b7 & sum8) and underflow (a7 & b7 & ~sum8) flags are
// identically 0 after the first clock edge, and z reduces to a registered
// 8-bit wrap-around add with the same 1-cycle latency.
module saturating_add (
    input clk,
    input signed [7:0] a, b,
    output reg signed [7:0] z
);
    always @(posedge clk)
        z <= a + b;
endmodule
