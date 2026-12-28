"""Run preregistered V3 versus V2 baseline on a frozen price packet."""
import argparse,json
from datetime import date
from pathlib import Path
from time import perf_counter
from drawdown.leaps_option_ga import LeapsEvolutionConfig, LeapsIndividual
from drawdown.leaps_option_ga_v2 import Evaluator,evolve_leaps_parameters_v2
from drawdown.leaps_option_ga_v3 import evolve_leaps_parameters_v3
from scripts.benchmark_leaps_ga_v2 import _FIELDS

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--prices",required=True)
    p.add_argument("--output",required=True)
    p.add_argument("--start",default="2018-01-01")
    p.add_argument("--end",default="2026-12-24")
    a=p.parse_args()
    d=json.loads(Path(a.prices).read_text())
    assert not d.get("failed_symbols"),"Do not silently drop the prespecified universe"
    s={sym:[(date.fromisoformat(t),float(v)) for t,v in pts] for sym,pts in d["price_series_by_symbol"].items()}
    start,end=date.fromisoformat(a.start),date.fromisoformat(a.end)
    cfg=LeapsEvolutionConfig(population_size=30,generations=15,seed=7)
    kw=dict(risk_penalty=2.,cost_bps=100.)
    t=perf_counter()
    v3=evolve_leaps_parameters_v3(s,cfg,min_entry_date=start,end_date=end,max_drawdown_limit=40.,**kw)
    runtime=perf_counter()-t
    rep=v3["v3_report"]
    dev={k:s[k] for k in rep["development_symbols"]}
    unseen={k:s[k] for k in rep["sealed_symbols"]}
    validation_end=date.fromisoformat(rep["validation_window"]["end"])
    ho_start=date.fromisoformat(rep["holdout_window"]["start"])
    def run_holdout(data, ind):
        return Evaluator(data,start=ho_start,end=end,**kw).evaluate(ind)
    train={k:[(d,v) for d,v in x if d<=validation_end] for k,x in dev.items()}
    t=perf_counter()
    v2=evolve_leaps_parameters_v2(train,cfg,min_entry_date=start,end_date=validation_end,robust_folds=3,max_drawdown_limit=40.,**kw)
    v2secs=perf_counter()-t
    b=v2["best"]
    assert b is not None
    ind=LeapsIndividual(**{f:b[f] for f in _FIELDS})
    v2_qualified=b.get("max_drawdown_constraint_met") is True
    report={"protocol":"docs/leaps-ga-v3-protocol.md","symbols":list(s),
            "v3":{"seconds":runtime,"evaluated":v3["total_evaluated"],"diagnostics":v3["diagnostics"],
                  "report":{**rep,"holdout":{k:v for k,v in rep.get("holdout",{}).items() if k!="nav_curve"}},
                  "winner":{f:v3["best"][f] for f in _FIELDS} if v3["best"] else None},
            "v2":{"seconds":v2secs,"evaluated":v2["total_evaluated"],"qualified":v2_qualified,
                  "train":{k:b.get(k) for k in ("total_roi","max_drawdown_pct","trade_count","fitness","max_drawdown_constraint_met")},
                  "winner":ind.to_params_dict() if v2_qualified else None,
                  "time_holdout":run_holdout(dev,ind) if v2_qualified else None,
                  "unseen_symbol_holdout":run_holdout(unseen,ind) if v2_qualified and unseen else None}}
    Path(a.output).write_text(json.dumps(report,indent=2,ensure_ascii=False,allow_nan=False)+"\n")
    print(json.dumps(report,indent=2,ensure_ascii=False,allow_nan=False))
if __name__=="__main__":
    main()
