// uart_tx -- 8N1 UART transmitter.
// Frame: start(0), d[0]..d[7] LSB first, stop(1); each bit CLKS_PER_BIT clocks.
// tx_ready is also high in the last clock of the stop bit, so a held tx_valid
// gives zero-gap back-to-back frames.
`timescale 1ns/1ps
module uart_tx #(
    parameter CLKS_PER_BIT = 868          // 100 MHz / 868 = 115200 baud
) (
    input  wire       clk,
    input  wire       rst_n,              // synchronous, active low
    input  wire [7:0] tx_data,
    input  wire       tx_valid,
    output wire       tx_ready,
    output wire       tx
);
    function integer clog2;
        input integer value;
        integer v;
        begin
            v = value - 1;
            for (clog2 = 0; v > 0; clog2 = clog2 + 1)
                v = v >> 1;
        end
    endfunction

    localparam CW = (clog2(CLKS_PER_BIT) < 1) ? 1 : clog2(CLKS_PER_BIT);

    reg [9:0]    shreg;      // shreg[0] drives the line
    reg [3:0]    bit_idx;    // 0 = start bit ... 9 = stop bit
    reg [CW-1:0] cnt;
    reg          busy;

    localparam [CW-1:0] LAST = CLKS_PER_BIT - 1;
    wire last_clk  = (cnt == LAST);
    wire frame_end = busy && last_clk && (bit_idx == 4'd9);

    assign tx_ready = !busy || frame_end;
    assign tx       = shreg[0];

    always @(posedge clk) begin
        if (!rst_n) begin
            busy    <= 1'b0;
            shreg   <= 10'h3FF;
            bit_idx <= 4'd0;
            cnt     <= {CW{1'b0}};
        end else if (tx_valid && tx_ready) begin
            busy    <= 1'b1;
            shreg   <= {1'b1, tx_data, 1'b0};
            bit_idx <= 4'd0;
            cnt     <= {CW{1'b0}};
        end else if (busy) begin
            if (last_clk) begin
                cnt <= {CW{1'b0}};
                if (bit_idx == 4'd9) begin
                    busy  <= 1'b0;
                    shreg <= 10'h3FF;
                end else begin
                    bit_idx <= bit_idx + 4'd1;
                    shreg   <= {1'b1, shreg[9:1]};
                end
            end else begin
                cnt <= cnt + {{(CW-1){1'b0}}, 1'b1};
            end
        end
    end
endmodule
