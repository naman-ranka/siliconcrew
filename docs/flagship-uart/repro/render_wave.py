"""Render a digital timing diagram from a SiliconCrew sim VCD."""
import sys, re
import matplotlib; matplotlib.use("Agg")
import matplotlib.pyplot as plt

vcd, out, t0, t1 = sys.argv[1], sys.argv[2], float(sys.argv[3]), float(sys.argv[4])  # ns
WANT = [("uart_core_tb", "tx_valid"), ("uart_core_tb", "tx_ready"), ("uart_core_tb", "tx"),
        ("uart_core_tb", "rx"), ("u_rx", "state"), ("uart_core_tb", "rx_valid"),
        ("uart_core_tb", "rx_data")]
ids, scope, data, width = {}, [], {}, {}
t = 0
with open(vcd) as f:
    for line in f:
        s = line.split()
        if not s: continue
        if s[0] == "$scope": scope.append(s[2])
        elif s[0] == "$upscope": scope.pop()
        elif s[0] == "$var":
            key = (scope[-1], s[4])
            if key in WANT and key not in [v for v in ids.values()]:
                ids.setdefault(s[3], key); width[key] = int(s[2]); data[key] = []
        elif line[0] == "#": t = int(line[1:]) / 1000.0  # ps -> ns
        elif line[0] in "01xz" and line[1:].strip() in ids:
            data[ids[line[1:].strip()]].append((t, line[0]))
        elif line[0] == "b" and len(s) == 2 and s[1] in ids:
            data[ids[s[1]]].append((t, s[0][1:]))

fg, bg, acc, mut = "#e6edf3", "#0b0f14", "#4cc2ff", "#8b98a5"
fig, ax = plt.subplots(figsize=(14, 4.6), dpi=150)
fig.patch.set_facecolor(bg); ax.set_facecolor(bg)
labels = {"state": "u_rx.state"}
for row, key in enumerate(WANT):
    y = (len(WANT) - 1 - row) * 1.6
    ev = data[key]
    # value at t0
    cur = None; pts = []
    for (tt, v) in ev:
        if tt <= t0: cur = v
        elif tt < t1: pts.append((tt, v))
    seq = [(t0, cur)] + pts + [(t1, None)]
    w = width[key]
    for (ta, va), (tb, _) in zip(seq, seq[1:]):
        if w == 1:
            lvl = y + (0.9 if va == "1" else 0.0)
            ax.plot([ta, tb], [lvl, lvl], color=acc, lw=1.4)
            if tb < t1:
                ax.plot([tb, tb], [y, y + 0.9], color=acc, lw=1.0)
        else:
            ax.fill_between([ta + 2, tb - 2], y + 0.05, y + 0.85, color=acc, alpha=0.18, lw=0)
            ax.plot([ta + 2, tb - 2], [y + 0.05, y + 0.05], color=acc, lw=0.8)
            ax.plot([ta + 2, tb - 2], [y + 0.85, y + 0.85], color=acc, lw=0.8)
            if va and "x" not in va and (tb - ta) > (t1 - t0) / 40:
                txt = ["IDLE", "START", "DATA", "STOP"][int(va, 2)] if key[1] == "state" else "%02X" % int(va, 2)
                ax.text((ta + tb) / 2, y + 0.45, txt, color=fg, ha="center", va="center", fontsize=7)
    ax.text(t0 - (t1 - t0) * 0.01, y + 0.45, labels.get(key[1], key[1]), color=fg,
            ha="right", va="center", fontsize=9, family="monospace")
ax.set_xlim(t0, t1); ax.set_ylim(-0.4, len(WANT) * 1.6)
ax.set_yticks([])
for sp in ax.spines.values(): sp.set_visible(False)
ax.tick_params(colors=mut, labelsize=8)
ax.set_xlabel("time (ns)", color=mut, fontsize=8)
plt.subplots_adjust(left=0.09, right=0.99, top=0.97, bottom=0.12)
plt.savefig(out, facecolor=bg)
print("ok")
