# OpenROAD: the final netlist with its power and ground pins connected.
read_db $::env(ODB)
write_verilog -include_pwr_gnd $::env(OUT)
puts "SC_NETLIST|done"
exit
