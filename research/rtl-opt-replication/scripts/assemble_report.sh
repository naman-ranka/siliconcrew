#!/bin/bash
# Rebuild tables and REPORT.md, then copy everything into the siliconcrew repo folder.
cd /home/user/research
/home/user/venv/bin/python scripts/collect.py > /dev/null 2>&1
python3 scripts/make_tables.py > results/tables.md
python3 - <<'P'
h = open("REPORT_head.md").read(); t = open("results/tables.md").read()
open("REPORT.md", "w").write(h.replace("<!-- TABLES -->", "## Full results\n\n" + t.replace("\n## ", "\n### ")))
P
P=/home/user/siliconcrew/research/rtl-opt-replication
cp REPORT.md $P/README.md
cp scripts/*.py scripts/*.sh scripts/cosim_uart_tb.v $P/scripts/
cp results/*.jsonl results/*.json results/tables.md results/drrtl_paper_table.txt $P/results/; rm -f $P/results/eq_rtlr_old.jsonl
