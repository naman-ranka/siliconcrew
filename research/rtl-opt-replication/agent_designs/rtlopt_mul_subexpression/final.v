module mul_subexpression(
    input  [7:0]  multiplicand,
    input  [7:0]  multiplier,
    output [15:0] product
);
// Two 4-row carry-save arrays (rows 0-3, rows 4-7) built in parallel,
// merged with two more 3:2 levels, then one carry-propagate adder.
// Replaces the original chain of seven 16-bit carry-propagate adders.
wire [15:0] p0 = {8'b0, {8{multiplicand[0]}} & multiplier};
wire [15:0] p1 = {7'b0, {8{multiplicand[1]}} & multiplier, 1'b0};
wire [15:0] p2 = {6'b0, {8{multiplicand[2]}} & multiplier, 2'b0};
wire [15:0] p3 = {5'b0, {8{multiplicand[3]}} & multiplier, 3'b0};
wire [15:0] p4 = {4'b0, {8{multiplicand[4]}} & multiplier, 4'b0};
wire [15:0] p5 = {3'b0, {8{multiplicand[5]}} & multiplier, 5'b0};
wire [15:0] p6 = {2'b0, {8{multiplicand[6]}} & multiplier, 6'b0};
wire [15:0] p7 = {1'b0, {8{multiplicand[7]}} & multiplier, 7'b0};

// array A
wire [15:0] sa1 = p0 ^ p1 ^ p2;
wire [15:0] ca1 = ((p0 & p1) | (p0 & p2) | (p1 & p2)) << 1;
wire [15:0] sa2 = sa1 ^ ca1 ^ p3;
wire [15:0] ca2 = ((sa1 & ca1) | (sa1 & p3) | (ca1 & p3)) << 1;
// array B
wire [15:0] sb1 = p4 ^ p5 ^ p6;
wire [15:0] cb1 = ((p4 & p5) | (p4 & p6) | (p5 & p6)) << 1;
wire [15:0] sb2 = sb1 ^ cb1 ^ p7;
wire [15:0] cb2 = ((sb1 & cb1) | (sb1 & p7) | (cb1 & p7)) << 1;
// merge
wire [15:0] s3 = sa2 ^ ca2 ^ sb2;
wire [15:0] c3 = ((sa2 & ca2) | (sa2 & sb2) | (ca2 & sb2)) << 1;
wire [15:0] s4 = s3 ^ c3 ^ cb2;
wire [15:0] c4 = ((s3 & c3) | (s3 & cb2) | (c3 & cb2)) << 1;

assign product = s4 + c4;
endmodule
