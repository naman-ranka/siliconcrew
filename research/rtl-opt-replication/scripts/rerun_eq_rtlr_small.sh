#!/bin/bash
cd /home/user/research
# RTLRewriter: published + agent
python3 -c "
import json
BIG=False
for r in json.load(open('designs/rtlr/registry.json')):
  for v in r['variants'][1:]+['sc_agent']:
    if (r['case'] in ('case2','case12')) == False: print(r['case'],v)" | while read c v; do
  [ -d designs/rtlr/$c/$v ] || continue
  top=$(python3 -c "import json;print([r for r in json.load(open('designs/rtlr/registry.json')) if r['case']=='$c'][0]['top'])")
  g=$(ls designs/rtlr/$c/base/design.*); t=$(ls designs/rtlr/$c/$v/design.* | head -1)
  extra="--warmup 4"; grep -q "input wire reset\|input  reset" $g && extra="--reset reset"
  r=$(python3 scripts/equiv.py --gold $g --gate $t --top $top --out runs/eq2/rtlr_${c}_$v --timeout 900 $extra 2>&1 | tail -1)
  echo "{\"case\":\"$c\",\"variant\":\"$v\",\"result\":$r}" >> results/eq_rtlr.jsonl
  if [ "$v" = rtlscout_s ] && { [ $c = case9 ] || [ $c = case10 ]; }; then
    r=$(python3 scripts/equiv.py --gold $g --gate $t --top $top --out runs/eq2/rtlr_${c}_${v}_initonly --timeout 900 --reset reset --reset-init-only 2>&1 | tail -1)
    echo "{\"case\":\"$c\",\"variant\":\"${v}_reset_init_only\",\"result\":$r}" >> results/eq_rtlr.jsonl
  fi
done
