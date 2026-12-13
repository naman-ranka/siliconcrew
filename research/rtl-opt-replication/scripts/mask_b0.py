"""Wrap a divider so both outputs are forced to 0 when B==0 (division by zero is
unspecified in RTL-OPT; this proves equivalence for every B!=0)."""
import re,sys
src,dst,top,aw,bw=sys.argv[1],sys.argv[2],sys.argv[3],int(sys.argv[4]),int(sys.argv[5])
t=open(src).read()
t=re.sub(r'\bmodule\s+'+top+r'\b','module '+top+'_core',t,count=1)
t+=f"""
module {top}(input wire [{aw-1}:0] A, input wire [{bw-1}:0] B, output wire [{aw-1}:0] result, output wire [{aw-1}:0] odd);
  wire [{aw-1}:0] r, o;
  {top}_core u(.A(A),.B(B),.result(r),.odd(o));
  assign result = (B=={bw}'d0) ? {aw}'d0 : r;
  assign odd    = (B=={bw}'d0) ? {aw}'d0 : o;
endmodule
"""
open(dst,"w").write(t)
