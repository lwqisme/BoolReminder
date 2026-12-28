"""V3 regression tests for isolation, gates, coarse search and API."""
import hashlib,json,random,subprocess,unittest
from datetime import date,timedelta,datetime
from types import SimpleNamespace
from unittest.mock import patch
from drawdown.leaps_option_ga import LeapsEvolutionConfig,LeapsParamRanges
from drawdown.leaps_option_ga_v3 import CoarseSpace,evolve_leaps_parameters_v3,_periods
from test_leaps_ga_v2_api import _InlineScripts
from web.app import app

START=date(2020,1,1)
END=START+timedelta(days=1199)
SYMBOLS=("A","B","C","D")
SEALED=sorted(SYMBOLS,key=lambda s:hashlib.sha256(("leaps-v3:"+s).encode()).hexdigest())[0]
_,VAL,HOLD=_periods(START,END)
DATA={s:[(START+timedelta(days=i),100.) for i in range(1200)] for s in SYMBOLS}
CFG=LeapsEvolutionConfig(population_size=20,generations=3,seed=7)

class FakeEvaluator:
    calls=[]
    validation_fail=False
    def __init__(self,series,start,end,capital,**kwargs):
        self.series=series;self.start=start;self.end=end;self.capital=capital
        assert all(d<=end for pts in series.values() for d,p in pts)
        if start<HOLD[0]:
            assert SEALED not in series
        self.calls.append((start,end,tuple(sorted(series))))
    def evaluate(self,ind,details=False):
        roi=50. if self.start<HOLD[0] else max(-90.,min(100.,next(iter(self.series.values()))[-1][1]-50))
        trades=8
        if self.validation_fail and self.start==VAL[0]:
            trades=0
        return {"fitness":1.,"total_roi":roi,"final_equity":self.capital*(1+roi/100),
                "cagr":20.,"max_drawdown_pct":5.,"trade_count":trades,"open_positions":0,
                **({"trade_details":[],"nav_curve":[[self.start.isoformat(),self.capital],[self.end.isoformat(),self.capital*(1+roi/100)]]} if details else {})}

