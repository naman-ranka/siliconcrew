// Two flops with three inverters between them, written directly in the
// tiny.lib cells: the reg-to-reg path is clk->Q 1.0 + 3 x 1.0 = 4.0 ns
// arrival, setup 0.5 ns, so the minimum period is 4.5 ns.
module chain (input clk, input d, output q);
  wire q0, n1, n2, n3;
  DFF r0 (.CK(clk), .D(d),  .Q(q0));
  INV i1 (.A(q0), .Y(n1));
  INV i2 (.A(n1), .Y(n2));
  INV i3 (.A(n2), .Y(n3));
  DFF r1 (.CK(clk), .D(n3), .Q(q));
endmodule
