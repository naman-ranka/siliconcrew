// final_delay.v  (variant v14) -- FP16 (e5f10) multiplier, delay-optimized.
// Bit-exact with fp_mul_e5f10_reference.v (IEEE RNE, full subnormals, NaN=7E00).
// Ideas: explicit CSA multiplier with hidden-bit rows entering late, input-side LZC,
// parallel subnormal/normal shifters, 1-bit normalization select, carry-select rounding.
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

  // ---- multiplier: P = mA * mB ----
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
  // level 1: 10 fast rows -> 7
  wire [43:0] l1a = csa(r0, r1, r2);
  wire [43:0] l1b = csa(r3, r4, r5);
  wire [43:0] l1c = csa(r6, r7, r8);
  // level 2: 7 + 2 hidden rows = 9 -> 6
  wire [43:0] l2a = csa(l1a[21:0], l1a[43:22], l1b[21:0]);
  wire [43:0] l2b = csa(l1b[43:22], l1c[21:0], l1c[43:22]);
  wire [43:0] l2c = csa(r9, rh1, rh2);
  // level 3: 6 -> 4
  wire [43:0] l3a = csa(l2a[21:0], l2a[43:22], l2b[21:0]);
  wire [43:0] l3b = csa(l2b[43:22], l2c[21:0], l2c[43:22]);
  // level 4: 4 -> 3
  wire [43:0] l4a = csa(l3a[21:0], l3a[43:22], l3b[21:0]);
  // level 5: 3 -> 2
  wire [43:0] l5a = csa(l4a[21:0], l4a[43:22], l3b[43:22]);
  wire [21:0] P = l5a[21:0] + l5a[43:22];

  wire [5:0] es = {1'b0, eA[4:1], eA[0] | eAz} + {1'b0, eB[4:1], eB[0] | eBz};

  function automatic [3:0] clz10(input [9:0] f);   // leading zeros of {f,6'b100000}: 0..10
    reg [15:0] x16; reg [7:0] x8; reg [3:0] x4; reg [1:0] x2; reg z8, z4, z2, z1;
    begin
      x16 = {f, 6'b100000};
      z8 = ~|x16[15:8]; x8 = z8 ? x16[7:0] : x16[15:8];
      z4 = ~|x8[7:4];   x4 = z4 ? x8[3:0]  : x8[7:4];
      z2 = ~|x4[3:2];   x2 = z2 ? x4[1:0]  : x4[3:2];
      z1 = ~x2[1];
      clz10 = {z8, z4, z2, z1};
    end
  endfunction
  wire [3:0] clzA = clz10(fA), clzB = clz10(fB);
  wire [3:0] L    = eAz ? clzA + 4'd1 : eBz ? clzB + 4'd1 : 4'd0;
  wire [3:0] knrm = eAz ? 4'd10 - clzA : eBz ? 4'd10 - clzB : 4'd11;   // 11 - L

  reg [3:0] tzA, tzB; integer i;
  always @* begin
    tzA = 4'd10; tzB = 4'd10;
    for (i = 9; i >= 0; i = i - 1) begin
      if (mA[i]) tzA = i;
      if (mB[i]) tzB = i;
    end
  end
  wire [4:0] tz2 = tzA + tzB + 5'd2;   // tz(P)+2

  wire [6:0] es7 = {1'b0, es};
  wire [6:0] L7  = {3'b0, L};
  wire sub_hi = es7 < (L7 + 7'd15);
  wire sub_lo = es7 < (L7 + 7'd16);
  wire ovf_hi = es7 >= (L7 + 7'd45);
  wire ovf_lo = es7 >= (L7 + 7'd46);
  wire [6:0] en_hi = es7 - L7 - 7'd14;
  wire [4:0] ep_hi = en_hi[4:0];
  wire [4:0] ep_lo = en_hi[4:0] - 5'd1;
  wire [4:0] ksub = 5'd26 - es[4:0];   // only used when sub_hi (es <= 25)

  wire S_s  = tz2 <= ksub;
  wire S_nh = tz2 <= {1'b0, knrm};
  wire S_nl = (tz2 + 5'd1) <= {1'b0, knrm};

  wire [32:0] Pw = {P, 11'b0};
  wire [32:0] Rs = Pw >> ksub;
  wire [32:0] Rn = Pw >> knrm;
  wire c = P[5'd21 - {1'b0, L}];

  reg [10:0] mant; reg G, S; reg [4:0] ep; reg ovf;
  always @* begin
    if (sub_hi) begin
      mant = Rs[21:11]; G = Rs[10]; S = S_s; ep = 5'd0; ovf = 1'b0;
    end else if (c) begin
      mant = Rn[21:11]; G = Rn[10]; S = S_nh; ep = ep_hi; ovf = ovf_hi;
    end else if (~sub_lo) begin
      mant = Rn[20:10]; G = Rn[9];  S = S_nl; ep = ep_lo; ovf = ovf_lo;
    end else begin
      mant = Rn[21:11]; G = Rn[10]; S = S_nh; ep = 5'd0; ovf = 1'b0;
    end
  end
  wire rnd = G & (S | mant[0]);
  wire [14:0] y15a = {ep, mant[9:0]};
  wire [14:0] y15b = y15a + 15'd1;
  wire [14:0] y15 = rnd ? y15b : y15a;

  wire special = nan | inf_in | zero_in;
  wire [15:0] yspec = nan ? 16'h7E00 : inf_in ? {sY, 15'h7C00} : {sY, 15'h0000};
  assign y = special ? yspec : ovf ? {sY, 15'h7C00} : {sY, y15};
endmodule
