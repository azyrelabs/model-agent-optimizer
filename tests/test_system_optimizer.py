import copy
from fractions import Fraction as F
import itertools
import json
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
import system_optimizer as s


def plan():
    return json.loads((ROOT/'assets/system-optimization-example.json').read_text())

def find(p,agent,candidate):
    return next(c for a in p['agents'] if a['id']==agent for c in a['candidates'] if c['id']==candidate)

def interval(a,b=None): return {'low':a,'high':a if b is None else b}

class SystemOptimizer(unittest.TestCase):
    def test_exact_cycle(self):
        r=dict(s.calls(('a','b'),(('a',F(10)),),(('a','b',F(1)),('b','a',F(1,2)))))
        self.assertEqual(r,{'a':20,'b':20})
    def test_branching_cycle_not_stable(self):
        # Every individual cycle factor <1; combined branching is unstable.
        self.assertIsNone(s.calls(('a','b','c'),(('a',F(1)),),(('a','b',F(1)),('a','c',F(1)),('b','a',F(3,5)),('c','a',F(3,5)))))
    def test_unit_self_cycle(self):
        self.assertIsNone(s.calls(('a',),(('a',F(1)),),(('a','a',F(1)),)))
    def test_unreachable_cycle(self):
        self.assertEqual(dict(s.calls(('a','b'),(('a',F(2)),),(('b','b',F(2)),))),{'a':2,'b':0})
    def test_example_and_baseline(self):
        r=s.Engine(plan()).solve(); self.assertEqual(r['status'],'complete'); self.assertEqual(r['evaluated'],4); self.assertEqual(r['feasible_count'],2)
        self.assertFalse(r['baseline']['feasible']); self.assertEqual(r['baseline']['reason'],'budget_exceeded')
        self.assertEqual(r['recommendations']['quality']['selection']['writer'],'writer-strong')
    def test_different_modes(self):
        r=s.Engine(plan()).solve()['recommendations']
        self.assertEqual(r['quality']['selection']['writer'],'writer-strong')
        self.assertEqual(r['economy']['selection']['writer'],'writer-basic')
    def test_zero_workload(self):
        p=plan()
        for scenario in p['scenarios']:
            scenario['roots_by_window']['five_hours']={'writer':0}
        p['pools'][2]['limits']={'normal':0,'peak':0}
        r=s.Engine(p).evaluate({'writer':'writer-strong','editor':'editor-basic'},True)
        self.assertTrue(r['feasible']); self.assertEqual(r['scenarios']['peak']['usage']['subscription_5h']['high'],0)
    def test_candidate_dependent_rework(self):
        p=plan(); p['pools'][0]['limits']={'normal':200,'peak':200}
        e=s.Engine(p); r=e.evaluate({'writer':'writer-strong','editor':'editor-strong'},True)
        self.assertAlmostEqual(r['scenarios']['peak']['calls_by_window']['week']['writer'],45/.85)
    def test_unknown_not_zero(self):
        p=plan(); find(p,'writer','writer-strong')['usage_per_call']['api_week']=None
        r=s.Engine(p).solve(); self.assertEqual(r['excluded_candidates']['writer']['writer-strong'],'usage_unknown')
    def test_unknown_access(self):
        p=plan(); find(p,'writer','writer-strong')['access_confirmed']=None
        self.assertEqual(s.Engine(p).excluded['writer']['writer-strong'],'access_confirmed_unknown')
    def test_critical_failure_and_minimum(self):
        p=plan(); find(p,'writer','writer-strong')['critical_pass']=False; find(p,'writer','writer-basic')['fit']=interval(64,100)
        r=s.Engine(p).solve(); self.assertEqual(r['status'],'no_feasible_configuration'); self.assertEqual(r['excluded_candidates']['writer']['writer-strong'],'critical_pass_failed'); self.assertEqual(r['excluded_candidates']['writer']['writer-basic'],'fit_below_minimum')
    def test_zero_budget(self):
        p=plan(); p['pools'][0]['limits']={'normal':0,'peak':0}; r=s.Engine(p).evaluate({'writer':'writer-strong','editor':'editor-basic'},True)
        self.assertFalse(r['feasible']); self.assertTrue(any(x['pool']=='api_week' for x in r['violations']))
    def test_reserve_and_window(self):
        p=plan(); p['pools'][2]['limits']={'normal':6000,'peak':6000}; p['pools'][2]['reserve']=.5
        r=s.Engine(p).evaluate({'writer':'writer-strong','editor':'editor-basic'},True)
        self.assertFalse(r['feasible']); self.assertTrue(any(x['available']==3000 for x in r['violations']))
    def test_unknown_pool_rejected(self):
        p=plan(); del find(p,'writer','writer-basic')['usage_per_call']['api_week']
        with self.assertRaises(ValueError):s.Engine(p)
    def test_speed_not_accepted(self):
        p=plan(); p['speed_weight']=1
        with self.assertRaises(ValueError):s.Engine(p)
    def test_secret_rejected(self):
        p=plan(); find(p,'writer','writer-basic')['settings']['api_key']='not-a-key'
        with self.assertRaises(ValueError):s.Engine(p)
    def test_invalid_nonfinite(self):
        p=plan(); p['agents'][0]['weight']=float('nan')
        with self.assertRaises(ValueError):s.Engine(p)
    def test_search_limit(self):
        with patch.object(s,'MAX_COMBINATIONS',2):
            r=s.Engine(plan()).solve(); self.assertEqual(r['status'],'search_limit'); self.assertNotIn('recommendations',r)
    def test_pareto_matches_brute_force(self):
        rng=random.Random(44); rows=[]
        for i in range(150):
            a,b,c=(F(rng.randrange(10)) for _ in range(3)); rows.append({'selection':{'a':str(i)},'fit_lower':a,'reliability_lower':b,'resource_pressure':c})
        def coord(x):return x['fit_lower'],x['reliability_lower'],x['resource_pressure']
        points={coord(x) for x in rows}; expected={x for x in points if not any(y!=x and y[0]>=x[0] and y[1]>=x[1] and y[2]<=x[2] for y in points)}
        self.assertEqual({coord(x) for x in s.pareto(rows)},expected)
    def test_evidence_tiebreak(self):
        p=plan(); p['pools'][0]['limits']={'normal':200,'peak':200}
        a=p['agents'][0]; c=copy.deepcopy(a['candidates'][1]); c['id']='writer-stronger-evidence'; c['evidence_confidence']=90; a['candidates'][1]['evidence_confidence']=70; a['candidates'].append(c)
        for candidate in p['agents'][1]['candidates']:candidate['evidence_confidence']=99
        self.assertEqual(s.Engine(p).solve()['recommendations']['quality']['selection']['writer'],c['id'])
    def test_cli_compare(self):
        with tempfile.TemporaryDirectory() as td:
            paths=[]
            for i,sel in enumerate(({'writer':'writer-basic','editor':'editor-basic'},{'writer':'writer-strong','editor':'editor-basic'})):
                f=Path(td)/f'{i}.json'; f.write_text(json.dumps(sel)); paths.append(str(f))
            r=subprocess.run([sys.executable,str(ROOT/'scripts/system_optimizer.py'),'compare','--input',str(ROOT/'assets/system-optimization-example.json'),'--before',paths[0],'--after',paths[1]],capture_output=True,text=True,timeout=10)
            self.assertEqual(r.returncode,0,r.stdout+r.stderr); out=json.loads(r.stdout); self.assertFalse(out['before']['feasible']); self.assertTrue(out['after']['feasible']); self.assertIsNone(out['delta'])
    def test_protocol_linked(self):
        for name in ('SKILL.md','README.md','references/evaluation.md','references/workflows.md','references/decision-brief.md'):
            self.assertIn('references/system-optimization.md',(ROOT/name).read_text())

if __name__=='__main__':unittest.main()
