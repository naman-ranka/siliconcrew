// Behavioral replacement for DFFASRHQNx1_ASAP7_75t_R.
// This avoids delayed/timing-check behavior that often leaves QN as X in Icarus.
//
// Async set wins: the vendor cell stores QN in altos_dff_sr_0 with s = ~RESETN
// and r = ~SETN, and that UDP's r row has priority, so RESETN = SETN = 0 gives
// QN = 0 (Q = 1). Both are level-sensitive: releasing SETN while RESETN is
// still low lets the reset take over (checked against the vendor netlist in
// tests/test_asap7_seq_compat_models.py).
module DFFASRHQNx1_ASAP7_75t_R (
    output QN,
    input D,
    input RESETN,
    input SETN,
    input CLK
);
  reg q;
  always @(posedge CLK or negedge RESETN or negedge SETN) begin
    if (!SETN) q <= 1'b1;
    else if (!RESETN) q <= 1'b0;
    else q <= D;
  end
  always @(posedge SETN) if (!RESETN) q <= 1'b0;
  assign QN = ~q;
endmodule
