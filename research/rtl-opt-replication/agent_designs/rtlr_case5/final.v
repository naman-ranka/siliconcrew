// Area-optimized drop-in replacement for `example` (8-bit + 8-bit -> 9-bit sum).
// Low nibble: explicit Brent-Kung prefix carries; group carry-out c4 feeds a
// 4-bit chained adder for the high nibble.
module example(
    input  [7:0] a,
    input  [7:0] b,
    output [8:0] sum
);
    wire [3:0] g = a[3:0] & b[3:0];
    wire [3:0] p = a[3:0] ^ b[3:0];
    wire g10 = g[1] | (p[1] & g[0]);
    wire g20 = g[2] | (p[2] & g10);
    wire g32 = g[3] | (p[3] & g[2]);
    wire p32 = p[3] & p[2];
    wire g30 = g32 | (p32 & g10);
    assign sum[3:0] = p ^ {g20, g10, g[0], 1'b0};
    assign sum[8:4] = {1'b0, a[7:4]} + {1'b0, b[7:4]} + {4'd0, g30};
endmodule
