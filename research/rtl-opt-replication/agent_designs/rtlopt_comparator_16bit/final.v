module comparator_16bit (
    input [15:0] A,
    input [15:0] B,
    output gt,
    output eq,
    output lt
);
    // Single shared log-depth (gt, eq) tree comparator; lt derived from gt/eq
    // instead of a separate A<B comparator.
    wire [15:0] g0 = A & ~B;
    wire [15:0] e0 = ~(A ^ B);
    wire [7:0] g1, e1;
    wire [3:0] g2, e2;
    wire [1:0] g3, e3;
    genvar i;
    generate
        for (i = 0; i < 8; i = i + 1) begin : l1
            assign g1[i] = g0[2*i+1] | (e0[2*i+1] & g0[2*i]);
            assign e1[i] = e0[2*i+1] & e0[2*i];
        end
        for (i = 0; i < 4; i = i + 1) begin : l2
            assign g2[i] = g1[2*i+1] | (e1[2*i+1] & g1[2*i]);
            assign e2[i] = e1[2*i+1] & e1[2*i];
        end
        for (i = 0; i < 2; i = i + 1) begin : l3
            assign g3[i] = g2[2*i+1] | (e2[2*i+1] & g2[2*i]);
            assign e3[i] = e2[2*i+1] & e2[2*i];
        end
    endgenerate
    assign gt = g3[1] | (e3[1] & g3[0]);
    assign eq = e3[1] & e3[0];
    assign lt = ~(gt | eq);
endmodule
