// Optimized drop-in replacement for `example`.
// The original's arithmetic branch is unreachable (x && !x), and `sel` is
// masked by (x | sel) under x==1, so result = x ? (a & b) : (a | b).
// Per bit this is the majority function maj(a, b, ~x).
module example(
    input x,
    input sel,
    input [7:0] a,
    input [7:0] b,
    output [7:0] result
);
  assign result = (a & b) | ({8{~x}} & (a | b));
endmodule
