# Magic extraction of one GDS to SPICE, for LVS: devices and connections only.
# Reads GDS, TOP and OUT from the environment.
crashbackups disable
locking disable
drc off
gds read $::env(GDS)
load $::env(TOP) -dereference
select top cell
extract do local
extract no capacitance
extract no coupling
extract no resistance
extract no adjust
# Two separate pieces of one net must stay two nets: that is what an open is.
extract unique notopports
extract
ext2spice lvs
ext2spice -o $::env(OUT) $::env(TOP).ext
puts "SC_EXT|tech|[tech name]"
puts "SC_EXT|done"
quit -noprompt