class V3Test(unittest.TestCase):
    def setUp(self):
        FakeEvaluator.calls=[];FakeEvaluator.validation_fail=False
    def run_fake(self,data=DATA,cfg=CFG):
        with patch("drawdown.leaps_option_ga_v3.Evaluator",FakeEvaluator):
            return evolve_leaps_parameters_v3(data,cfg,min_entry_date=START,end_date=END)
    def test_future_prices_and_sealed_symbols_cannot_change_selection(self):
        a=self.run_fake()
        self.assertIsNotNone(a["best"]); self.assertTrue(a["v3_report"]["holdout_evaluated"])
        altered={s:[(d,1.0 if d>=HOLD[0] or s==SEALED else p) for d,p in pts] for s,pts in DATA.items()}
        b=self.run_fake(altered)
        self.assertEqual(a["best"]["key"],b["best"]["key"])
        self.assertEqual(a["snapshots"],b["snapshots"])
        for key in ("training_diagnostics","neighborhood_diagnostics","validation_diagnostics"):
            self.assertEqual(a["v3_report"][key],b["v3_report"][key])
        self.assertEqual(a["best"]["validation"],b["best"]["validation"])
        self.assertEqual(a["v3_report"]["status"],"holdout_pass")
        self.assertEqual(b["v3_report"]["status"],"holdout_fail")
        self.assertEqual(len(a["final_population"]),1)
        self.assertEqual(len(b["final_population"]),1)
        json.dumps(a,allow_nan=False)
    def test_validation_failure_does_not_evaluate_holdout(self):
        FakeEvaluator.validation_fail=True
        r=self.run_fake()
        self.assertIsNone(r["best"]);self.assertEqual(r["final_population"],[])
        self.assertFalse(r["v3_report"]["holdout_evaluated"])
        self.assertGreater(r["v3_report"]["validation_reviewed"],0)
        self.assertLessEqual(r["v3_report"]["validation_reviewed"],5)
        self.assertEqual(r["v3_report"]["validation_reviewed"],r["v3_report"]["validation_rejection_counts"]["insufficient_trades"])
        self.assertTrue(all(end<HOLD[0] for _,end,_ in FakeEvaluator.calls))
        diag=r["v3_report"]["validation_diagnostics"]
        self.assertEqual(len(diag),r["v3_report"]["validation_reviewed"])
        self.assertTrue(all(x["validation"]["trade_count"]==0 and not x["validation"]["passed"] for x in diag))
        self.assertTrue(all("holdout" not in x for x in diag))
    def test_budget_and_seed(self):
        cfg=LeapsEvolutionConfig(population_size=100,generations=100,seed=None)
        state=random.getstate()
        a=self.run_fake(cfg=cfg);b=self.run_fake(cfg=cfg)
        self.assertEqual(a,b);self.assertEqual(random.getstate(),state)
        self.assertEqual(a["total_evaluated"],450);self.assertEqual(a["config"]["seed"],7)
    def test_coarse_ranges(self):
        space=CoarseSpace(LeapsParamRanges(position_pct=(11,22),stage1_days=(25,29),stage2_days=(26,28)))
        rng=random.Random(2)
        for _ in range(30):
            i=space.random(rng.choice(space.groups),rng)
            self.assertIn(i.position_pct,[11,15,20,22])
            self.assertLess(i.stage1_days,i.stage2_days)
            for n in space.neighbors(i):
                self.assertTrue(11<=n.position_pct<=22 and n.stage1_days<n.stage2_days)
    def test_flat_prices_no_candidate_and_short_window_rejected(self):
        r=evolve_leaps_parameters_v3({"A":DATA["A"]},CFG,min_entry_date=START,end_date=END)
        self.assertIsNone(r["best"]);self.assertFalse(r["v3_report"]["holdout_evaluated"])
        report=r["v3_report"]
        self.assertEqual(report["training_gate_passed"],0)
        self.assertEqual(report["training_rejection_counts"]["insufficient_trades"],r["total_evaluated"])
        self.assertEqual(report["training_rejection_counts"]["nonpositive_score"],r["total_evaluated"])
        self.assertEqual(len(report["training_diagnostics"]),5)
        for row in report["training_diagnostics"]:
            self.assertEqual(row["training"]["trade_count"],0)
            self.assertEqual(row["training_reasons"],["insufficient_trades","nonpositive_score"])
            self.assertEqual(len(row["train_blocks"]),2)
            self.assertIn("stage1_days",row["params"])
            self.assertNotIn("validation",row)
        self.assertEqual(report["neighborhood_diagnostics"],[])
        self.assertEqual(report["validation_diagnostics"],[])
        self.assertEqual(r["final_population"],[])
        with self.assertRaises(ValueError):
            evolve_leaps_parameters_v3(DATA,CFG,min_entry_date=START,end_date=START+timedelta(days=300))
    def test_api_and_rendered_scripts(self):
        import drawdown.position_strategy as ps
        def fetch(ctx,s,start,end):
            return [SimpleNamespace(timestamp=datetime.combine(d,datetime.min.time()),close=p) for d,p in DATA["A"] if start<=d<=end]
        with patch.object(ps,"build_longbridge_quote_context",return_value=object()),patch.object(ps,"fetch_longbridge_daily_candles",side_effect=fetch):
            cli=app.test_client()
            response=cli.post("/api/strategy-lab/parameter-lab/leaps-ga-evolve",json={"engine_version":"v3","symbols":["AAPL.US"],"start":START.isoformat(),"end":END.isoformat(),"population_size":4,"generations":2})
            self.assertEqual(response.status_code,200,response.get_data(as_text=True))
            self.assertEqual(response.get_json()["result"]["config"]["engine_version"],"v3")
            result=response.get_json()["result"]
            self.assertIsNone(result["best"])
            self.assertEqual(len(result["v3_report"]["training_diagnostics"]),5)
            with patch.object(ps,"fetch_longbridge_daily_candles",side_effect=lambda ctx,s,start,end: fetch(ctx,s,start,end) if s=="AAPL.US" else []):
                missing=cli.post("/api/strategy-lab/parameter-lab/leaps-ga-evolve",json={"engine_version":"v3","symbols":["AAPL.US","NVDA.US"],"start":START.isoformat(),"end":END.isoformat(),"population_size":4,"generations":2})
                self.assertEqual(missing.status_code,400,missing.get_data(as_text=True))
            page=cli.get("/strategy-lab/parameter-lab")
            self.assertEqual(page.status_code,200)
            html=page.get_data(as_text=True)
            self.assertIn('value="v3"',html);self.assertIn("renderLeapsV3Results",html)
            parser=_InlineScripts();parser.feed(html)
            for script in parser.scripts:
                proc=subprocess.run(["node","--check"],input=script,text=True,capture_output=True)
                self.assertEqual(proc.returncode,0,proc.stderr)
            # Run the actual rendered diagnostic function in Node with DOM stubs.
            js=next(x for x in parser.scripts if "function renderLeapsV3Results(result)" in x)
            renderer=js[js.index("function renderLeapsV3Results(result)"):js.index("function renderLeapsGaResults(result, elapsedMs)")]
            harness="""
const elements={};
const document={getElementById:id=>elements[id] || (elements[id]={style:{},innerHTML:''})};
const Plotly={newPlot:()=>{}};
const window={};
const escapeHtml=s=>String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;');
"""
            assertions="""
renderLeapsV3Results(result);
const html=elements.leapsGaPopulation.innerHTML;
if(!html.includes('训练诊断（非推荐策略）') || !html.includes('交易次数不足') ||
   !html.includes('各段 0 / 0') || !html.includes('#5 参数') ||
   !elements.leapsGaBest.innerHTML.includes('最终留出未运行') ||
   window._leapsGaBest!==null || window._leapsGaPop.length!==0) throw Error('diagnostics missing or unsafe winner');
"""
            proc=subprocess.run(["node"],input=harness+renderer+"\nconst result="+json.dumps(result)+";\n"+assertions,text=True,capture_output=True)
            self.assertEqual(proc.returncode,0,proc.stderr)

if __name__=="__main__":
    unittest.main()
