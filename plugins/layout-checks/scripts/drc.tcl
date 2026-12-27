# Magic design rule check of one GDS. Reads GDS and TOP from the environment;
# every fact the caller needs is printed on a line starting with "SC_DRC|".
crashbackups disable
locking disable
drc off
gds readonly true
gds noduplicates true
gds read $::env(GDS)
load $::env(TOP)
select top cell
drc euclidean on
drc style drc(full)
puts "SC_DRC|tech|[tech name]"
puts "SC_DRC|style|[drc list style]"
drc check
drc catchup
set um [cif scale out]
set limit 20000
foreach {why boxes} [drc listall why] {
  puts "SC_DRC|rule|[llength $boxes]|$why"
  foreach b [lrange $boxes 0 [expr {$limit - 1}]] {
    puts "SC_DRC|box|[lmap v $b {format %.4f [expr {$v * $um}]}]"
  }
}
puts "SC_DRC|done"
quit -noprompt
