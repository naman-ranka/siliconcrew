# Power simulation behind the README table. Paired per-problem pass-rate differences (B minus A,
# averaged over seeds), Wilcoxon signed-rank with zero_method="zsplit" (ties split, not dropped),
# alpha 0.05. Problem difficulty: logit-normal, mean = logit(0.55), sd 1.5. Effect added on the
# probability scale and clipped to [0, 1]. Run: python3 power_sim.py (needs numpy, scipy).
import numpy as np
from scipy.stats import wilcoxon
rng=np.random.default_rng(1)
def power(n=30,k=3,delta=0.15,base=0.55,sims=2000):
    hits=0
    for _ in range(sims):
        # per-problem latent logit
        lo=rng.normal(np.log(base/(1-base)),1.5,n)
        pA=1/(1+np.exp(-lo)); 
        # add delta in logit space equivalent roughly
        pB=np.clip(pA+delta,0,1)
        a=rng.binomial(k,pA)/k; b=rng.binomial(k,pB)/k
        d=b-a
        if np.all(d==0): continue
        try:
            p=wilcoxon(d,zero_method='zsplit',alternative='two-sided').pvalue
        except ValueError: continue
        hits+= p<0.05
    return hits/sims
for n,k in [(30,1),(30,3),(30,5),(40,3)]:
    print(n,k,[round(power(n,k,dl),2) for dl in (0.10,0.15,0.20)])
