#!/bin/bash
cd /home/user/research
for c in case2 case12; do top=$(python3 -c "import json;print([r for r in json.load(open('designs/rtlr/registry.json')) if r['case']=='$c'][0]['top'])"); for v in rtlrewriter rtlscout_v rtlscout_s sc_agent; do grep -q "\"case\":\"$c\",\"variant\":\"$v\"" results/cosim_rtlr.jsonl && continue; t=$(ls designs/rtlr/$c/$v/design.* | head -1); r=$(python3 scripts/cosim_comb.py designs/rtlr/$c/base/design.v $t $top 200000 runs/cosim/rtlr_${c}_$v 2>&1 | tail -1); echo "{\"case\":\"$c\",\"variant\":\"$v\",\"cosim\":$r}" >> results/cosim_rtlr.jsonl; done; done
