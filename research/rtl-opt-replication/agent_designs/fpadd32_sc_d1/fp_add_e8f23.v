// fp_add_e8f23 -- delay-oriented dual-path (near/far) IEEE-754 binary32 adder
// RNE, full subnormal support, canonical NaN 0x7FC00000, x+(-x)=+0
module fp_add_e8f23 (input [31:0] a, input [31:0] b, output [31:0] y);
  // ---------------- leading-zero counter (tree), 32-bit -------------
  function [5:0] lzc32;   // {all_zero, count}
    input [31:0] x;
    reg [15:0] z1, c1;
    reg [7:0]  z2; reg [1:0] c2 [0:7];
    reg [3:0]  z3; reg [2:0] c3 [0:3];
    reg [1:0]  z4; reg [3:0] c4 [0:1];
    integer i;
    begin
      for (i = 0; i < 16; i = i + 1) begin
        z1[i] = ~x[2*i+1] & ~x[2*i];
        c1[i] = ~x[2*i+1];
      end
      for (i = 0; i < 8; i = i + 1) begin
        z2[i] = z1[2*i+1] & z1[2*i];
        c2[i] = z1[2*i+1] ? {1'b1, c1[2*i]} : {1'b0, c1[2*i+1]};
      end
      for (i = 0; i < 4; i = i + 1) begin
        z3[i] = z2[2*i+1] & z2[2*i];
        c3[i] = z2[2*i+1] ? {1'b1, c2[2*i]} : {1'b0, c2[2*i+1]};
      end
      for (i = 0; i < 2; i = i + 1) begin
        z4[i] = z3[2*i+1] & z3[2*i];
        c4[i] = z3[2*i+1] ? {1'b1, c3[2*i]} : {1'b0, c3[2*i+1]};
      end
      lzc32 = {z4[1] & z4[0], z4[1] ? {1'b1, c4[0]} : {1'b0, c4[1]}};
    end
  endfunction

  wire sA = a[31], sB = b[31];
  wire [7:0] eA = a[30:23], eB = b[30:23];
  wire eA_nz = |eA, eB_nz = |eB;
  wire [7:0] eA_eff = {eA[7:1], eA[0] | ~eA_nz};
  wire [7:0] eB_eff = {eB[7:1], eB[0] | ~eB_nz};
  wire [23:0] mA = {eA_nz, a[22:0]};
  wire [23:0] mB = {eB_nz, b[22:0]};
  wire sub = sA ^ sB;

  // ---------------- exponent difference (both directions in parallel) ----
  wire [8:0] dAB = {1'b0, eA_eff} - {1'b0, eB_eff};
  wire [8:0] dBA = {1'b0, eB_eff} - {1'b0, eA_eff};
  wire       ge  = ~dAB[8];                     // eA_eff >= eB_eff
  wire [7:0] delta = ge ? dAB[7:0] : dBA[7:0];
  wire       d_eq0 = (eA_eff == eB_eff);
  wire       d_is1 = (dAB[7:0] == 8'd1) | (dBA[7:0] == 8'd1);
  wire [7:0] e_big = ge ? eA_eff : eB_eff;
  wire [23:0] m_big = ge ? mA : mB;
  wire [23:0] m_sml = ge ? mB : mA;

  // ================= FAR path (add, or sub with delta>=1) ==================
  reg  [25:0] sh;
  reg         st;
  always @* begin
    sh = {m_sml, 2'b00};
    st = 1'b0;
    if (|delta[7:5]) begin st = |m_sml; sh = 26'd0; end
    else begin
      if (delta[4]) begin st = st | (|sh[15:0]); sh = sh >> 16; end
      if (delta[3]) begin st = st | (|sh[7:0]);  sh = sh >> 8;  end
      if (delta[2]) begin st = st | (|sh[3:0]);  sh = sh >> 4;  end
      if (delta[1]) begin st = st | (|sh[1:0]);  sh = sh >> 2;  end
      if (delta[0]) begin st = st | sh[0];       sh = sh >> 1;  end
    end
  end
  wire [26:0] big_ext = {1'b0, m_big, 2'b00};
  wire [26:0] magf = sub ? (big_ext - {1'b0, sh}) : (big_ext + {1'b0, sh});

  wire eb_one = (e_big == 8'd1);
  wire f_s0 = magf[26];
  wire f_s1 = ~magf[26] & (magf[25] | eb_one);
  // f_s2 otherwise
  wire [25:0] nf = f_s0 ? magf[26:1] : f_s1 ? magf[25:0] : {magf[24:0], 1'b0};
  wire        xf = f_s0 & magf[0];
  wire        hidf = nf[25];
  wire [22:0] fracf = nf[24:2];
  wire        Gf = nf[1], Rf = nf[0];
  wire        Sf = st | xf;
  wire        rndf = Gf & (Rf | (sub ? (~Sf & fracf[0]) : (Sf | fracf[0])));
  wire [7:0]  ebf = f_s0 ? e_big : f_s1 ? e_big - 8'd1 : e_big - 8'd2;   // exponent - hidden
  wire [23:0] frf = {1'b0, fracf} + rndf;
  wire [7:0]  exf = ebf + {6'd0, frf[23] & hidf, frf[23] ^ hidf};
  wire        ovff = &exf;
  wire [30:0] resf = {exf, ovff ? 23'd0 : frf[22:0]};

  // ================= NEAR path (sub with delta 0 or 1), exact ===============
  wire [24:0] XA = {mA, 1'b0};
  wire [24:0] XB = {mB, 1'b0};
  wire [25:0] nAB = {1'b0, XA} - {1'b0, XB};
  wire [24:0] nBA = XB - XA;
  wire [24:0] P = ge ? XA : XB;
  wire [24:0] Q = ge ? XB : XA;
  wire [24:0] n1 = P - {1'b0, Q[24:1]};
  wire [24:0] magn = d_eq0 ? (nAB[25] ? nBA : nAB[24:0]) : n1;   // = mag[25:1]

  // limit marker: shift (in 27-bit mag coordinates) must not exceed e_big
  reg [31:0] mk;
  integer k;
  always @* begin
    mk = 32'd0;
    for (k = 1; k <= 26; k = k + 1)
      if (e_big == k) mk[31 - k] = 1'b1;
  end
  // 32-bit vector: bit31 <-> mag[26] (=0), bits30..6 <-> magn[24:0], bit5 <-> mag[0]=0
  wire [31:0] lzin = {1'b0, magn, 6'd0} | mk;
  wire [5:0]  lz = lzc32(lzin);
  wire [4:0]  shn = lz[4:0];
  wire [31:0] nn = {1'b0, magn, 6'd0} << shn;
  wire        hidn = nn[31];
  wire [22:0] fracn = nn[30:8];
  wire [7:0]  exn = e_big - {3'd0, shn} + {7'd0, hidn};
  wire [30:0] resn = {exn, fracn};
  wire near_sel = sub & (d_eq0 | (d_is1 & ~n1[24]));

  // ================= specials / sign =================
  wire a_ge   = a[30:0] >= b[30:0];
  wire eq     = a[30:0] == b[30:0];
  wire nanA = (&eA) & (|a[22:0]);
  wire nanB = (&eB) & (|b[22:0]);
  wire infA = (&eA) & ~(|a[22:0]);
  wire infB = (&eB) & ~(|b[22:0]);
  wire is_nan = nanA | nanB | (infA & infB & sub);
  wire is_inf = infA | infB;
  wire s_inf  = infA ? sA : sB;
  wire s_big  = a_ge ? sA : sB;
  wire zero_c = sub & eq;

  assign y = is_nan ? 32'h7FC00000 :
             is_inf ? {s_inf, 8'hFF, 23'd0} :
             zero_c ? 32'd0 :
             {s_big, near_sel ? resn : resf};
endmodule
