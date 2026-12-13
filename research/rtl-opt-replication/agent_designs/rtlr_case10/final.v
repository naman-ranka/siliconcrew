// Minimized FSM. The original 7-state machine (S0..S6) reduces to 4 equivalence classes:
//   E = {S0,S3} (out 1), F = {S1} (out 1), C = {S2,S4,S6} (out 0), D = {S5} (out 0)
//   E: x ? C : F     F: x ? D : E     C: x ? C : D     D: x ? E : C
// Encoding (s1,s0): E=00 (reset), F=01, C=10, D=11 ; output = ~s1
// Asynchronous active-high reset, as in the original.
module example (
    input wire clk,
    input wire reset,
    input wire x,
    output wire output_signal
);
    reg s1, s0;
    wire n1 = x ? ~(s1 & s0) : s1;
    wire n0 = x ? (s0 & ~s1) : ~s0;
    always @(posedge clk or posedge reset) begin
        if (reset) begin s1 <= 1'b0; s0 <= 1'b0; end
        else begin s1 <= n1; s0 <= n0; end
    end
    assign output_signal = ~s1;
endmodule
