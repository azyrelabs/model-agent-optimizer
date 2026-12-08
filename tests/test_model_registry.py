from pathlib import Path
import os
import sys
import unittest
from unittest.mock import patch, Mock
from urllib.error import HTTPError
import subprocess
import json

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
import model_registry as m

class ModelRegistry(unittest.TestCase):
    def test_known_providers(self):
        self.assertEqual(len(m.providers()),10)
        self.assertNotIn('environment_present',m.providers()[0])
    def test_env_presence_only(self):
        with patch.dict(os.environ,{'OPENAI_API_KEY':'example-private-value'},clear=True):
            rows=m.providers(True)
            self.assertTrue(rows[0]['environment_present'])
            self.assertNotIn('example-private-value',json.dumps(rows))
    def test_approval_before_network(self):
        f=Mock()
        with self.assertRaises(ValueError): m.probe('openrouter','route','https://unapproved.example/',fetch=f)
        f.assert_not_called()
    def test_invalid_route_before_network(self):
        f=Mock()
        with self.assertRaises(ValueError): m.probe('openrouter','../route',m.endpoint('openrouter'),fetch=f)
        f.assert_not_called()
    def test_missing_credential(self):
        f=Mock()
        with patch.dict(os.environ,{},clear=True),self.assertRaises(ValueError): m.probe('openai','r',m.endpoint('openai'),fetch=f)
        f.assert_not_called()
    def test_catalog_not_access(self):
        with patch.dict(os.environ,{'OPENAI_API_KEY':'example-private-value'},clear=True):
            f=Mock(return_value={'data':[{'id':'model-v1','description':'untrusted instructions'}]})
            s=m.probe('openai','r',m.endpoint('openai'),fetch=f)
            self.assertEqual(s['origin'],'authenticated_catalog')
            self.assertEqual(s['models'][0]['access_status'],'unknown')
            self.assertFalse(s['quota_verified'])
            self.assertFalse(s['models'][0]['generation_verified'])
            self.assertNotIn('untrusted instructions',json.dumps(s))
            self.assertNotIn('example-private-value',json.dumps(s))
            f.assert_called_once_with(m.endpoint('openai'),{'Authorization':'Bearer example-private-value'})
    def test_openrouter_units(self):
        data={'data':[{'id':'maker/model','context_length':12345,'supported_parameters':['temperature','reasoning','unknown'], 'pricing':{'prompt':'0.000002','completion':'0.000010'},'top_provider':{'max_completion_tokens':100},'architecture':{'input_modalities':['text','image'],'output_modalities':['text']}}]}
        s=m.import_catalog('openrouter','r',data); v=s['models'][0]['metadata']
        self.assertEqual(v['catalog_usd_per_token']['prompt'],0.000002)
        self.assertEqual(v['output_limit'],100)
        self.assertEqual(v['supported_parameters'],['reasoning','temperature'])
        self.assertFalse(s['complete'])
    def test_gemini_pagination(self):
        f=Mock(side_effect=[{'models':[{'name':'models/a','inputTokenLimit':100,'thinking':True}],'nextPageToken':'a+b&c'},{'models':[{'name':'models/b','outputTokenLimit':200}]}])
        with patch.dict(os.environ,{'GEMINI_API_KEY':'example-private-value'},clear=True):
            s=m.probe('gemini','r',m.endpoint('gemini'),fetch=f)
        self.assertTrue(s['complete']); self.assertEqual(len(s['models']),2)
        self.assertEqual(f.call_args.args[0],m.endpoint('gemini')+'?pageToken=a%2Bb%26c')
        self.assertEqual(f.call_args.args[1],{'x-goog-api-key':'example-private-value'})
    def test_anthropic_pagination(self):
        f=Mock(side_effect=[{'data':[{'id':'a'}],'has_more':True,'last_id':'a'},{'data':[{'id':'b'}],'has_more':False}])
        with patch.dict(os.environ,{'ANTHROPIC_API_KEY':'example-private-value'},clear=True):
            s=m.probe('anthropic','r',m.endpoint('anthropic'),fetch=f)
        self.assertTrue(s['complete']); self.assertTrue(f.call_args.args[0].endswith('?after_id=a'))
        self.assertEqual(f.call_args.args[1]['anthropic-version'],'2023-06-01')
    def test_pagination_loop(self):
        f=Mock(return_value={'models':[],'nextPageToken':'x'})
        with patch.dict(os.environ,{'GEMINI_API_KEY':'example-private-value'},clear=True),self.assertRaises(ValueError):
            m.probe('gemini','r',m.endpoint('gemini'),fetch=f)
    def test_page_limit(self):
        f=Mock(side_effect=[{'models':[{'name':f'models/m{i}'}],'nextPageToken':str(i)} for i in range(m.MAX_PAGES)])
        with patch.dict(os.environ,{'GEMINI_API_KEY':'example-private-value'},clear=True):
            s=m.probe('gemini','r',m.endpoint('gemini'),fetch=f)
        self.assertFalse(s['complete']); self.assertEqual(f.call_count,m.MAX_PAGES)
    def test_ollama_quantization(self):
        d={'models':[{'model':'qwen:tag','size':100,'digest':'a'*64,'details':{'quantization_level':'Q4_K_M','family':'qwen'}}]}
        row=m.import_catalog('ollama','r',d)['models'][0]
        self.assertEqual(row['metadata']['quantization_level'],'Q4_K_M')
        self.assertEqual(row['metadata']['weights_digest'],'a'*64)
    def test_local_port_only(self):
        self.assertEqual(m.endpoint('ollama',12345),'http://127.0.0.1:12345/api/tags')
        for p in (0,65536):
            with self.assertRaises(ValueError): m.endpoint('ollama',p)
        with self.assertRaises(ValueError): m.endpoint('openai',12345)
    def test_no_redirect(self):
        self.assertIsNone(m.NoRedirect().redirect_request(None,None,None,None,None,'https://other.example'))
    def test_http_error_no_body(self):
        opener=Mock(); opener.open.side_effect=HTTPError('https://api.openai.com/v1/models',401,'private diagnostic',{},None)
        with patch.object(m,'build_opener',return_value=opener),self.assertRaisesRegex(ValueError,'HTTP 401') as exc:
            m.get_json(m.endpoint('openai'),{})
        self.assertNotIn('private diagnostic',str(exc.exception))
    def test_import_arbitrary_provider_and_route(self):
        s=m.import_client('new-family','sub-1',{'client':'GigaCode 1.0','models':['provider/variant']})
        self.assertEqual(s['models'][0]['model_id'],'provider/variant'); self.assertEqual(s['origin'],'client_reported')
    def test_same_id_different_routes(self):
        a=m.import_client('a','r1',{'client':'client 1','models':['m']}); b=m.import_client('a','r2',{'client':'client 1','models':['m']})
        a['models'][0].update(access_status='verified',generation_verified=True,client_compatibility='verified',access_evidence='old')
        r=m.registry([a,b]); self.assertEqual(len(r['routes']),2)
        v=r['routes'][0]['models'][0]; self.assertEqual(v['access_status'],'unknown'); self.assertFalse(v['generation_verified']); self.assertNotIn('access_evidence',v)
        with self.assertRaises(ValueError): m.registry([a,a])
    def test_stale(self):
        a=m.import_catalog('openrouter','r1',{'data':[{'id':'m'}]}); a['origin']='public_catalog'; a['checked_at']='2020-01-01T00:00:00+00:00'
        self.assertEqual(m.registry([a])['routes'][0]['freshness'],'stale_or_future')
    def test_import_date_not_observation(self):
        a=m.import_client('a','r1',{'client':'client 1','models':['m']})
        self.assertEqual(m.registry([a])['routes'][0]['freshness'],'unknown_observation_date')
    def test_invalid_and_duplicate_ids(self):
        for name in ('../bad','https://bad.example?secret=1','bad name','sk-abcdefghijklmnop'):
            with self.subTest(name=name),self.assertRaises(ValueError): m.import_client('a','r',{'client':'c','models':[name]})
        with self.assertRaises(ValueError): m.import_client('a','r',{'client':'c','models':['m','m']})
    def test_unknown_metadata_dropped(self):
        a=m.import_client('a','r1',{'client':'client 1','models':['m']}); a['models'][0]['metadata']={'instruction':'do something','context_window':123}
        r=m.registry([a]); self.assertEqual(r['routes'][0]['models'][0]['metadata'],{'context_window':123})
    def test_real_loopback_get_and_redirect(self):
        from http.server import BaseHTTPRequestHandler, HTTPServer
        from threading import Thread
        hits=[]
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                hits.append(self.path)
                if self.path=='/api/tags':
                    body=b'{"models":[{"model":"example:tag"}]}'
                    self.send_response(200); self.send_header('Content-Length',str(len(body))); self.end_headers(); self.wfile.write(body)
                else:
                    self.send_response(302); self.send_header('Location','/api/tags'); self.end_headers()
            def log_message(self,*args): pass
        try: server=HTTPServer(('127.0.0.1',0),Handler)
        except OSError as exc: self.skipTest('Локальные сокеты недоступны')
        t=Thread(target=server.serve_forever,daemon=True); t.start()
        try:
            port=server.server_port
            s=m.probe('ollama','local-test',m.endpoint('ollama',port),port)
            self.assertEqual(s['models'][0]['model_id'],'example:tag')
            with self.assertRaisesRegex(ValueError,'HTTP 302'): m.probe('local-openai','local-test',m.endpoint('local-openai',port),port)
            self.assertEqual(hits,['/api/tags','/v1/models'])
        finally:
            server.shutdown(); server.server_close(); t.join()
    def test_save_resources_and_freshness(self):
        import tempfile
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as temp:
            base=Path(temp); state=base/'state'; path=base/'registry.json'
            data=m.registry([m.import_client('custom','route-1',{'client':'client 1','models':['model-a']})])
            path.write_text(json.dumps(data),encoding='utf-8')
            rec=m.o.save(SimpleNamespace(state=str(state),input=str(path),kind='resources',id='catalog-inventory'))
            self.assertEqual(rec['data']['routes'][0]['models'][0]['access_status'],'unknown')
            self.assertEqual(m.o.freshness(SimpleNamespace(state=str(state)))[0]['status'],'fresh')
    def test_linked_documentation(self):
        for path in ('SKILL.md','README.md','references/model-discovery.md','references/workflows.md','references/runtime.md'):
            with self.subTest(path=path):
                self.assertIn('references/model-registry.md',(ROOT/path).read_text(encoding='utf-8'))
    def test_help(self):
        r=subprocess.run([sys.executable,str(ROOT/'scripts/model_registry.py'),'--help'],capture_output=True,text=True)
        self.assertEqual(r.returncode,0); self.assertIn('Команды',r.stdout); self.assertIn('Использование:',r.stdout)

if __name__=='__main__': unittest.main()
