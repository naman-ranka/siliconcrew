// 1-bit sum of nine 1-bit values == parity (XOR). The XOR is retimed in front
// of the first pipeline stage, so only 2 flops are needed instead of 10.
// Latency is unchanged (2 cycles from inputs to sum).
module example (input clk, in_a, in_b, in_c, in_d, in_e, in_f, in_g, in_h, in_i, output reg sum);
    reg p;
    always @(posedge clk) begin
        p   <= in_a ^ in_b ^ in_c ^ in_d ^ in_e ^ in_f ^ in_g ^ in_h ^ in_i;
        sum <= p;
    end
endmodule
