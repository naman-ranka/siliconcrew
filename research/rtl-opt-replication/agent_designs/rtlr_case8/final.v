// inefficient_multiplier -- area-optimized drop-in replacement.
// Select the operand pair first (one 8x8 multiplier instead of the original's
// redundant 32-bit datapath), then build the 8x8 product as an explicit
// carry-save array (7 rows of 3:2 compressors, which Yosys maps to FAx1/HAxp5)
// and resolve the final sum/carry pair with a single '+' (fast CPA).
// The low 16 bits of the full 8x8 product are exactly the original output.
module inefficient_multiplier(
    input [7:0] multiplicandA,
    input [7:0] multiplierB,
    input [7:0] multiplicandC,
    input [7:0] multiplierD,
    input sel,
    output [15:0] product
);
wire [7:0] a = sel ? multiplicandA : multiplicandC;
wire [7:0] b = sel ? multiplierB : multiplierD;
reg [15:0] s, c, p, t;
integer i;
always @(*) begin
    s = {8'b0, a & {8{b[0]}}};
    c = 16'b0;
    for (i = 1; i < 8; i = i + 1) begin
        p = ({8'b0, a & {8{b[i]}}}) << i;
        t = s ^ c ^ p;
        c = ((s & c) | (s & p) | (c & p)) << 1;
        s = t;
    end
end
assign product = s + c;
endmodule
