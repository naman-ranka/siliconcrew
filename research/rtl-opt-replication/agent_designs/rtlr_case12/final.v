module example(
    input [31:0] X, Y, Z, P, Q, R, S, T,
    output [31:0] output1, output2, output3, output4, output5, output6
);

// Area-optimized rewrite of the original block.
//  * Common subexpressions shared: X*Y (outputs 1,4,5), P+Z (1,2), Q-R (2,6).
//  * output5 simplified: (X*Y + P) - (R + P + X) == X*Y - R - X  (mod 2^32).
//  * All stand-alone adders/subtractors are written as ripple-carry chains
//    (mapped to FAx1 cells) instead of letting synthesis build Kogge-Stone
//    adders; multipliers are left to the synthesis tool.

// Ripple-carry adder: a + b + cin (mod 2^32).
function [31:0] radd;
    input [31:0] a;
    input [31:0] b;
    input        cin;
    integer i;
    reg c;
    begin
        c = cin;
        for (i = 0; i < 32; i = i + 1) begin
            radd[i] = a[i] ^ b[i] ^ c;
            c = (a[i] & b[i]) | (a[i] & c) | (b[i] & c);
        end
    end
endfunction

wire [31:0] xy  = X * Y;
wire [31:0] pz  = radd(P, Z, 1'b0);            // P + Z
wire [31:0] qr  = radd(Q, ~R, 1'b1);           // Q - R
wire [31:0] px  = radd(P, X, 1'b0);            // P + X
wire [31:0] xyq = radd(xy, Q, 1'b0);           // X*Y + Q
wire [31:0] xyp = radd(radd(X, Y, 1'b0), P, 1'b0);   // X + Y + P

assign output1 = radd(xy, pz, 1'b0);
assign output2 = pz * qr;
assign output3 = radd(radd(radd(X, Y, 1'b0), S, 1'b0), T, 1'b0);
assign output4 = xyq * px;
assign output5 = radd(radd(xy, ~R, 1'b1), ~X, 1'b1);   // X*Y - R - X
assign output6 = xyp * qr;
endmodule
