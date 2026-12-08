import unittest, tempfile, pathlib, json, subprocess, sys, hashlib
SCRIPT=pathlib.Path(__file__).resolve().parents[1]/'scripts'/'optimizer.py'
class Test(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.root=pathlib.Path(self.tmp.name); self.state=self.root/'state'
    def tearDown(self): self.tmp.cleanup()
    def fixture(self,name,data):
        p=self.root/name; p.write_text(json.dumps(data)); return str(p)
    def run_cli(self,*args,ok=True):
        p=subprocess.run([sys.executable,str(SCRIPT),*map(str,args)],capture_output=True,text=True); self.assertEqual(p.returncode,0 if ok else 1,p.stdout+p.stderr); return json.loads(p.stdout)
    def test_discover(self):
        d=self.root/'.claude'/'agents'; d.mkdir(parents=True); (d/'writer.md').write_text('private prompt'); r=self.run_cli('discover','--root',self.root); self.assertTrue(any(x['path']=='.claude/agents/writer.md' for x in r['candidates'])); self.assertNotIn('private prompt',str(r))
    def test_state(self):
        args=['--state',self.state,'--kind','preferences','--id','default','--input']; self.run_cli('save',*args,self.fixture('p.json',{'speed_weight':0})); self.assertEqual(len(self.run_cli('list','--state',self.state,'--kind','preferences')),1); self.run_cli('save',*args,self.fixture('p.json',{'speed_weight':1}),ok=False); self.run_cli('save',*args,self.fixture('p.json',{'api_key':'secret'}),ok=False)
    def test_freshness(self):
        r={'model_id':'m','source_url':'https://example.org','checked_at':'2000-01-01T00:00:00Z','claim':'example','evidence_type':'MEASURED'}; self.run_cli('save','--state',self.state,'--kind','research','--id','r1','--input',self.fixture('r.json',r)); self.assertEqual(self.run_cli('freshness','--state',self.state)[0]['status'],'stale')
    def test_graph(self):
        x={'roots':{'a':10},'edges':[{'caller':'a','callee':'b','calls_per_call':2},{'caller':'b','callee':'c','calls_per_call':3}]}; self.assertEqual(self.run_cli('graph','--input',self.fixture('g.json',x))['calls_by_agent']['c'],60); x['edges'].append({'caller':'c','callee':'a','calls_per_call':1}); self.run_cli('graph','--input',self.fixture('g.json',x),ok=False)
    def test_workload(self):
        x={'agent':'a','scenario':'base','pool':'x','window':'week','unit':'tokens','calls':5,'units_per_call':10}; r=self.run_cli('workload','--input',self.fixture('w.json',{'rows':[x,dict(x,agent='b',units_per_call=None)]}))[0]; self.assertEqual(r['known_subtotal'],50); self.assertIsNone(r['total'])
    def test_benchmark(self):
        x={'candidate_id':'a','task_id':'one','repetition':1,'passed':True,'cost_usd':1}; r=self.run_cli('benchmark-summary','--input',self.fixture('b.json',{'runs':[x,dict(x,candidate_id='b',passed=False),dict(x,task_id='two')]})); self.assertEqual(r['results'][0]['matched_runs'],1); self.assertEqual(r['results'][0]['unmatched_runs'],1)
    def test_compare(self):
        a=self.fixture('a.json',{'model':'a'}); b=self.fixture('b.json',{'model':'b'}); self.assertEqual(self.run_cli('compare','--before',a,'--after',b)[0]['after'],'b')
    def test_transaction(self):
        p=pathlib.Path(self.fixture('config.json',{'agents':{'writer':{'model':'a','temperature':0.5}}})); before=p.read_bytes(); req={'path':'config.json','expected_sha256':hashlib.sha256(before).hexdigest(),'edits':[{'path':'/agents/writer/model','value':'b'}]}; args=['--root',self.root,'--state',self.state]; plan=self.run_cli('prepare',*args,'--input',self.fixture('patch.json',req)); pid=plan['id']; self.assertEqual(p.read_bytes(),before); self.run_cli('apply',*args,'--id',pid,'--approve','wrong',ok=False); self.run_cli('apply',*args,'--id',pid,'--approve',pid); after=p.read_bytes(); self.assertEqual(json.loads(after)['agents']['writer']['model'],'b'); self.assertEqual(self.run_cli('history',*args)[0]['current_state'],'matches_after'); self.run_cli('rollback-preview',*args,'--id',pid); p.write_text('{"model":"external"}'); self.run_cli('rollback',*args,'--id',pid,'--approve',pid,ok=False); p.write_bytes(after); self.run_cli('rollback',*args,'--id',pid,'--approve',pid); self.assertEqual(p.read_bytes(),before)
    def test_unsafe_path(self):
        req={'path':'../external.json','expected_sha256':'x','edits':[{'path':'/model','value':'b'}]}; self.run_cli('prepare','--root',self.root,'--state',self.state,'--input',self.fixture('patch.json',req),ok=False)
if __name__=='__main__': unittest.main()
