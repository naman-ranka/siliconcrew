module example(
    input [31:0] x,
    output [31:0] y,
    output [31:0] z,
    output [31:0] w
);

// Constant multiplies rewritten as shift-add (mod 2^32):
//   13x = x + 4x + 8x, 25x = x + 8x + 16x, 63x = 64x - x
// Yosys maps each 3-term sum to one carry-save row + one carry-propagate adder.
assign y = x + (x << 2) + (x << 3);
assign z = x + (x << 3) + (x << 4);
assign w = (x << 6) - x;

endmodule
