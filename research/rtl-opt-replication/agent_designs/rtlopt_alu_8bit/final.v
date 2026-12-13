// Optimized alu_8bit: a+b adder plus ONE shared subtractor for a-b / b-a
// (operands swapped by Oper[1]) instead of two separate subtractors.
module alu_8bit(
input [7:0] a, b,
input [2:0] Oper,
output reg [7:0] sum
    );
wire swap = Oper[1];
wire [7:0] p = swap ? b : a;
wire [7:0] q = swap ? a : b;
wire [7:0] d = p - q;
wire [7:0] s = a + b;
always @(*) begin
	case (Oper)
	3'b000:  sum = s;
	3'b001, 3'b010: sum = d;
	3'b011:  sum = a | b;
	3'b100:  sum = a & b;
	3'b101:  sum = a ^ b;
	3'b110:  sum = a ~^ b;
	default: sum = 8'b0;
	endcase
end
endmodule
