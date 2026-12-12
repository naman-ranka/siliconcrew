// Optimized mux_dead: x ? (a&b) : (a|b) == majority(a, b, ~x) per bit.
// No separate AND/OR datapaths + 8-bit mux; sel is unused (as in the original).
module mux_dead(
    input x,
    input sel,
    input [7:0] a,
    input [7:0] b,
    output [7:0] result
);
assign result = (a & b) | ({8{~x}} & (a | b));
endmodule
