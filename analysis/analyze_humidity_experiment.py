# =============================================================================
# Ergänze Input File und OUTPUT FOLDER
# 
# =============================================================================

from __future__ import annotations
import argparse,csv,json,math
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from statistics import mean,stdev
import matplotlib.pyplot as plt


INPUT_FILE = Path(r"data\ethylacetat_test_260914.json")
OUTPUT_FOLDER = Path(r"analysis\ethylacetat_experiment")

def args():
 p=argparse.ArgumentParser(description="ADMX-EIT Feuchteexperiment: adj+adj2, Zeit, MIST, Frequenzranking")
 p.add_argument("input",nargs="?",type=Path,default=INPUT_FILE)
 p.add_argument("--out",type=Path,default=OUTPUT_FOLDER)
 p.add_argument("--baseline-cycles",type=int,default=None)
 p.add_argument("--frequency",type=float,default=None,help="kHz, z.B. 100")
 return p.parse_args()

def dt(s):
 try:return datetime.fromisoformat(s) if s else None
 except:return None

def load(path):
 with path.open(encoding="utf-8") as f:return json.load(f)

def extract(d):
 rows=[]; errs=[]; starts=[]
 for run in d.get("runs",[]):
  m=run.get("metadata",{}).get("experiment",{})
  x=dt(m.get("experiment_started_at"))
  if x:starts.append(x)
 t0=min(starts) if starts else None
 for run in d.get("runs",[]):
  pat=run.get("pattern")
  if pat not in ("autoadj","autoadj2"):continue
  meta=run.get("metadata",{}).get("experiment",{})
  ring=int(meta.get("ring",1 if pat=="autoadj" else 2))
  elapsed=meta.get("frame_start_elapsed_seconds")
  rs=dt(run.get("start_timestamp"))
  if elapsed is None and t0 and rs:elapsed=(rs-t0).total_seconds()
  for m in run.get("measurements",[]):
   for e in m.get("errors",[]):errs.append({"run_id":run.get("run_id"),"ring":ring,"cycle":meta.get("cycle"),**e})
   ss=m.get("samples") or []
   if not ss or len(ss[0].get("values",[]))<2:continue
   re,im=map(float,ss[0]["values"][:2]); fk=m.get("frequency_khz")
   if fk is None:fk=float(m.get("frequency",ss[0].get("frequency")))/1000
   mux=m.get("mux",{})
   rows.append(dict(run_id=run.get("run_id"),ring=ring,cycle=meta.get("cycle"),
    elapsed_s=elapsed,elapsed_min=elapsed/60 if elapsed is not None else None,
    mist_active=meta.get("mist_active_at_frame_start"),
    mist_actual_s=meta.get("mist_on_elapsed_seconds_actual"),
    mist_requested_s=meta.get("mist_on_after_seconds_requested"),
    frequency_khz=float(fk),adj_index=int(m.get("adj_index",-1)),
    cur_hi=mux.get("cur_hi"),cur_lo=mux.get("cur_lo"),pot_hi=mux.get("pot_hi"),pot_lo=mux.get("pot_lo"),
    re=re,im=im,mag=math.hypot(re,im),phase_deg=math.degrees(math.atan2(im,re))))
 return rows,errs

def baseline(rows,n):
 b=[r for r in rows if r["mist_active"] is False]
 if b:return b,"mist_active=false"
 ts=[r["mist_actual_s"] for r in rows if r["mist_actual_s"] is not None]
 if ts:
  t=min(ts);b=[r for r in rows if r["elapsed_s"] is not None and r["elapsed_s"]<t]
  if b:return b,f"vor MIST ({t:.2f}s)"
 if n:
  cs=sorted({r["cycle"] for r in rows if r["cycle"] is not None})[:n]
  return [r for r in rows if r["cycle"] in cs],f"erste {len(cs)} Zyklen"
 raise RuntimeError("Keine Baseline erkennbar. Nutze --baseline-cycles N.")

def key(r):return r["ring"],r["frequency_khz"],r["adj_index"]

def stats(base):
 g=defaultdict(list)
 for r in base:g[key(r)].append(r)
 out={}
 for k,v in g.items():
  rv=[x["re"] for x in v];iv=[x["im"] for x in v];mv=[x["mag"] for x in v]
  out[k]=dict(n=len(v),re0=mean(rv),im0=mean(iv),mag0=mean(mv),
   sr=stdev(rv) if len(rv)>1 else 0,si=stdev(iv) if len(iv)>1 else 0)
 return out

