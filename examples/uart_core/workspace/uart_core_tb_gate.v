// uart_core_tb_gate -- the uart_core_tb checks, run on the gate-level netlist.
// The netlist is synthesized at the shipping CLKS_PER_BIT = 868 (115200 baud
// at 100 MHz), so the bit timing here matches it. The baud sweep is skipped
// (it is a characterisation of the RTL, and costs minutes at gate level).
`define UART_TB_CPB  868
`define UART_TB_NAME uart_core_tb_gate
`define UART_TB_GATE
`include "uart_core_tb.v"
`undef UART_TB_CPB
`undef UART_TB_NAME
`undef UART_TB_GATE
