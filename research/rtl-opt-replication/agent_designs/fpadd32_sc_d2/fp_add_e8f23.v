// fp_add_e8f23 -- delay-oriented dual-path (near/far) IEEE-754 binary32 adder, v2
// RNE, full subnormal support, canonical NaN 0x7FC00000, x+(-x)=+0
// All wide carries use explicit Kogge-Stone prefix adders (no ripple chains).

module fpadd_ks #(parameter W = 8) (input [W-1:0] a, input [W-1:0] b, input cin,
                                    output [W-1:0] s, output cout);
  localparam L = $clog2(W + 1);
  localparam N = W + 1;
  wire [N*(L+1)-1:0] G, P;
  assign G[N-1:0] = {a & b, cin};
  assign P[N-1:0] = {a ^ b, 1'b0};
  genvar l, i;
  generate
    for (l = 0; l < L; l = l + 1) begin : lv
      for (i = 0; i < N; i = i + 1) begin : bt
        if (i >= (1 << l)) begin : op
          assign G[(l+1)*N + i] = G[l*N + i] | (P[l*N + i] & G[l*N + i - (1 << l)]);
          assign P[(l+1)*N + i] = P[l*N + i] & P[l*N + i - (1 << l)];
        end else begin : pass
          assign G[(l+1)*N + i] = G[l*N + i];
          assign P[(l+1)*N + i] = P[l*N + i];
        end
      end
    end
  endgenerate
  assign s    = (a ^ b) ^ G[L*N + W - 1 : L*N];
  assign cout = G[L*N + W];
endmodule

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
  wire [7:0] dAB, dBA;
  wire       cAB, cBA;
  fpadd_ks #(8) u_dab (.a(eA_eff), .b(~eB_eff), .cin(1'b1), .s(dAB), .cout(cAB));
  fpadd_ks #(8) u_dba (.a(eB_eff), .b(~eA_eff), .cin(1'b1), .s(dBA), .cout(cBA));
  wire       ge  = cAB;                          // eA_eff >= eB_eff
  wire [7:0] delta = ge ? dAB : dBA;
  wire       d_eq0 = (eA_eff == eB_eff);
  wire       d_is1 = (dAB == 8'd1) | (dBA == 8'd1);
  wire [7:0] e_big = ge ? eA_eff : eB_eff;
  wire [23:0] m_big = ge ? mA : mB;
  wire [23:0] m_sml = ge ? mB : mA;

  // exponent candidates (off the critical path)
  wire [7:0] e_p2 = e_big + 8'd2;
  wire [7:0] e_p1 = e_big + 8'd1;
  wire [7:0] e_m1 = e_big - 8'd1;
  wire       eb_one = (e_big == 8'd1);

  // ================= FAR path (add, or sub with delta>=1) ==================
  reg  [25:0] sh;
  reg         st;
  always @* begin
    sh = {m_sml, 2'b00};
    st = 1'b0;
    if (delta[0]) begin st = st | sh[0];       sh = sh >> 1;  end
    if (delta[1]) begin st = st | (|sh[1:0]);  sh = sh >> 2;  end
    if (delta[2]) begin st = st | (|sh[3:0]);  sh = sh >> 4;  end
    if (delta[3]) begin st = st | (|sh[7:0]);  sh = sh >> 8;  end
    if (delta[4]) begin st = st | (|sh[15:0]); sh = sh >> 16; end
    if (|delta[7:5]) begin st = |m_sml; sh = 26'd0; end
  end
  wire [26:0] magf;
  wire        cf_unused;
  fpadd_ks #(27) u_far (.a({1'b0, m_big, 2'b00}), .b({27{sub}} ^ {1'b0, sh}), .cin(sub),
                        .s(magf), .cout(cf_unused));

  // three normalisation cases computed in parallel
  //  c0: magf[26]=1 (carry out)  frac=magf[25:3] G=magf[2] R=magf[1] S=st|magf[0]
  //  c1: magf[25]=1 or e_big==1  frac=magf[24:2] G=magf[1] R=magf[0] S=st
  //  c2: otherwise (lead at 24)  frac=magf[23:1] G=magf[0] R=0       S=st
  wire [22:0] fr0 = magf[25:3];
  wire [22:0] fr1 = magf[24:2];
  wire [22:0] fr2 = magf[23:1];
  wire S0 = st | magf[0];
  wire rn0 = magf[2] & (magf[1] | (sub ? (~S0 & fr0[0]) : (S0 | fr0[0])));
  wire rn1 = magf[1] & (magf[0] | (sub ? (~st & fr1[0]) : (st | fr1[0])));
  wire rn2 = magf[0] & (sub ? (~st & fr2[0]) : (st | fr2[0]));

  // prefix-AND incrementers
  wire [22:0] pa0, pa1, pa2;
  genvar q;
  generate for (q = 0; q < 23; q = q + 1) begin : pg
    if (q == 0) begin : z
      assign pa0[q] = 1'b1;
      assign pa1[q] = 1'b1;
      assign pa2[q] = 1'b1;
    end else begin : nz
      assign pa0[q] = &fr0[q-1:0];
      assign pa1[q] = &fr1[q-1:0];
      assign pa2[q] = &fr2[q-1:0];
    end
  end endgenerate
  wire [22:0] fi0 = fr0 ^ ({23{rn0}} & pa0);
  wire [22:0] fi1 = fr1 ^ ({23{rn1}} & pa1);
  wire [22:0] fi2 = fr2 ^ ({23{rn2}} & pa2);
  wire cy0 = rn0 & (&fr0);
  wire cy1 = rn1 & (&fr1);
  wire cy2 = rn2 & (&fr2);
  wire hid1 = magf[25];

  wire f_s0 = magf[26];
  wire f_s1 = ~magf[26] & (magf[25] | eb_one);
  wire [7:0]  ex0 = cy0 ? e_p2 : e_p1;
  wire [7:0]  ex1 = (hid1 & cy1) ? e_p1 : (hid1 | cy1) ? e_big : e_m1;
  wire [7:0]  ex2 = cy2 ? e_big : e_m1;
  wire [7:0]  exf = f_s0 ? ex0 : f_s1 ? ex1 : ex2;
  wire [22:0] fif = f_s0 ? fi0 : f_s1 ? fi1 : fi2;
  wire        ovff = &exf;
  wire [30:0] resf = {exf, ovff ? 23'd0 : fif};

  // ================= NEAR path (sub with delta 0 or 1), exact ===============
  wire [24:0] XA = {mA, 1'b0};
  wire [24:0] XB = {mB, 1'b0};
  wire [24:0] nAB, nBA, n1;
  wire        cnAB, cnBA, cn1;
  fpadd_ks #(25) u_nab (.a(XA), .b(~XB), .cin(1'b1), .s(nAB), .cout(cnAB));
  fpadd_ks #(25) u_nba (.a(XB), .b(~XA), .cin(1'b1), .s(nBA), .cout(cnBA));
  wire [24:0] P = ge ? XA : XB;
  wire [24:0] Q = ge ? XB : XA;
  fpadd_ks #(25) u_n1 (.a(P), .b(~{1'b0, Q[24:1]}), .cin(1'b1), .s(n1), .cout(cn1));
  wire [24:0] magn = d_eq0 ? (cnAB ? nAB : nBA) : n1;   // = mag[25:1]

  reg [31:0] mk;
  integer k;
  always @* begin
    mk = 32'd0;
    for (k = 1; k <= 26; k = k + 1)
      if (e_big == k) mk[31 - k] = 1'b1;
  end
  wire [31:0] lzin = {1'b0, magn, 6'd0} | mk;
  wire [5:0]  lz = lzc32(lzin);
  wire [4:0]  shn = lz[4:0];
  reg  [31:0] nn;
  always @* begin
    nn = {1'b0, magn, 6'd0};
    if (shn[4]) nn = nn << 16;
    if (shn[3]) nn = nn << 8;
    if (shn[2]) nn = nn << 4;
    if (shn[1]) nn = nn << 2;
    if (shn[0]) nn = nn << 1;
  end
  wire        hidn = nn[31];
  wire [22:0] fracn = nn[30:8];
  wire [7:0]  exn0;
  wire        cexn;
  // (e_big+1) + ~shn + hidn = e_big - shn + hidn  (mod 256)
  fpadd_ks #(8) u_exn (.a(e_p1), .b(~{3'd0, shn}), .cin(hidn), .s(exn0), .cout(cexn));
  wire [7:0]  exn = exn0;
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