def deltas(rows,s):
 out=[]
 for r in rows:
  b=s.get(key(r))
  if not b:continue
  x=dict(r);dr=r["re"]-b["re0"];di=r["im"]-b["im0"];dm=r["mag"]-b["mag0"]
  noise=math.hypot(b["sr"],b["si"])
  x.update(re0=b["re0"],im0=b["im0"],mag0=b["mag0"],baseline_n=b["n"],
   delta_re=dr,delta_im=di,delta_mag=dm,delta_complex_mag=math.hypot(dr,di),
   rel_delta_mag_pct=100*dm/b["mag0"] if abs(b["mag0"])>1e-15 else math.nan,
   snr_complex=math.hypot(dr,di)/noise if noise>0 else math.nan)
  out.append(x)
 return out

def savecsv(path,rows):
 if not rows:return
 path.parent.mkdir(parents=True,exist_ok=True)
 fields=list(rows[0])
 with path.open("w",newline="",encoding="utf-8-sig") as f:
  w=csv.DictWriter(f,fieldnames=fields,extrasaction="ignore");w.writeheader();w.writerows(rows)

def summary(rows):
 g=defaultdict(list)
 for r in rows:
  if r["mist_active"] is False:continue
  g[(r["ring"],r["frequency_khz"])].append(r)
 out=[]
 for (ring,f),v in sorted(g.items()):
  rel=[abs(x["rel_delta_mag_pct"]) for x in v if math.isfinite(x["rel_delta_mag_pct"])]
  sn=[x["snr_complex"] for x in v if math.isfinite(x["snr_complex"])]
  out.append(dict(ring=ring,frequency_khz=f,n_values=len(v),
   mean_abs_relative_delta_mag_pct=mean(rel) if rel else math.nan,
   max_abs_relative_delta_mag_pct=max(rel) if rel else math.nan,
   mean_delta_complex_mag=mean([x["delta_complex_mag"] for x in v]),
   mean_snr_complex=mean(sn) if sn else math.nan))
 return out

def plots(rows,out):
 for ring in sorted({r["ring"] for r in rows}):
  plt.figure(figsize=(10,6))
  for f in sorted({r["frequency_khz"] for r in rows}):
   g=defaultdict(list)
   for r in rows:
    if r["ring"]==ring and r["frequency_khz"]==f and r["elapsed_min"] is not None:
     g[(r["cycle"],r["elapsed_min"])].append(abs(r["rel_delta_mag_pct"]))
   pts=sorted((t,mean(v)) for (_,t),v in g.items())
   if pts:plt.plot([p[0] for p in pts],[p[1] for p in pts],marker="o",label=f"{f:g} kHz")
  mt=[r["mist_actual_s"] for r in rows if r["mist_actual_s"] is not None]
  if mt:plt.axvline(min(mt)/60,ls="--",label="MIST ON")
  plt.xlabel("Zeit [min]");plt.ylabel("mittlere |relative Änderung von |Z|| [%]")
  plt.title(f"Ring {ring}: Feuchtereaktion");plt.grid(alpha=.3);plt.legend(fontsize=8,ncol=2)
  plt.tight_layout();plt.savefig(out/f"ring{ring}_frequency_time.png",dpi=160);plt.close()

def main():
 a=args();a.out.mkdir(parents=True,exist_ok=True)
 d=load(a.input);rows,errs=extract(d)
 if not rows:raise RuntimeError("Keine autoadj/autoadj2 Messwerte gefunden.")
 base,method=baseline(rows,a.baseline_cycles);ds=deltas(rows,stats(base));sm=summary(ds)
 savecsv(a.out/"all_measurements_with_delta.csv",ds);savecsv(a.out/"frequency_summary.csv",sm)
 if errs:savecsv(a.out/"measurement_errors.csv",errs)
 plots(ds,a.out)
 if a.frequency is not None:
  for ring in sorted({r["ring"] for r in ds}):
   sel=[r for r in ds if r["ring"]==ring and abs(r["frequency_khz"]-a.frequency)<1e-9]
   savecsv(a.out/f"eit_vectors_ring{ring}_{a.frequency:g}kHz.csv",sel)
 print(f"File: {a.input}");print(f"Baseline: {method}")
 print(f"Messwerte: {len(rows)}, Fehler: {len(errs)}")
 print(f"Output: {a.out}")
 print("\nFrequenzranking:")
 for x in sm:print(f" Ring {x['ring']} {x['frequency_khz']:7g} kHz: mean |rel Δ|Z|| = {x['mean_abs_relative_delta_mag_pct']:.3f}%")
 print("\nErzeugt: all_measurements_with_delta.csv, frequency_summary.csv, Ring-Zeitplots"
       +(", measurement_errors.csv" if errs else ""))
if __name__=="__main__":main()
