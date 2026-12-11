// fp_add_e8f23 -- area-oriented single-path IEEE-754 binary32 adder (RNE, subnormals, canonical NaN 0x7FC00000)
module fp_add_e8f23 (input [31:0] a, input [31:0] b, output [31:0] y);
  // ---- magnitude compare & swap (|a| >= |b| <=> a[30:0] >= b[30:0]) ----
  wire        a_ge  = a[30:0] >= b[30:0];
  wire [30:0] big   = a_ge ? a[30:0] : b[30:0];
  wire [30:0] sml   = a_ge ? b[30:0] : a[30:0];
  wire        s_big = a_ge ? a[31] : b[31];
  wire        sub   = a[31] ^ b[31];

  wire [7:0]  eb = big[30:23];
  wire [7:0]  es = sml[30:23];
  wire        eb_nz = |eb;
  wire        es_nz = |es;
  wire [7:0]  eb_eff = {eb[7:1], eb[0] | ~eb_nz};
  wire [7:0]  es_eff = {es[7:1], es[0] | ~es_nz};
  wire [7:0]  delta = eb_eff - es_eff;

  wire [26:0] big_ext = {1'b0, eb_nz, big[22:0], 2'b00};

  // ---- alignment shift with sticky ----
  reg  [25:0] sh;
  reg         st;
  always @* begin
    sh = {es_nz, sml[22:0], 2'b00};
    st = 1'b0;
    if (|delta[7:5]) begin st = |sh; sh = 26'd0; end
    else begin
      if (delta[4]) begin st = st | (|sh[15:0]); sh = sh >> 16; end
      if (delta[3]) begin st = st | (|sh[7:0]);  sh = sh >> 8;  end
      if (delta[2]) begin st = st | (|sh[3:0]);  sh = sh >> 4;  end
      if (delta[1]) begin st = st | (|sh[1:0]);  sh = sh >> 2;  end
      if (delta[0]) begin st = st | sh[0];       sh = sh >> 1;  end
    end
  end

  // ---- add / subtract ----
  wire [26:0] mag = sub ? (big_ext - {1'b0, sh}) : (big_ext + {1'b0, sh});
  // MAG_ALT

  // ---- leading zero count (27 bits) ----
  reg [4:0] lz;
  integer i;
  always @* begin
    lz = 5'd27;
    for (i = 0; i < 27; i = i + 1)
      if (mag[i]) lz = 26 - i;
  end
  wire mag_zero = ~|mag;

  // shift limited by eb_eff so result exponent never drops below the subnormal range
  wire [8:0] dd = {1'b0, eb_eff} - {4'b0, lz};
  wire       lt = ~dd[8] & ~mag_zero;          // lz <= eb_eff
  wire [4:0] nsh = lt ? lz : eb_eff[4:0];
  wire [7:0] e_base = lt ? dd[7:0] : 8'd0;    // exponent - hidden

  wire [26:0] nrm = mag << nsh;
  wire        hid = nrm[26];
  wire [22:0] frac = nrm[25:3];
  wire        G = nrm[2];
  wire        R = nrm[1];
  wire        S = st | nrm[0];
  wire        rnd = G & (R | (sub ? (~S & frac[0]) : (S | frac[0])));

  wire [23:0] fr = {1'b0, frac} + rnd;
  wire [7:0]  ex = e_base + {6'd0, fr[23] & hid, fr[23] ^ hid};
  wire        ovf = &ex;

  // ---- specials ----
  wire spec = &eb;                         // big is Inf or NaN
  wire is_nan = (|big[22:0]) | ((&es) & sub);
  wire sgn = s_big & ~(sub & mag_zero);

  assign y = spec ? (is_nan ? 32'h7FC00000 : {s_big, 8'hFF, 23'd0})
               : {sgn, ex, ovf ? 23'd0 : fr[22:0]};
endmodule
