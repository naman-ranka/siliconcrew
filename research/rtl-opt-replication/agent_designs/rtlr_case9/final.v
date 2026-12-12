// Area-optimized drop-in replacement for `example`.
// The original 6-state FSM minimizes to 4 states:
//   P = {S0,S4}  (out=1)   Q = S2 (out=1)   R = S1 (out=0)   T = {S3,S5} (out=0)
// Encoded one-hot with 3 flops (Q,R,T); P is implicit (no flop set), so the
// reset state P is "all flops cleared" (async reset, same as the original).
module example(
    input wire clk,
    input wire reset,
    input wire [1:0] input_signal,
    output wire output_signal
);
    reg Q, R, T;
    wire RT = R | T;
    wire P  = ~(Q | RT);
    wire x1 = input_signal[1];
    wire x0 = input_signal[0];
    wire i00 = ~x1 & ~x0;
    wire i01 = ~x1 &  x0;
    wire i10 =  x1 & ~x0;
    wire i11 =  x1 &  x0;

    assign output_signal = ~RT;   // out = 1 in P or Q

    always @(posedge clk or posedge reset) begin
        if (reset) begin
            Q <= 1'b0; R <= 1'b0; T <= 1'b0;
        end else begin
            Q <= ~RT & i10;                                       // P,Q --10--> Q
            R <= ((Q | T) & i00) | (P & i01) | (R & i10);         // -> R
            T <= ((P | T) & i11) | (Q & i01) | (R & x0);          // -> T
        end
    end
endmodule
