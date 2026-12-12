// final_area.v  (variant v15) -- FP16 (e5f10) multiplier, area-optimized.
// Bit-exact with fp_mul_e5f10_reference.v (IEEE RNE, full subnormals, NaN=7E00).
// Ideas: explicit 3:2 CSA multiplier, single unified right shift (normal/subnormal),
// MSB-first explicit barrel shifter, sticky from trailing-zero counts of the inputs,
// rounding carry ripples straight into the exponent field.
module fp_mul_e5f10 (input [15:0] a, input [15:0] b, output [15:0] y);
  wire sY = a[15] ^ b[15];
  wire [4:0] eA = a[14:10], eB = b[14:10];
  wire [9:0] fA = a[9:0],  fB = b[9:0];
  wire eAz = ~|eA, eBz = ~|eB, eAo = &eA, eBo = &eB, fAz = ~|fA, fBz = ~|fB;
  wire zA = eAz & fAz, zB = eBz & fBz;
  wire infA = eAo & fAz, infB = eBo & fBz;
  wire nan = (eAo & ~fAz) | (eBo & ~fBz) | (infA & zB) | (zA & infB);
  wire inf_in = infA | infB, zero_in = zA | zB;
  wire hA = ~eAz, hB = ~eBz;
  wire [10:0] mA = {hA, fA}, mB = {hB, fB};

  // ---- multiplier: P = mA * mB (explicit CSA tree) ----
  wire [21:0] r0 = {12'b0, fA & {10{fB[0]}}};
  wire [21:0] r1 = {11'b0, fA & {10{fB[1]}}, 1'b0};
  wire [21:0] r2 = {10'b0, fA & {10{fB[2]}}, 2'b0};
  wire [21:0] r3 = {9'b0,  fA & {10{fB[3]}}, 3'b0};
  wire [21:0] r4 = {8'b0,  fA & {10{fB[4]}}, 4'b0};
  wire [21:0] r5 = {7'b0,  fA & {10{fB[5]}}, 5'b0};
  wire [21:0] r6 = {6'b0,  fA & {10{fB[6]}}, 6'b0};
  wire [21:0] r7 = {5'b0,  fA & {10{fB[7]}}, 7'b0};
  wire [21:0] r8 = {4'b0,  fA & {10{fB[8]}}, 8'b0};
  wire [21:0] r9 = {3'b0,  fA & {10{fB[9]}}, 9'b0};
  wire [21:0] rh1 = {1'b0, hA & hB, fB & {10{hA}}, 10'b0};
  wire [21:0] rh2 = {2'b0, fA & {10{hB}}, 10'b0};
  function automatic [43:0] csa(input [21:0] x, input [21:0] y2, input [21:0] z);
    reg [21:0] s, c;
    begin
      s = x ^ y2 ^ z;
      c = ((x & y2) | (x & z) | (y2 & z)) << 1;
      csa = {c, s};
    end
  endfunction
  wire [43:0] l1a = csa(r0, r1, r2);
  wire [43:0] l1b = csa(r3, r4, r5);
  wire [43:0] l1c = csa(r6, r7, r8);
  wire [43:0] l2a = csa(l1a[21:0], l1a[43:22], l1b[21:0]);
  wire [43:0] l2b = csa(l1b[43:22], l1c[21:0], l1c[43:22]);
  wire [43:0] l2c = csa(r9, rh1, rh2);
  wire [43:0] l3a = csa(l2a[21:0], l2a[43:22], l2b[21:0]);
  wire [43:0] l3b = csa(l2b[43:22], l2c[21:0], l2c[43:22]);
  wire [43:0] l4a = csa(l3a[21:0], l3a[43:22], l3b[21:0]);
  wire [43:0] l5a = csa(l4a[21:0], l4a[43:22], l3b[43:22]);
  wire [21:0] P = l5a[21:0] + l5a[43:22];

  wire [5:0] es = {1'b0, eA[4:1], eA[0] | eAz} + {1'b0, eB[4:1], eB[0] | eBz};
  reg [3:0] lz; integer i;
  always @* begin lz = 4'd12; for (i = 10; i <= 21; i = i + 1) if (P[i]) lz = 21 - i; end
  reg [3:0] tzA, tzB; integer j;
  always @* begin tzA = 4'd10; tzB = 4'd10;
    for (j = 9; j >= 0; j = j - 1) begin if (mA[j]) tzA = j; if (mB[j]) tzB = j; end end
  wire [4:0] tz = tzA + tzB;
  wire [6:0] t = {1'b0, es} - {3'b0, lz};
  wire sub = t[6] | (t < 7'd15);
  wire ovf = ~t[6] & (t >= 7'd45);
  wire [5:0] ksub = 6'd26 - es;
  wire [4:0] k = sub ? ksub[4:0] : (5'd11 - {1'b0, lz});
  wire [32:0] s0 = {P, 11'b0};
  wire [32:0] s1 = k[4] ? {16'b0, s0[32:16]} : s0;
  wire [32:0] s2 = k[3] ? {8'b0,  s1[32:8]}  : s1;
  wire [32:0] s3 = k[2] ? {4'b0,  s2[32:4]}  : s2;
  wire [32:0] s4 = k[1] ? {2'b0,  s3[32:2]}  : s3;
  wire [32:0] R  = k[0] ? {1'b0,  s4[32:1]}  : s4;
  wire [10:0] mant = R[21:11]; wire G = R[10];
  wire S = ({1'b0, tz} + 6'd2) <= {1'b0, k};
  wire rnd = G & (S | mant[0]);
  wire [6:0] en = t - 7'd14;
  wire [4:0] ep = sub ? 5'd0 : en[4:0];
  wire [14:0] y15 = {ep, mant[9:0]} + {14'b0, rnd};
  assign y = nan ? 16'h7E00 : (inf_in | (ovf & ~zero_in)) ? {sY, 15'h7C00} :
             zero_in ? {sY, 15'h0000} : {sY, y15};
endmodule
