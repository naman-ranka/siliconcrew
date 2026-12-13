"""Exhaustive equivalence of two 2x16-bit-input, 16-bit-output combinational modules (all 2^32 input pairs) with Verilator.
usage: exhaustive2x16.py gold.v gate.v TOP OUTDIR [--ports a,b,y]"""
import os, subprocess, sys, shutil, re, json, time
gold, gate, top, out = sys.argv[1:5]
pa, pb, py = (sys.argv[6].split(",") if len(sys.argv) > 6 else ["a", "b", "y"])
os.makedirs(out, exist_ok=True)
def rename(src, dst, new):
    t = open(src).read()
    t = re.sub(r"\bmodule\s+" + top + r"\b", "module " + new, t)
    open(dst, "w").write(t)
rename(gold, f"{out}/gold.v", "gold_m"); rename(gate, f"{out}/gate.v", "gate_m")
open(f"{out}/top.v", "w").write(f"""module exh_top(input [15:0] a, input [15:0] b, output [15:0] yg, output [15:0] yt);
gold_m g(.{pa}(a), .{pb}(b), .{py}(yg)); gate_m t(.{pa}(a), .{pb}(b), .{py}(yt)); endmodule
""")
open(f"{out}/main.cpp", "w").write(r"""
#include "Vexh_top.h"
#include <thread>
#include <atomic>
#include <cstdio>
#include <vector>
std::atomic<unsigned long long> bad(0); std::atomic<long long> first(-1);
void work(unsigned a0, unsigned a1){ Vexh_top m; unsigned long long nb=0;
 for(unsigned a=a0;a<a1;a++) for(unsigned b=0;b<65536;b++){ m.a=a; m.b=b; m.eval(); if(m.yg!=m.yt){ if(!nb) first=((long long)a<<16)|b; nb++; } }
 bad+=nb; }
int main(){ int T=std::thread::hardware_concurrency(); std::vector<std::thread> th; unsigned step=65536/T;
 for(int i=0;i<T;i++) th.emplace_back(work,i*step,i==T-1?65536:(i+1)*step); for(auto&t:th)t.join();
 printf("{\"mismatches\": %llu, \"first_mismatch\": %lld}\n",(unsigned long long)bad,(long long)first); return bad?1:0; }
""")
t = time.time()
subprocess.run(f"cd {out} && verilator --cc --exe -O3 --x-assign fast --x-initial fast -Wno-fatal -Wno-lint -Wno-style --top-module exh_top top.v gold.v gate.v main.cpp -CFLAGS '-O2' -LDFLAGS -pthread --build -j 4 > build.log 2>&1", shell=True, check=True)
p = subprocess.run(f"{out}/obj_dir/Vexh_top", capture_output=True, text=True)
r = json.loads(p.stdout); r.update(proof="combinational, exhaustive simulation of all 2^32 input pairs (complete)", seconds=round(time.time() - t, 1),
     verdict="equivalent" if r["mismatches"] == 0 else "not_equivalent")
print(json.dumps(r))
