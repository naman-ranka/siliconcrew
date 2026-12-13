#!/bin/bash
cd /home/user/research
for v in a1 a8 d1; do r=$(python3 scripts/equiv.py --gold designs/fpadd32_base/fp_add_e8f23.v --gate designs/fpadd32_sc_$v/fp_add_e8f23.v --top fp_add_e8f23 --out runs/eq2/fpadd_${v}_xf --x-free --timeout 1800 | tail -1); echo "{\"design\":\"fpadd_$v\",\"xfree\":true,\"result\":$r}" >> results/eq_fp_xfree.jsonl; done
for v in sc_agent_delay sc_agent_area; do r=$(python3 scripts/equiv.py --gold designs/fpmul_base/fp_mul_e5f10.v --gate designs/fpmul_$v/fp_mul_e5f10.v --top fp_mul_e5f10 --out runs/eq2/fpmul_${v}_xf --x-free --timeout 1800 | tail -1); echo "{\"design\":\"fpmul_$v\",\"xfree\":true,\"result\":$r}" >> results/eq_fp_xfree.jsonl; done
