// uart_rx -- 8N1 UART receiver.
// rx passes a 2-flop synchronizer. A falling edge in IDLE starts a frame; the
// start bit is re-checked near its midpoint (a shorter glitch returns to IDLE).
// Data and stop bits are sampled at their midpoints. The FSM returns to IDLE at
// the stop-bit midpoint so a start bit that immediately follows is caught.
`timescale 1ns/1ps
module uart_rx #(
    parameter CLKS_PER_BIT = 868          // must be >= 4
) (
    input  wire       clk,
    input  wire       rst_n,              // synchronous, active low
    input  wire       rx,
    output reg  [7:0] rx_data,
    output reg        rx_valid,
    input  wire       rx_ready,
    output reg        frame_err,
    output reg        overrun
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
    // The check at cnt == START_WAIT reads rx_s2, which is rx as it was two
    // clocks earlier; together with the edge-detect latency this puts the
    // start-bit sample about CLKS_PER_BIT/2 clocks after the real falling edge.
    localparam START_WAIT = CLKS_PER_BIT / 2 - 1;

    localparam S_IDLE  = 2'd0,
               S_START = 2'd1,
               S_DATA  = 2'd2,
               S_STOP  = 2'd3;

    reg          rx_s1, rx_s2, rx_s3;     // sync stages + previous value
    reg [1:0]    state;
    reg [CW-1:0] cnt;
    reg [2:0]    bit_idx;
    reg [7:0]    shreg;

    wire fall     = rx_s3 & ~rx_s2;
    localparam [CW-1:0] LAST = CLKS_PER_BIT - 1;
    localparam [CW-1:0] HALF = START_WAIT;
    wire last_clk = (cnt == LAST);

    always @(posedge clk) begin
        if (!rst_n) begin
            rx_s1     <= 1'b1;
            rx_s2     <= 1'b1;
            rx_s3     <= 1'b1;
            state     <= S_IDLE;
            cnt       <= {CW{1'b0}};
            bit_idx   <= 3'd0;
            shreg     <= 8'h00;
            rx_data   <= 8'h00;
            rx_valid  <= 1'b0;
            frame_err <= 1'b0;
            overrun   <= 1'b0;
        end else begin
            rx_s1     <= rx;
            rx_s2     <= rx_s1;
            rx_s3     <= rx_s2;
            frame_err <= 1'b0;
            overrun   <= 1'b0;
            if (rx_valid && rx_ready)
                rx_valid <= 1'b0;

            case (state)
                S_IDLE: begin
                    cnt <= {CW{1'b0}};
                    if (fall)
                        state <= S_START;
                end
                S_START: begin
                    if (cnt == HALF) begin
                        cnt <= {CW{1'b0}};
                        if (!rx_s2) begin
                            state   <= S_DATA;
                            bit_idx <= 3'd0;
                        end else begin
                            state <= S_IDLE;      // glitch, not a start bit
                        end
                    end else begin
                        cnt <= cnt + {{(CW-1){1'b0}}, 1'b1};
                    end
                end
                S_DATA: begin
                    if (last_clk) begin
                        cnt   <= {CW{1'b0}};
                        shreg <= {rx_s2, shreg[7:1]};   // LSB first
                        if (bit_idx == 3'd7)
                            state <= S_STOP;
                        else
                            bit_idx <= bit_idx + 3'd1;
                    end else begin
                        cnt <= cnt + {{(CW-1){1'b0}}, 1'b1};
                    end
                end
                S_STOP: begin
                    if (last_clk) begin
                        cnt   <= {CW{1'b0}};
                        state <= S_IDLE;
                        if (rx_s2) begin
                            rx_data  <= shreg;
                            rx_valid <= 1'b1;
                            overrun  <= rx_valid && !rx_ready;
                        end else begin
                            frame_err <= 1'b1;
                        end
                    end else begin
                        cnt <= cnt + {{(CW-1){1'b0}}, 1'b1};
                    end
                end
            endcase
        end
    end
endmodule
