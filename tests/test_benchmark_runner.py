from pathlib import Path
import sys
import os
import tempfile
import unittest
from unittest.mock import patch, Mock
import copy
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
import benchmark_runner as b


def plan():
    return {'schema_version':1,'baseline_id':'base','repetitions':2,'estimated_budget_usd':0,'retain_outputs':True,
            'candidates':[{'id':i,'provider':'local-openai','route_id':'local','model':'model-'+i,'max_output_tokens':100,'parameters':{},'compatibility_evidence':'Тестовая фикстура','estimated_max_call_usd':0} for i in ('base','other')],
            'cases':[{'id':'case','prompt':'Напиши тест.','system':'Пиши на русском.','criteria':['язык','точность'],'critical_checks':['нет ошибок']}]}


def response(*args):
    return {'model':'fixture','choices':[{'message':{'content':'Текст'},'finish_reason':'stop'}], 'usage':{'prompt_tokens':10,'completion_tokens':20}}


class Benchmark(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.state=Path(self.tmp.name)
        os.chmod(self.state,0o700)
    def tearDown(self): self.tmp.cleanup()
    def start(self,p=None,transport=response):
        p=p or plan(); pid=b.validate(p)['approval_id']; return pid,b.run(p,self.state,pid,transport)
    def ratings(self,pid):
        items=b.blind(self.state,pid)['items']; return {'plan_id':pid,'reviewer':'редактор','ratings':[{'blind_id':r['blind_id'],'scores':{'язык':5,'точность':4},'critical_pass':{'нет ошибок':True}} for r in items]}
    def test_digest_binds_content(self):
        p=plan(); x=b.validate(p); p['cases'][0]['prompt']+=' Изменение'; self.assertNotEqual(x['approval_id'],b.validate(p)['approval_id'])
    def test_approval_before_calls(self):
        f=Mock(); self.assertRaises(ValueError,b.run,plan(),self.state,'wrong',f); f.assert_not_called()
    def test_consent(self):
        p=plan(); p['retain_outputs']=False; self.assertRaises(ValueError,b.validate,p)
    def test_budget(self):
        p=plan(); p['candidates'][0].update(provider='openai',estimated_max_call_usd=1); self.assertRaises(ValueError,b.validate,p)
    def test_no_arbitrary_endpoint(self):
        p=plan(); p['candidates'][0]['url']='https://example.com'; self.assertRaises(ValueError,b.validate,p)
    def test_secret_filter(self):
        p=plan(); p['cases'][0]['prompt']='api_key=abcdefghijk123'; self.assertRaises(ValueError,b.validate,p)
    def test_settings_chat(self):
        c=plan()['candidates'][0]; c.update(provider='openai',parameters={'reasoning_effort':'high'}); self.assertEqual(b.settings(c),{'max_completion_tokens':100,'reasoning_effort':'high'})
    def test_settings_anthropic(self):
        c=plan()['candidates'][0]; c.update(provider='anthropic',max_output_tokens=2048,parameters={'thinking_budget':1024}); self.assertEqual(b.settings(c)['thinking']['budget_tokens'],1024)
        c['parameters']['temperature']=0.2; self.assertRaises(ValueError,b.settings,c)
    def test_settings_ollama(self):
        c=plan()['candidates'][0]; c.update(provider='ollama',parameters={'thinking':'high','temperature':0.4}); self.assertEqual(b.settings(c),{'options':{'num_predict':100,'temperature':0.4},'think':'high'})
    def test_missing_credential_before_calls(self):
        p=plan(); p['estimated_budget_usd']=4; p['candidates'][1].update(provider='openai',estimated_max_call_usd=1); f=Mock()
        with patch.dict(os.environ,{},clear=True): self.assertRaises(ValueError,b.run,p,self.state,b.validate(p)['approval_id'],f)
        f.assert_not_called()
    def test_repeated_plan_refused(self):
        pid,_=self.start(); f=Mock(); self.assertRaises(FileExistsError,b.run,plan(),self.state,pid,f); f.assert_not_called()
    def test_matched_blind(self):
        pid,res=self.start(); self.assertEqual(res['statuses']['completed'],4)
        items=b.blind(self.state,pid)['items']; self.assertEqual(len(items),4); self.assertNotIn('candidate_id',items[0]); self.assertNotIn('returned_model',items[0]); self.assertNotIn('usage',items[0])
        out=b.summary(self.state,pid,self.ratings(pid)); self.assertEqual([r['matched_runs'] for r in out['results']],[2,2]); self.assertEqual(out['results'][0]['mean_quality_0_5'],4.5); self.assertIsNone(out['results'][0]['estimated_cost_usd_matched'])
    def test_critical_failure(self):
        pid,_=self.start(); r=self.ratings(pid); r['ratings'][0]['critical_pass']['нет ошибок']=False; out=b.summary(self.state,pid,r); self.assertEqual(sum(x['passes'] for x in out['results']),3)
    def test_missing_rating_not_zero(self):
        pid,_=self.start(); r=self.ratings(pid); r['ratings'].pop(); out=b.summary(self.state,pid,r); self.assertEqual([x['matched_runs'] for x in out['results']],[1,1])
    def test_duplicate_rating(self):
        pid,_=self.start(); r=self.ratings(pid); r['ratings'].append(r['ratings'][0]); self.assertRaises(ValueError,b.summary,self.state,pid,r)
    def test_truncation_not_pass(self):
        def f(*a):
            x=response(); x['choices'][0]['finish_reason']='length'; return x
        pid,res=self.start(transport=f); self.assertEqual(res['statuses']['incomplete'],4); self.assertEqual(sum(x['passes'] for x in b.summary(self.state,pid,self.ratings(pid))['results']),0)
    def test_failure_no_retry(self):
        f=Mock(side_effect=ValueError('network')); pid,res=self.start(transport=f); self.assertEqual(f.call_count,1); self.assertEqual(res['statuses']['not_run'],3)
    def test_cost_stop(self):
        p=plan(); p['candidates'][0]['price_usd_per_million']={'input':1000,'output':1000}; p['candidates'][1]['price_usd_per_million']={'input':1000,'output':1000}; f=Mock(side_effect=response); pid,res=self.start(p,f); self.assertEqual(res['phase'],'stopped_cost'); self.assertEqual(f.call_count,1)
    def test_anthropic_usage(self):
        c=plan()['candidates'][0]; c.update(provider='anthropic',price_usd_per_million={'input':1,'output':5}); r=b.normalize(c,{'content':[{'type':'thinking','thinking':'not stored'},{'type':'text','text':'Ответ'}],'stop_reason':'end_turn','usage':{'input_tokens':2,'cache_read_input_tokens':3,'cache_creation_input_tokens':4,'output_tokens':10}}); self.assertEqual(r['usage']['input_tokens'],9); self.assertEqual(r['output'],'Ответ'); self.assertAlmostEqual(r['estimated_cost_usd'],59/1e6)
    def test_cloud_unknown_cost_stop(self):
        p=plan(); p['estimated_budget_usd']=4
        for c in p['candidates']: c.update(provider='openai',estimated_max_call_usd=1)
        with patch.dict(os.environ,{'OPENAI_API_KEY':'fixture'},clear=True):
            f=Mock(side_effect=response); _,res=self.start(p,f)
        self.assertEqual(res['phase'],'stopped_unknown_cost'); self.assertEqual(f.call_count,1)
    def test_real_local_http(self):
        received=[]
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                received.append((self.path,json.loads(self.rfile.read(int(self.headers['Content-Length'])))))
                self.send_response(200); self.end_headers(); self.wfile.write(json.dumps(response()).encode())
            def log_message(self,*a): pass
        server=HTTPServer(('127.0.0.1',0),Handler); thread=threading.Thread(target=server.serve_forever,daemon=True); thread.start()
        try:
            p=plan(); p['repetitions']=1
            for c in p['candidates']: c['port']=server.server_port
            _,res=self.start(p,b.post); self.assertEqual(res['statuses']['completed'],2); self.assertEqual(len(received),2); self.assertEqual(received[0][0],'/v1/chat/completions'); self.assertEqual(received[0][1]['messages'],received[1][1]['messages'])
        finally: server.shutdown(); server.server_close(); thread.join()
    def test_output_tampering(self):
        pid,_=self.start(); r=self.ratings(pid); f=self.state/'benchmark-runs'/pid/(r['ratings'][0]['blind_id']+'.txt'); f.write_text('замена'); self.assertRaises(ValueError,b.blind,self.state,pid); self.assertRaises(ValueError,b.summary,self.state,pid,r)
    def test_redirect_refused(self):
        calls=[]
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                calls.append(self.path); self.send_response(307); self.send_header('Location','/other'); self.end_headers()
            def log_message(self,*a): pass
        server=HTTPServer(('127.0.0.1',0),Handler); thread=threading.Thread(target=server.serve_forever,daemon=True); thread.start()
        try:
            with self.assertRaises(ValueError): b.post(f'http://127.0.0.1:{server.server_port}/start',{}, {})
            self.assertEqual(calls,['/start'])
        finally: server.shutdown(); server.server_close(); thread.join()
    def test_ru_asset_cases(self):
        p=plan(); p['repetitions']=1; p['cases']=json.loads((ROOT/'assets/russian-benchmark-cases.json').read_text())['cases']; self.assertEqual(b.validate(p)['calls'],14)

if __name__=='__main__': unittest.main()
