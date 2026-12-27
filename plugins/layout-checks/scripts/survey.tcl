# Check every standard cell of a library alone and print each error box.
# Reads GDS (a glob) from the environment. Used by survey.py.
crashbackups disable
locking disable
drc off
gds readonly true
foreach g [glob $::env(GDS)] { gds read $g }
drc euclidean on
drc style drc(full)
set um [cif scale out]
foreach c [cellname list allcells] {
  if {![string match "*_sc_*__*" $c]} continue
  load $c
  select top cell
  drc check
  drc catchup
  foreach {why boxes} [drc listall why] {
    foreach b $boxes {
      puts "SC_SURVEY|box|$c|$why|[lmap v $b {format %.3f [expr {$v * $um}]}]"
    }
  }
}
puts "SC_SURVEY|done"
quit -noprompt
