// Sum of four 8-bit numbers using carry-save (4:2) compression and a single
// carry-propagate adder. Functionally identical to the original chained adders.
module example(
    input [7:0] a,
    input [7:0] b,
    input [7:0] c,
    input [7:0] d,
    output [9:0] sum  // Output to accommodate possible overflow
);
    // level 1: 3:2 compress a,b,c
    wire [7:0] s1 = a ^ b ^ c;
    wire [7:0] c1 = (a & b) | (a & c) | (b & c);
    // level 2: bit 0 is a half adder (s1[0], d[0]); bits 1..7 full adders (s1, c1<<1, d)
    wire       s2_0 = s1[0] ^ d[0];
    wire       c2_0 = s1[0] & d[0];
    wire [6:0] s2 = s1[7:1] ^ c1[6:0] ^ d[7:1];
    wire [6:0] c2 = (s1[7:1] & c1[6:0]) | (s1[7:1] & d[7:1]) | (c1[6:0] & d[7:1]);
    // final CPA on weights 2..: {c1[7], s2} + {c2, c2_0}
    assign sum[0] = s2_0;
    assign sum[9:1] = {1'b0, c1[7], s2} + {1'b0, c2, c2_0};
endmodule
