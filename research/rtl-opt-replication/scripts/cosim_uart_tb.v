module tb;
 reg clk=0, rst=1, we=0, re=0, rx=1; reg [1:0] address=0; reg [31:0] write_data=0;
 wire tx1, tx2; wire [7:0] rd1, rd2; integer i, bad=0, seed, rnd, tog=0; reg ptx=1;
 uart_top_design   g(.clk(clk),.rst(rst),.address(address),.write_data(write_data),.we(we),.tx(tx1),.rx(rx),.re(re),.read_data(rd1));
 uart_top_design_g h(.clk(clk),.rst(rst),.address(address),.write_data(write_data),.we(we),.tx(tx2),.rx(rx),.re(re),.read_data(rd2));
 initial begin
  if(!$value$plusargs("seed=%d",seed)) seed=1;
  for(i=0;i<400000;i=i+1) begin
   rnd=$random(seed);
   rst = (i<3) || (($random(seed)&16'hffff)==0);
   address=$random(seed); we=(($random(seed)&7)==0); re=$random(seed);
   rx = (($random(seed)&3)!=0) ? rx : ~rx;
   write_data = (($random(seed)&3)==0) ? $random(seed) : ($random(seed) & 32'hf);
   #1 clk=1; #1 clk=0; if(tx1!==ptx) tog=tog+1; ptx=tx1;
   if (i>3 && (tx1!==tx2 || rd1!==rd2)) begin bad=bad+1; if(bad<5) $display("cycle %0d tx %b/%b rd %h/%h",i,tx1,tx2,rd1,rd2); end
  end
  $display("mismatches %0d tx_toggles %0d", bad, tog); $finish;
 end
endmodule
