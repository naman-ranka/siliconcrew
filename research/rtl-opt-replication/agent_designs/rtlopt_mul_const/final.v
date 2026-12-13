module mul_const
#(  parameter       BW = 8)
(
    input [BW-1:0] a,
    input [BW-1:0] b,
    input [BW-1:0] c,
    output [BW-1:0] s1,
    output [BW-1:0] s2,
    output [BW-1:0] s3
);
    // a*4 : pure wiring
    assign s1 = {a[5:0], 2'b00};

    // b*5 = b + (b<<2) mod 256: low 2 bits pass, s2[7:2] = b[7:2] + b[5:0]
    // explicit ripple-carry so synthesis does not build a wider/faster adder
    wire [6:0] k2;
    assign k2[0] = 1'b0;
    genvar i;
    generate
        for (i = 0; i < 6; i = i + 1) begin : g2
            wire x = b[i+2];
            wire y = b[i];
            assign s2[i+2] = x ^ y ^ k2[i];
            assign k2[i+1] = (x & y) | (k2[i] & (x ^ y));
        end
    endgenerate
    assign s2[1:0] = b[1:0];

    // c*9 = c + (c<<3) mod 256: low 3 bits pass, s3[7:3] = c[7:3] + c[4:0]
    wire [5:0] k3;
    assign k3[0] = 1'b0;
    generate
        for (i = 0; i < 5; i = i + 1) begin : g3
            wire x = c[i+3];
            wire y = c[i];
            assign s3[i+3] = x ^ y ^ k3[i];
            assign k3[i+1] = (x & y) | (k3[i] & (x ^ y));
        end
    endgenerate
    assign s3[2:0] = c[2:0];
endmodule
