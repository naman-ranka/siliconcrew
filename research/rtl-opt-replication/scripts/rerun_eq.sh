#!/bin/bash
cd /home/user/research
# RTLRewriter: published + agent
python3 -c "
import json
for r in json.load(open('designs/rtlr/registry.json')):
  for v in r['variants'][1:]+['sc_agent']: print(r['case'],v)" | while read c v; do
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
# RTL-OPT refs + agent
python3 scripts/eq_rtlopt.py ref
python3 scripts/eq_rtlopt.py sc_agent
# fp
for v in rtlscout_v21 sc_agent_area sc_agent_delay; do d=designs/fpmul_$v; python3 scripts/equiv.py --gold designs/fpmul_base/fp_mul_e5f10.v --gate $d/fp_mul_e5f10.v --top fp_mul_e5f10 --out runs/eq2/fpmul_$v --timeout 1800 | sed "s/^/{\"design\":\"fpmul_$v\",\"result\":/; s/\$/}/" >> results/eq_fp.jsonl; done
for v in a1 a8 d1 d2 d3; do python3 scripts/equiv.py --gold designs/fpadd32_base/fp_add_e8f23.v --gate designs/fpadd32_sc_$v/fp_add_e8f23.v --top fp_add_e8f23 --out runs/eq2/fpadd_$v --timeout 1800 | sed "s/^/{\"design\":\"fpadd_$v\",\"result\":/; s/\$/}/" >> results/eq_fp.jsonl; done
echo ALLDONE
