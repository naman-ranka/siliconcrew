#!/bin/bash
cd /home/user/research
# RTL-OPT refs + agent
python3 scripts/eq_rtlopt.py ref
python3 scripts/eq_rtlopt.py sc_agent
# fp
for v in rtlscout_v21 sc_agent_area sc_agent_delay; do d=designs/fpmul_$v; python3 scripts/equiv.py --gold designs/fpmul_base/fp_mul_e5f10.v --gate $d/fp_mul_e5f10.v --top fp_mul_e5f10 --out runs/eq2/fpmul_$v --timeout 1800 | sed "s/^/{\"design\":\"fpmul_$v\",\"result\":/; s/\$/}/" >> results/eq_fp.jsonl; done
for v in a1 a8 d1 d2 d3; do python3 scripts/equiv.py --gold designs/fpadd32_base/fp_add_e8f23.v --gate designs/fpadd32_sc_$v/fp_add_e8f23.v --top fp_add_e8f23 --out runs/eq2/fpadd_$v --timeout 1800 | sed "s/^/{\"design\":\"fpadd_$v\",\"result\":/; s/\$/}/" >> results/eq_fp.jsonl; done
echo ALLDONE
