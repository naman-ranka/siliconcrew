module example(
    input [31:0] x,
    output [31:0] y,
    output [31:0] z,
    output [31:0] w
);

// Shared shift-add: 9x = x + 8x ; 81x = 9x + 72x ; 23x = 32x - 9x
assign y = x + {x[28:0], 3'b000};
assign w = y + {y[28:0], 3'b000};
assign z = {x[26:0], 5'b00000} - y;

endmodule
