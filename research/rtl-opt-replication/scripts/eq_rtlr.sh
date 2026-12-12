#!/bin/bash
# usage: eq_rtlr.sh case variant  -> appends to results/eq_rtlr.jsonl
c=$1; v=$2; D=/home/user/research/designs/rtlr
top=$(python3 -c "import json;print([r for r in json.load(open('$D/registry.json')) if r['case']=='$c'][0]['top'])")
g=$(ls $D/$c/base/design.*); t=$(ls $D/$c/$v/design.*)
extra=""; grep -q "input wire reset\|input  reset" $g && extra="--reset reset --reset-active 1"
r=$(python3 /home/user/research/scripts/equiv.py --gold $g --gate $t --top $top --out /home/user/research/runs/eq/rtlr_${c}_$v --timeout ${EQ_TIMEOUT:-900} $extra 2>&1 | tail -1)
echo "{\"case\":\"$c\",\"variant\":\"$v\",\"result\":$r}" >> /home/user/research/results/eq_rtlr.jsonl
echo "$c $v $r"
