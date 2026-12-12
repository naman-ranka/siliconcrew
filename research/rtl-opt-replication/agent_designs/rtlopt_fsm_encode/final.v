// Optimized fsm_encode.
// Observations:
//  * ADD then SUB cancel exactly (mod 2^8), so reg1 at STORE1 == data_in(LOAD1) << 1.
//    Only 7 bits of reg1 are needed and no adder/subtractor.
//  * One-hot 8-bit state replaced by a 3-bit binary counter (IDLE=0 .. STORE2=7).
//  * done is only ever 1 in the cycle after STORE2, so done <= (state == STORE2).
//  * reg1/reg2 reset values are never observable (always loaded before use),
//    so they use non-reset flops.
module fsm_encode (
    input clk,
    input rst_n,
    input start,
    input [7:0] data_in,
    output [7:0] data_out,
    output reg done
);

reg [2:0] st;
reg [6:0] r1;
reg [7:0] r2;
reg [7:0] out_reg;

wire s_load1  = (st == 3'd1);
wire s_load2  = (st == 3'd2);
wire s_store1 = (st == 3'd6);
wire s_store2 = (st == 3'd7);

always @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
        st      <= 3'd0;
        out_reg <= 8'b0;
        done    <= 1'b0;
    end else begin
        if (start || (st != 3'd0)) st <= st + 3'd1;
        done <= s_store2;
        if (s_store1)      out_reg <= {r1, 1'b0};
        else if (s_store2) out_reg <= r2;
    end
end

always @(posedge clk) begin
    if (s_load1) r1 <= data_in[6:0];
    if (s_load2) r2 <= data_in;
end

assign data_out = out_reg;

endmodule
