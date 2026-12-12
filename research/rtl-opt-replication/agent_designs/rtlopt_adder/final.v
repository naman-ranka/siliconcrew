module adder #(parameter N = 32) (
    input [N-1:0] DATA_1,
    input [N-1:0] DATA_2,
    input SEL_0,
    input SEL_1,
    input clk,
    output reg [N-1:0] reg_0
);
    // SEL_1          -> DATA_2      = 0      + DATA_2
    // !SEL_1 & SEL_0 -> D1 + D2     = DATA_1 + DATA_2
    // neither        -> DATA_1      = DATA_1 + 0
    // One adder with AND-gated operands, no output muxes.
    wire [N-1:0] a = DATA_1 & {N{~SEL_1}};
    wire [N-1:0] b = DATA_2 & {N{SEL_1 | SEL_0}};

    always @(posedge clk) begin
        reg_0 <= a + b;
    end
endmodule
