// Behavioral replacements for the ASAP7 7.5T RVT sequential cells.
//
// The vendor views (asap7sc7p5t_SEQ_RVT_TT_220101.v) clock their altos_dff /
// altos_latch primitives from delayed_CLK / delayed_D, wires that only a
// $setuphold with delayed-signal support drives. Icarus does not support timing
// checks, warns "delayed signal ... will not be driven", and every such cell's
// output stays X. These models keep the vendor function (same ports, same
// edge/level, same QN inversion, same scan mux and clock-gate latch) without
// the timing wrapper. Written by hand from the vendor functional netlists and
// checked against them in tests/test_asap7_seq_compat_models.py (every cell,
// random stimulus, vendor delayed_* wires tied to their inputs).
`timescale 1ns/1ps

module DFFHQNx1_ASAP7_75t_R (QN, D, CLK);
  output QN;
  input D, CLK;
  reg s;
  always @(posedge CLK) s <= ~D;
  assign QN = s;
endmodule

module DFFHQNx2_ASAP7_75t_R (QN, D, CLK);
  output QN;
  input D, CLK;
  reg s;
  always @(posedge CLK) s <= ~D;
  assign QN = s;
endmodule

module DFFHQNx3_ASAP7_75t_R (QN, D, CLK);
  output QN;
  input D, CLK;
  reg s;
  always @(posedge CLK) s <= ~D;
  assign QN = s;
endmodule

module DFFHQx4_ASAP7_75t_R (Q, D, CLK);
  output Q;
  input D, CLK;
  reg s;
  always @(posedge CLK) s <= D;
  assign Q = s;
endmodule

module DFFLQNx1_ASAP7_75t_R (QN, D, CLK);
  output QN;
  input D, CLK;
  reg s;
  always @(negedge CLK) s <= ~D;
  assign QN = s;
endmodule

module DFFLQNx2_ASAP7_75t_R (QN, D, CLK);
  output QN;
  input D, CLK;
  reg s;
  always @(negedge CLK) s <= ~D;
  assign QN = s;
endmodule

module DFFLQNx3_ASAP7_75t_R (QN, D, CLK);
  output QN;
  input D, CLK;
  reg s;
  always @(negedge CLK) s <= ~D;
  assign QN = s;
endmodule

module DFFLQx4_ASAP7_75t_R (Q, D, CLK);
  output Q;
  input D, CLK;
  reg s;
  always @(negedge CLK) s <= D;
  assign Q = s;
endmodule

module DHLx1_ASAP7_75t_R (Q, D, CLK);
  output Q;
  input D, CLK;
  reg s;
  always @(*) if (CLK) s = D;
  initial #0 if (CLK) s = D;
  assign Q = s;
endmodule

module DHLx2_ASAP7_75t_R (Q, D, CLK);
  output Q;
  input D, CLK;
  reg s;
  always @(*) if (CLK) s = D;
  initial #0 if (CLK) s = D;
  assign Q = s;
endmodule

module DHLx3_ASAP7_75t_R (Q, D, CLK);
  output Q;
  input D, CLK;
  reg s;
  always @(*) if (CLK) s = D;
  initial #0 if (CLK) s = D;
  assign Q = s;
endmodule

module DLLx1_ASAP7_75t_R (Q, D, CLK);
  output Q;
  input D, CLK;
  reg s;
  always @(*) if (!CLK) s = D;
  initial #0 if (!CLK) s = D;
  assign Q = s;
endmodule

module DLLx2_ASAP7_75t_R (Q, D, CLK);
  output Q;
  input D, CLK;
  reg s;
  always @(*) if (!CLK) s = D;
  initial #0 if (!CLK) s = D;
  assign Q = s;
endmodule

module DLLx3_ASAP7_75t_R (Q, D, CLK);
  output Q;
  input D, CLK;
  reg s;
  always @(*) if (!CLK) s = D;
  initial #0 if (!CLK) s = D;
  assign Q = s;
endmodule

module ICGx1_ASAP7_75t_R (GCLK, ENA, SE, CLK);
  output GCLK;
  input ENA, SE, CLK;
  reg en;
  // Latch transparent while CLK is low. The initial evaluation covers a CLK
  // that starts low with ENA/SE that never change: @(*) would never fire.
  always @(*) if (!CLK) en = ENA | SE;
  initial #0 if (!CLK) en = ENA | SE;
  assign GCLK = CLK & en;
endmodule

module ICGx2_ASAP7_75t_R (GCLK, ENA, SE, CLK);
  output GCLK;
  input ENA, SE, CLK;
  reg en;
  // Latch transparent while CLK is low. The initial evaluation covers a CLK
  // that starts low with ENA/SE that never change: @(*) would never fire.
  always @(*) if (!CLK) en = ENA | SE;
  initial #0 if (!CLK) en = ENA | SE;
  assign GCLK = CLK & en;
endmodule

module ICGx2p67DC_ASAP7_75t_R (GCLK, ENA, SE, CLK);
  output GCLK;
  input ENA, SE, CLK;
  reg en;
  // Latch transparent while CLK is low. The initial evaluation covers a CLK
  // that starts low with ENA/SE that never change: @(*) would never fire.
  always @(*) if (!CLK) en = ENA | SE;
  initial #0 if (!CLK) en = ENA | SE;
  assign GCLK = CLK & en;
endmodule

module ICGx3_ASAP7_75t_R (GCLK, ENA, SE, CLK);
  output GCLK;
  input ENA, SE, CLK;
  reg en;
  // Latch transparent while CLK is low. The initial evaluation covers a CLK
  // that starts low with ENA/SE that never change: @(*) would never fire.
  always @(*) if (!CLK) en = ENA | SE;
  initial #0 if (!CLK) en = ENA | SE;
  assign GCLK = CLK & en;
endmodule

module ICGx4DC_ASAP7_75t_R (GCLK, ENA, SE, CLK);
  output GCLK;
  input ENA, SE, CLK;
  reg en;
  // Latch transparent while CLK is low. The initial evaluation covers a CLK
  // that starts low with ENA/SE that never change: @(*) would never fire.
  always @(*) if (!CLK) en = ENA | SE;
  initial #0 if (!CLK) en = ENA | SE;
  assign GCLK = CLK & en;
endmodule

module ICGx4_ASAP7_75t_R (GCLK, ENA, SE, CLK);
  output GCLK;
  input ENA, SE, CLK;
  reg en;
  // Latch transparent while CLK is low. The initial evaluation covers a CLK
  // that starts low with ENA/SE that never change: @(*) would never fire.
  always @(*) if (!CLK) en = ENA | SE;
  initial #0 if (!CLK) en = ENA | SE;
  assign GCLK = CLK & en;
endmodule

module ICGx5_ASAP7_75t_R (GCLK, ENA, SE, CLK);
  output GCLK;
  input ENA, SE, CLK;
  reg en;
  // Latch transparent while CLK is low. The initial evaluation covers a CLK
  // that starts low with ENA/SE that never change: @(*) would never fire.
  always @(*) if (!CLK) en = ENA | SE;
  initial #0 if (!CLK) en = ENA | SE;
  assign GCLK = CLK & en;
endmodule

module ICGx5p33DC_ASAP7_75t_R (GCLK, ENA, SE, CLK);
  output GCLK;
  input ENA, SE, CLK;
  reg en;
  // Latch transparent while CLK is low. The initial evaluation covers a CLK
  // that starts low with ENA/SE that never change: @(*) would never fire.
  always @(*) if (!CLK) en = ENA | SE;
  initial #0 if (!CLK) en = ENA | SE;
  assign GCLK = CLK & en;
endmodule

module ICGx6p67DC_ASAP7_75t_R (GCLK, ENA, SE, CLK);
  output GCLK;
  input ENA, SE, CLK;
  reg en;
  // Latch transparent while CLK is low. The initial evaluation covers a CLK
  // that starts low with ENA/SE that never change: @(*) would never fire.
  always @(*) if (!CLK) en = ENA | SE;
  initial #0 if (!CLK) en = ENA | SE;
  assign GCLK = CLK & en;
endmodule

module ICGx8DC_ASAP7_75t_R (GCLK, ENA, SE, CLK);
  output GCLK;
  input ENA, SE, CLK;
  reg en;
  // Latch transparent while CLK is low. The initial evaluation covers a CLK
  // that starts low with ENA/SE that never change: @(*) would never fire.
  always @(*) if (!CLK) en = ENA | SE;
  initial #0 if (!CLK) en = ENA | SE;
  assign GCLK = CLK & en;
endmodule

module SDFHx1_ASAP7_75t_R (QN, D, SE, SI, CLK);
  output QN;
  input D, SE, SI, CLK;
  reg s;
  always @(posedge CLK) s <= ~(SE ? SI : D);
  assign QN = s;
endmodule

module SDFHx2_ASAP7_75t_R (QN, D, SE, SI, CLK);
  output QN;
  input D, SE, SI, CLK;
  reg s;
  always @(posedge CLK) s <= ~(SE ? SI : D);
  assign QN = s;
endmodule

module SDFHx3_ASAP7_75t_R (QN, D, SE, SI, CLK);
  output QN;
  input D, SE, SI, CLK;
  reg s;
  always @(posedge CLK) s <= ~(SE ? SI : D);
  assign QN = s;
endmodule

module SDFHx4_ASAP7_75t_R (QN, D, SE, SI, CLK);
  output QN;
  input D, SE, SI, CLK;
  reg s;
  always @(posedge CLK) s <= ~(SE ? SI : D);
  assign QN = s;
endmodule

module SDFLx1_ASAP7_75t_R (QN, D, SE, SI, CLK);
  output QN;
  input D, SE, SI, CLK;
  reg s;
  always @(negedge CLK) s <= ~(SE ? SI : D);
  assign QN = s;
endmodule

module SDFLx2_ASAP7_75t_R (QN, D, SE, SI, CLK);
  output QN;
  input D, SE, SI, CLK;
  reg s;
  always @(negedge CLK) s <= ~(SE ? SI : D);
  assign QN = s;
endmodule

module SDFLx3_ASAP7_75t_R (QN, D, SE, SI, CLK);
  output QN;
  input D, SE, SI, CLK;
  reg s;
  always @(negedge CLK) s <= ~(SE ? SI : D);
  assign QN = s;
endmodule

module SDFLx4_ASAP7_75t_R (QN, D, SE, SI, CLK);
  output QN;
  input D, SE, SI, CLK;
  reg s;
  always @(negedge CLK) s <= ~(SE ? SI : D);
  assign QN = s;
endmodule
