"""How often would a perfectly calibrated model pass F4? Simulated data only, no game or offer is read (#1988)."""
import numpy as np
rng=np.random.default_rng(1988)
def fit(x,y,it=30):
    X=np.c_[np.ones_like(x),x]; b=np.array([0.,1.])
    for _ in range(it):
        p=1/(1+np.exp(-X@b)); b+=np.linalg.solve((X*(p*(1-p))[:,None]).T@X+1e-9*np.eye(2),X.T@(y-p))
    return b
def run(sd,nA,nB,R=2000):
    ok=s=m=0; sl=[]
    for _ in range(R):
        xa=rng.normal(0,sd,nA); ya=rng.random(nA)<1/(1+np.exp(-xa))
        a,b=fit(xa,ya.astype(float))
        xb=rng.normal(0,sd,nB); yb=(rng.random(nB)<1/(1+np.exp(-xb))).astype(float)
        z=a+b*xb; q=1/(1+np.exp(-z)); S=fit(z,yb)[1]; sl.append(S)
        A=.8<=S<=1.2; M=abs(q.mean()-yb.mean())<=.03; s+=A; m+=M; ok+=A&M
    return s/R,m/R,ok/R
if __name__ == "__main__":
    for sd in (.2,.3,.4,.5,.6,.8):
        for nA,nB in ((400,800),(1000,2000),(2000,4000)):
            print(f"sd_logit={sd} A={nA} B={nB} slope_ok=%.2f mean_ok=%.2f F4=%.2f"%run(sd,nA,nB))
