// Optimized divider_16bit: non-restoring division with a 9-bit signed
// partial remainder (the original used a 16-bit one).
// For B != 0 the original computes exactly result = A / B, odd = A % B,
// with the partial remainder always in [-B, B), so 9 bits suffice.
// For B == 0 the original yields result = {15'h7fff, ~A[15]}, odd = A.
module divider_16bit (
    input wire [15:0] A,
    input wire [7:0] B,
    output wire [15:0] result,
    output wire [15:0] odd
);

reg [8:0]  R;
reg [9:0]  t;
reg [15:0] q;
reg [8:0]  rf;
integer i;

always @(*) begin
    R = 9'd0;
    for (i = 15; i >= 0; i = i - 1) begin
        t = {R, A[i]};
        if (R[8]) t = t + {2'b00, B};
        else      t = t - {2'b00, B};
        R = t[8:0];
        q[i] = ~R[8];
    end
    rf = R[8] ? R + {1'b0, B} : R;
end

wire bz = (B == 8'd0);
assign result = bz ? {15'h7fff, ~A[15]} : q;
assign odd    = bz ? A : {8'd0, rf[7:0]};

endmodule
