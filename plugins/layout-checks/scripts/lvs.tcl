# Netgen: the extracted layout against the final netlist, down to transistors.
# The cells' own transistors come from the library SPICE, read into the netlist side.
set layout [readnet spice $::env(LAYOUT)]
set netlist [readnet verilog $::env(NETLIST)]
readnet spice $::env(LIBRARY) $netlist
lvs [list $layout $::env(TOP)] [list $netlist $::env(TOP)] $::env(SETUP) $::env(REPORT) -json
puts "SC_LVS|done"
quit
