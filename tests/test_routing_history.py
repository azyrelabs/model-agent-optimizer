import copy
import datetime as dt
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
import routing_history as r
import system_optimizer as s
import optimizer as o


def inputs():
    p=o.read(ROOT/'assets/system-optimization-example.json'); e=s.Engine(p)
    policy={'schema_version':1,'system_plan_id':e.plan_id,'rules':{a:{k:{'candidates':list(e.cs[a]),'evidence':['test-evidence']} for k in r.CLASSES} for a in e.names}}
    policy['rules']['writer']['complex']['candidates']=['writer-strong','writer-basic']
    snapshot={'schema_version':1,'policy_id':r.digest(policy),'checked_at':o.now().isoformat(),'remaining_after_reserve':{p:float(min(e.caps[x,p] for x in e.scenarios)) for p in e.pools},'availability':{a:{c:'available' for c in e.cs[a]} for a in e.names},'evidence':['test-snapshot']}
    return p,policy,snapshot


def event(id='event-1',outcome='accepted',value=10):
    return {'id':id,'observed_at':(o.now()-dt.timedelta(minutes=1)).isoformat(),'project':'book','agent':'writer','client':'test','client_version':'1','model_id':'example/model','model_revision':'r1','route_id':'subscription','settings_sha256':'a'*64,'task_class':'complex','profile':'fiction','outcome':outcome,'calls':2,'revisions':1,'usage':{'week':{'unit':'credits','value':value}},'evidence':['observation-1']}


def batch(*events): return {'schema_version':1,'events':list(events)}


def preferences():
    pairs=[]
    for i in range(8):
        pairs.append({'id':f'p{i}','split':'train' if i<5 else 'holdout','left':{'voice':95-i,'accuracy':45+i},'right':{'voice':65,'accuracy':80},'preference':'left'})
    return {'schema_version':1,'profile':'fiction','baseline_weights':{'voice':30,'accuracy':70},'pairs':pairs}


