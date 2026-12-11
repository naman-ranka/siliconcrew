// State = {g, c[2:0]} where c is the Gray code of the hot output position.
// Output is a pure 3->8 decode of c; most transitions flip only one bit of c.
module gray (
    input wire clk,
    input wire rst_n,
    input wire [3:0] cmd,
    output reg [7:0] out
);
reg       g;
reg [2:0] c;
reg       ng;
reg [2:0] nc;
// Gray codes of positions 0..7: 000 001 011 010 110 111 101 100
always @(*) begin
    case (c)
        3'b000: out = 8'h01;
        3'b001: out = 8'h02;
        3'b011: out = 8'h04;
        3'b010: out = 8'h08;
        3'b110: out = 8'h10;
        3'b111: out = 8'h20;
        3'b101: out = 8'h40;
        default: out = 8'h80; // 100
    endcase
end

always @(*) begin
    case ({g, c})
        4'b0_000: {ng, nc} = cmd[0] ? 4'b0_001 : 4'b1_001;
        4'b0_001: {ng, nc} = (cmd[1] & cmd[0]) ? 4'b0_011 : 4'b0_000;
        4'b0_011: {ng, nc} = 4'b0_010;
        4'b0_010: {ng, nc} = cmd[2] ? 4'b0_110 : 4'b0_001;
        4'b0_110: {ng, nc} = cmd[3] ? 4'b0_111 : 4'b1_111;
        4'b0_111: {ng, nc} = 4'b0_101;
        4'b0_101: {ng, nc} = (|cmd) ? 4'b0_100 : 4'b0_110;
        4'b0_100: {ng, nc} = 4'b0_000;
        4'b1_001: {ng, nc} = (~cmd[3] & cmd[2]) ? 4'b1_011 : 4'b1_000;
        4'b1_011: {ng, nc} = 4'b1_010;
        4'b1_010: {ng, nc} = cmd[1] ? 4'b1_110 : 4'b1_011;
        4'b1_110: {ng, nc} = 4'b1_111;
        4'b1_111: {ng, nc} = (cmd[0] ^ cmd[1]) ? 4'b1_101 : 4'b1_100;
        4'b1_101: {ng, nc} = 4'b0_000;
        4'b1_100: {ng, nc} = 4'b1_000;
        default:  {ng, nc} = 4'b0_000; // 1_000
    endcase
end

always @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
        g <= 1'b0;
        c <= 3'b000;
    end else begin
        g <= ng;
        c <= nc;
    end
end
endmodule
