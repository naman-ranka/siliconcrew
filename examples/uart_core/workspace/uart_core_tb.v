// uart_core_tb -- self-checking testbench for uart_core (CLKS_PER_BIT = 16).
//
// Independent of the RTL: the TX side is checked by a behavioural line decoder
// that times bits from its own clock-free real-time model, and the RX side is
// driven by a behavioural line driver with a programmable bit period (so baud
// mismatch is real, asynchronous to clk). Expected bytes come from the
// stimulus, never from the DUT. Every checked output is X-guarded.
// Emits "TEST PASSED" only when every check passed AND every coverage bin hit.
`timescale 1ns/1ps
// Defaults: RTL run at CLKS_PER_BIT = 16 so simulation is fast.
// uart_core_tb_gate.v re-includes this file to run the SAME checks against
// the synthesized gate netlist, which is built at the shipping value 868.
`ifndef UART_TB_CPB
`define UART_TB_CPB 16
`endif
`ifndef UART_TB_NAME
`define UART_TB_NAME uart_core_tb
`endif
module `UART_TB_NAME;
    localparam integer CPB    = `UART_TB_CPB;
    localparam real    CLK_NS = 10.0;
    localparam real    BIT_NS = CPB * CLK_NS;      // nominal bit time

    reg        clk = 1'b0;
    reg        rst_n = 1'b0;
    reg  [7:0] tx_data = 8'h00;
    reg        tx_valid = 1'b0;
    reg        rx = 1'b1;
    reg        rx_ready = 1'b1;
    wire       tx_ready, tx, rx_valid, frame_err, overrun;
    wire [7:0] rx_data;

    always #(CLK_NS/2) clk = ~clk;

`ifdef UART_TB_GATE
    uart_core dut (                          // netlist: parameter already bound
`else
    uart_core #(.CLKS_PER_BIT(CPB)) dut (
`endif
        .clk(clk), .rst_n(rst_n),
        .tx_data(tx_data), .tx_valid(tx_valid), .tx_ready(tx_ready), .tx(tx),
        .rx(rx), .rx_data(rx_data), .rx_valid(rx_valid), .rx_ready(rx_ready),
        .frame_err(frame_err), .overrun(overrun)
    );

    integer errors = 0;
    integer i, k;

    // ---------------- functional coverage bins ----------------
    localparam NBINS = 12;
    integer cov [0:NBINS-1];
    localparam C_RESET_VALUES = 0,  C_TX_B2B = 1,     C_RX_B2B = 2,
               C_RX_FAST      = 3,  C_RX_SLOW = 4,    C_FRAME_ERR = 5,
               C_GLITCH       = 6,  C_OVERRUN = 7,    C_RST_MID_TX = 8,
               C_RST_MID_RX   = 9,  C_FULL_DUPLEX = 10, C_EXTREMES = 11;
    initial for (i = 0; i < NBINS; i = i + 1) cov[i] = 0;

    // ---------------- X guard on every output, every cycle ----------------
    always @(negedge clk) if (rst_n) begin
        if ((^{tx_ready, tx, rx_valid, frame_err, overrun}) === 1'bx ||
            (rx_valid === 1'b1 && (^rx_data) === 1'bx)) begin
            $display("[%0t] ERROR: X/Z on a DUT output", $time);
            errors = errors + 1;
        end
    end

    // =====================================================================
    // TX side: scoreboard + independent line decoder
    // =====================================================================
    reg  [7:0] tx_exp [0:1023];
    integer    tx_wr = 0, tx_rd = 0;
    reg        mon_en = 1'b1;
    reg        chk_gap = 1'b0;
    realtime   last_start = -1.0;

    // Hold tx_valid high for n bytes; a new byte is presented the cycle after
    // each accept, so with a ready transmitter there is no idle cycle.
    task tx_burst(input integer n);
        integer sent;
        begin
            sent = 0;
            @(negedge clk);
            tx_data  = $random;
            tx_valid = 1'b1;
            while (sent < n) begin
                if (tx_ready === 1'b1) begin
                    tx_exp[tx_wr % 1024] = tx_data;
                    tx_wr = tx_wr + 1;
                    @(posedge clk); #1;
                    sent = sent + 1;
                    if (sent < n) tx_data = $random;
                    else          tx_valid = 1'b0;
                end
                @(negedge clk);
            end
        end
    endtask

    // Behavioural decoder: start-bit edge, then sample at mid-bit using real
    // time only. Checks stop bit, data, and start-to-start spacing in bursts.
    reg [7:0] mon_byte = 8'h00;   // TB-only shift byte; init so the X scan sees only DUT X
    realtime  t_start;
    initial forever begin
        @(negedge tx);
        if (rst_n && mon_en) begin
            t_start = $realtime;
            #(BIT_NS / 2.0);
            if (tx !== 1'b0) begin
                $display("[%0t] ERROR: TX start bit not low at midpoint", $time);
                errors = errors + 1;
            end
            for (k = 0; k < 8; k = k + 1) begin
                #(BIT_NS);
                if (tx !== 1'b0 && tx !== 1'b1) begin
                    $display("[%0t] ERROR: TX data bit is X", $time);
                    errors = errors + 1;
                end
                mon_byte[k] = tx;
            end
            #(BIT_NS);
            if (tx !== 1'b1) begin
                $display("[%0t] ERROR: TX stop bit not high", $time);
                errors = errors + 1;
            end
            if (tx_rd >= tx_wr) begin
                $display("[%0t] ERROR: TX sent unexpected frame %02h", $time, mon_byte);
                errors = errors + 1;
            end else begin
                if (mon_byte !== tx_exp[tx_rd % 1024]) begin
                    $display("[%0t] ERROR: TX frame %0d: line carried %02h, expected %02h",
                             $time, tx_rd, mon_byte, tx_exp[tx_rd % 1024]);
                    errors = errors + 1;
                end
                tx_rd = tx_rd + 1;
            end
            if (chk_gap && last_start >= 0.0) begin
                if (t_start - last_start > 10.0 * BIT_NS + 0.01 ||
                    t_start - last_start < 10.0 * BIT_NS - 0.01) begin
                    $display("[%0t] ERROR: TX frames not back-to-back (start spacing %0.2f ns)",
                             $time, t_start - last_start);
                    errors = errors + 1;
                end else
                    cov[C_TX_B2B] = cov[C_TX_B2B] + 1;
            end
            last_start = t_start;
        end
    end

    // =====================================================================
    // RX side: independent line driver + scoreboard
    // =====================================================================
    reg  [7:0] rx_exp [0:1023];
    integer    rx_wr = 0, rx_rd = 0;
    integer    n_frame_err = 0, n_overrun = 0;
    integer    sweep_mode = 0, sweep_err = 0;

    // One 8N1 frame at an arbitrary bit period. Called back-to-back it leaves
    // no idle time between the stop bit and the next start bit.
    task send_frame(input [7:0] b, input stop_bit, input expect_byte, input real bit_ns);
        integer j;
        begin
            if (expect_byte) begin
                rx_exp[rx_wr % 1024] = b;
                rx_wr = rx_wr + 1;
            end
            rx = 1'b0;                 #(bit_ns);
            for (j = 0; j < 8; j = j + 1) begin
                rx = b[j];             #(bit_ns);
            end
            rx = stop_bit;             #(bit_ns);
        end
    endtask

    task rx_idle(input real ns);
        begin rx = 1'b1; #(ns); end
    endtask

    always @(posedge clk) if (rst_n) begin
        if (frame_err === 1'b1) n_frame_err = n_frame_err + 1;
        if (overrun   === 1'b1) n_overrun   = n_overrun + 1;
        if (rx_valid === 1'b1 && rx_ready === 1'b1) begin
            if (rx_rd >= rx_wr || rx_data !== rx_exp[rx_rd % 1024]) begin
                if (sweep_mode) sweep_err = sweep_err + 1;
                else begin
                    $display("[%0t] ERROR: RX byte %0d: got %02h, expected %02h",
                             $time, rx_rd, rx_data,
                             (rx_rd < rx_wr) ? rx_exp[rx_rd % 1024] : 8'hxx);
                    errors = errors + 1;
                end
            end
            rx_rd = rx_rd + 1;
        end
    end

    task expect_rx_drained(input [8*24-1:0] what);
        begin
            repeat (2 * CPB) @(posedge clk);
            if (rx_rd !== rx_wr) begin
                $display("[%0t] ERROR: %0s: %0d bytes expected, %0d received",
                         $time, what, rx_wr, rx_rd);
                errors = errors + 1;
                rx_rd = rx_wr;
            end
        end
    endtask

    task wait_tx_drained;
        begin
            while (tx_rd < tx_wr) @(posedge clk);
            repeat (CPB) @(posedge clk);
        end
    endtask

    // =====================================================================
    // Test sequence
    // =====================================================================
    integer   fe0, ov0, rx0, p;
    real      ppm;

    initial begin
`ifdef UART_TB_GATE
        $dumpfile("uart_core_tb_gate.vcd");
`else
        $dumpfile("uart_core_tb.vcd");
`endif
        $dumpvars(0, `UART_TB_NAME);

        // ---- T1: reset values ----
        repeat (4) @(posedge clk);
        #1;
        if (tx !== 1'b1 || tx_ready !== 1'b1 || rx_valid !== 1'b0 ||
            frame_err !== 1'b0 || overrun !== 1'b0) begin
            $display("ERROR: reset values wrong: tx=%b tx_ready=%b rx_valid=%b", tx, tx_ready, rx_valid);
            errors = errors + 1;
        end else cov[C_RESET_VALUES] = 1;
        @(negedge clk) rst_n = 1'b1;
        #3.3;                                   // RX line is asynchronous to clk

        // ---- T2: TX single byte, then zero-gap burst ----
        tx_burst(1);
        wait_tx_drained;
        chk_gap = 1'b1; last_start = -1.0;
        tx_burst(32);
        wait_tx_drained;
        chk_gap = 1'b0;
        $display("T2 TX: %0d frames decoded off the line, %0d back-to-back spacings checked",
                 tx_rd, cov[C_TX_B2B]);

        // ---- T3: RX extremes + zero-gap burst, full duplex with a TX burst ----
        rx0 = rx_rd;
        fork
            begin
                send_frame(8'h00, 1, 1, BIT_NS);
                send_frame(8'hFF, 1, 1, BIT_NS);
                send_frame(8'h55, 1, 1, BIT_NS);
                send_frame(8'hAA, 1, 1, BIT_NS);
                send_frame(8'h01, 1, 1, BIT_NS);
                send_frame(8'h80, 1, 1, BIT_NS);
                for (i = 0; i < 32; i = i + 1) send_frame($random, 1, 1, BIT_NS);
                rx_idle(2 * BIT_NS);
            end
            begin
                chk_gap = 1'b1; last_start = -1.0;
                tx_burst(32);
                wait_tx_drained;
                chk_gap = 1'b0;
            end
        join
        expect_rx_drained("T3 RX burst");
        if (rx_rd - rx0 == 38) begin
            cov[C_RX_B2B] = 1; cov[C_EXTREMES] = 1; cov[C_FULL_DUPLEX] = 1;
        end
        $display("T3 RX: %0d zero-gap frames received while TX ran a 32-frame burst", rx_rd - rx0);

        // ---- T4: baud mismatch, +/-3%% (spec minimum), zero gap ----
        rx0 = rx_rd;
        for (i = 0; i < 32; i = i + 1) send_frame($random, 1, 1, BIT_NS * 0.97);
        rx_idle(2 * BIT_NS);
        expect_rx_drained("T4 RX fast 3%");
        if (rx_rd - rx0 == 32) cov[C_RX_FAST] = 1;
        rx0 = rx_rd;
        for (i = 0; i < 32; i = i + 1) send_frame($random, 1, 1, BIT_NS * 1.03);
        rx_idle(2 * BIT_NS);
        expect_rx_drained("T4 RX slow 3%");
        if (rx_rd - rx0 == 32) cov[C_RX_SLOW] = 1;
        $display("T4 RX: 32 frames at -3%% and 32 at +3%% bit period, zero gap");

        // ---- T5: framing error, then recovery ----
        fe0 = n_frame_err; rx0 = rx_rd;
        send_frame(8'h3C, 0, 0, BIT_NS);       // stop bit low
        rx_idle(2 * BIT_NS);
        if (n_frame_err - fe0 !== 1 || rx_rd !== rx0) begin
            $display("ERROR: T5 bad stop bit: %0d frame_err pulses, %0d bytes", n_frame_err - fe0, rx_rd - rx0);
            errors = errors + 1;
        end else cov[C_FRAME_ERR] = 1;
        send_frame(8'h5A, 1, 1, BIT_NS);
        rx_idle(2 * BIT_NS);
        expect_rx_drained("T5 recovery");

        // ---- T6: glitch shorter than half a bit is not a start bit ----
        fe0 = n_frame_err; rx0 = rx_rd;
        rx = 1'b0; #(3 * CLK_NS); rx = 1'b1;
        rx_idle(12 * BIT_NS);
        if (rx_rd !== rx0 || n_frame_err !== fe0 || rx_valid !== 1'b0) begin
            $display("ERROR: T6 glitch produced a frame");
            errors = errors + 1;
        end else cov[C_GLITCH] = 1;

        // ---- T7: overrun: consumer stalls, second byte overwrites ----
        ov0 = n_overrun;
        rx_ready = 1'b0;
        send_frame(8'h11, 1, 0, BIT_NS);       // will be overwritten
        send_frame(8'h22, 1, 1, BIT_NS);
        rx_idle(2 * BIT_NS);
        if (n_overrun - ov0 !== 1 || rx_valid !== 1'b1 || rx_data !== 8'h22) begin
            $display("ERROR: T7 overrun: pulses=%0d rx_valid=%b rx_data=%02h", n_overrun - ov0, rx_valid, rx_data);
            errors = errors + 1;
        end else cov[C_OVERRUN] = 1;
        @(negedge clk) rx_ready = 1'b1;
        expect_rx_drained("T7 overrun drain");

        // ---- T8: reset in the middle of a TX frame ----
        mon_en = 1'b0;
        @(negedge clk); tx_data = 8'h00; tx_valid = 1'b1;
        @(negedge clk); tx_valid = 1'b0;
        repeat (4 * CPB) @(negedge clk);       // inside data bits, line low
        rst_n = 1'b0;
        @(posedge clk); #1;
        if (tx !== 1'b1 || tx_ready !== 1'b1) begin
            $display("ERROR: T8 TX did not abort within one clock of reset (tx=%b)", tx);
            errors = errors + 1;
        end else cov[C_RST_MID_TX] = 1;
        @(negedge clk) rst_n = 1'b1;
        repeat (2 * CPB) @(negedge clk);
        mon_en = 1'b1;
        tx_burst(2);                            // transmitter still works
        wait_tx_drained;

        // ---- T9: reset in the middle of an RX frame ----
        fe0 = n_frame_err; rx0 = rx_rd;
        fork
            send_frame(8'hFF, 1, 0, BIT_NS);
            begin
                #(4.3 * BIT_NS);
                @(negedge clk) rst_n = 1'b0;
                @(negedge clk) rst_n = 1'b1;
            end
        join
        rx_idle(2 * BIT_NS);
        if (rx_rd !== rx0 || n_frame_err !== fe0) begin
            $display("ERROR: T9 aborted RX frame still produced output");
            errors = errors + 1;
        end
        send_frame(8'hC3, 1, 1, BIT_NS);
        rx_idle(2 * BIT_NS);
        expect_rx_drained("T9 RX after reset");
        if (rx_rd == rx0 + 1) cov[C_RST_MID_RX] = 1;

`ifndef UART_TB_GATE
        // ---- Characterisation: RX baud-tolerance sweep (not pass/fail) ----
        $display("SWEEP bit-period error vs. 16 zero-gap random frames:");
        sweep_mode = 1;
        for (p = -8; p <= 8; p = p + 1) begin
            ppm = p;
            sweep_err = 0; rx0 = rx_rd;
            for (i = 0; i < 16; i = i + 1) send_frame($random, 1, 1, BIT_NS * (1.0 + ppm / 100.0));
            rx_idle(3 * BIT_NS);
            repeat (2 * CPB) @(posedge clk);
            $display("SWEEP %0d%%: %0d/16 frames correct", p,
                     (rx_rd - rx0) - sweep_err);
            rx_rd = rx_wr;
        end
        sweep_mode = 0;
`endif

        // ---- verdict ----
        for (i = 0; i < NBINS; i = i + 1)
            if (cov[i] == 0) begin
                $display("ERROR: coverage bin %0d never hit", i);
                errors = errors + 1;
            end
        $display("SUMMARY: tx_frames=%0d rx_frames=%0d frame_err=%0d overrun=%0d errors=%0d",
                 tx_rd, rx_rd, n_frame_err, n_overrun, errors);
        if (errors == 0) $display("TEST PASSED");
        else             $display("TEST FAILED with %0d error(s)", errors);
        $finish;
    end

    initial begin
        #(20_000_000.0 * CPB / 16.0);
        $display("TEST FAILED: watchdog timeout");
        $finish;
    end
endmodule