class RoutingHistory(unittest.TestCase):
    def run_route(self,p,pol,snap,cls='complex'):
        return r.route(p,pol,snap,'writer',cls,r.digest(pol))
    def test_primary_by_class(self):
        p,pol,snap=inputs(); self.assertEqual(self.run_route(p,pol,snap)['candidate'],'writer-strong'); self.assertEqual(self.run_route(p,pol,snap,'simple')['candidate'],'writer-basic')
    def test_confirmed_unavailable_fallback(self):
        p,pol,snap=inputs(); snap['availability']['writer']['writer-strong']='unavailable'; res=self.run_route(p,pol,snap); self.assertEqual(res['candidate'],'writer-basic'); self.assertTrue(res['fallback']); self.assertFalse(res['executed'])
    def test_quota_fallback(self):
        p,pol,snap=inputs(); snap['remaining_after_reserve']['api_week']=0; self.assertEqual(self.run_route(p,pol,snap)['candidate'],'writer-basic')
    def test_unknown_access_blocks(self):
        p,pol,snap=inputs(); del snap['availability']['writer']['writer-strong']; self.assertEqual(self.run_route(p,pol,snap)['status'],'needs_confirmation')
    def test_unknown_quota_blocks(self):
        p,pol,snap=inputs(); snap['remaining_after_reserve']['api_week']=None; self.assertEqual(self.run_route(p,pol,snap)['status'],'needs_confirmation')
    def test_all_unavailable(self):
        p,pol,snap=inputs(); snap['availability']['writer']={k:'unavailable' for k in snap['availability']['writer']}; self.assertEqual(self.run_route(p,pol,snap)['status'],'no_eligible_route')
    def test_stale_snapshot(self):
        p,pol,snap=inputs(); snap['checked_at']=(o.now()-dt.timedelta(hours=2)).isoformat()
        with self.assertRaises(ValueError): self.run_route(p,pol,snap)
    def test_snapshot_cannot_expand_budget(self):
        p,pol,snap=inputs(); snap['remaining_after_reserve']['api_week']=10**10
        with self.assertRaises(ValueError): self.run_route(p,pol,snap)
    def test_exact_approval(self):
        p,pol,snap=inputs()
        with self.assertRaises(ValueError): r.route(p,pol,snap,'writer','complex','bad')
    def test_wrong_system_plan(self):
        p,pol,snap=inputs(); p['notes']='changed'
        with self.assertRaises(ValueError): r.policy_preview(p,pol)
    def test_rejected_candidate(self):
        p,pol,snap=inputs(); p['agents'][0]['candidates'][0]['compatible']=False; pol['system_plan_id']=s.Engine(p).plan_id
        with self.assertRaises(ValueError): r.policy_preview(p,pol)
    def test_history_import_and_duplicate(self):
        with tempfile.TemporaryDirectory() as d:
            b=batch(event()); self.assertTrue(r.import_history(b,d,r.digest(b))['stored']); self.assertEqual(len(r.load_history(o.state_root(d))),1)
            with self.assertRaises(ValueError): r.import_history(batch(event(value=20)),d,r.digest(batch(event(value=20))))
    def test_history_requires_approval(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(ValueError): r.import_history(batch(event()),d,'bad')
            self.assertFalse((Path(d)/'performance-history').exists())
    def test_history_tamper(self):
        with tempfile.TemporaryDirectory() as d:
            b=batch(event()); r.import_history(b,d,r.digest(b)); file=next((Path(d)/'performance-history').glob('*.json')); file.write_text(json.dumps(batch(event(value=100))))
            with self.assertRaises(ValueError): r.load_history(o.state_root(d))
    def test_history_reject_raw_text(self):
        ev=event(); ev['prompt']='рукопись'
        with self.assertRaises(ValueError): r.history_preview(batch(ev))
    def test_history_cost_includes_rejected(self):
        rows=[event(),event('event-2','rejected',20)]; g=r.summarize(rows)['groups'][0]; self.assertEqual(g['resources']['week']['per_accepted'],30); self.assertEqual(g['acceptance_rate'],.5)
    def test_history_unknown_not_zero(self):
        g=r.summarize([event(),event('event-2','unknown',None)])['groups'][0]; self.assertIsNone(g['acceptance_rate']); self.assertIsNone(g['resources']['week']['total']); self.assertIsNone(g['resources']['week']['per_accepted'])
    def test_history_separates_revision_and_route(self):
        a,b,c=event(),event('event-2'),event('event-3'); b['model_revision']='r2'; c['route_id']='api'; self.assertEqual(len(r.summarize([a,b,c])['groups']),3)
    def test_mixed_units_not_summed(self):
        a,b=event(),event('event-2'); b['usage']['week']['unit']='usd'; self.assertIsNone(r.summarize([a,b])['groups'][0]['resources']['week']['total'])
    def test_calibration_proposal(self):
        res=r.calibrate(preferences()); self.assertEqual(res['status'],'proposal'); self.assertEqual(res['speed_weight'],0); self.assertGreater(res['holdout']['candidate_agreements'],res['holdout']['baseline_agreements']); self.assertFalse(res['saved'])
    def test_calibration_no_holdout_improvement(self):
        x=preferences()
        for p in x['pairs'][5:]: p['preference']='right'
        self.assertEqual(r.calibrate(x)['status'],'keep_baseline')
    def test_calibration_insufficient(self):
        x=preferences(); x['pairs']=x['pairs'][:4]; self.assertEqual(r.calibrate(x)['status'],'insufficient_data')
    def test_calibration_no_speed(self):
        x=preferences(); x['baseline_weights']={'voice':30,'latency':70}
        with self.assertRaises(ValueError): r.calibrate(x)
    def test_calibration_duplicate_pair(self):
        x=preferences(); x['pairs'][6]['left']=copy.deepcopy(x['pairs'][0]['left']); x['pairs'][6]['right']=copy.deepcopy(x['pairs'][0]['right'])
        with self.assertRaises(ValueError): r.calibrate(x)
    def test_modes_documents(self):
        for f in ('SKILL.md','README.ru.md','references/workflows.md'):
            t=(ROOT/f).read_text()
            for k in ('simulate','compare','calibrate'): self.assertIn(k,t)
            self.assertIn('девяти режимов',t)
        english=(ROOT/'README.md').read_text()
        for k in ('simulate','compare','calibrate','nine manually invoked skill modes'):
            self.assertIn(k.lower(),english.lower())

if __name__=='__main__': unittest.main()
