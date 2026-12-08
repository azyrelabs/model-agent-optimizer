"""Сквозные сценарии через CLI на временных файлах; никаких платных вызовов."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'scripts'
sys.path.insert(0, str(SCRIPTS))
import optimizer as o
import client_adapters as ca


class ReleaseIntegration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.root = self.base / 'project'
        self.root.mkdir()
        self.state = self.base / 'state'
        self.state.mkdir(mode=0o700)

    def file(self, name, data):
        path = self.base / name
        path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
        return path

    def cli(self, script, command, fail=False, **kwargs):
        args = [sys.executable, str(SCRIPTS / script), command]
        for k, v in kwargs.items():
            args += ['--' + k.replace('_', '-'), str(v)]
        p = subprocess.run(args, cwd=self.root, capture_output=True, encoding='utf-8', timeout=30)
        self.assertEqual(p.returncode, 1 if fail else 0, (args, p.stdout, p.stderr))
        result = json.loads(p.stdout)
        if fail:
            self.assertIn('error', result)
        return result

    def agent(self, client, name, model):
        p = self.root / ('.' + client) / 'agents' / (name + '.md')
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f'---\nname: {name}\ndescription: "Работа над книгой"\nmodel: "{model}" # сохранить\n---\n# Инструкции\nПиши на русском; соблюдай канон.\n', encoding='utf-8')
        return p

    def adapter_plan(self, path, profile, name, model):
        evidence = {'client_version':'synthetic-fixture', 'checked_at':o.now().isoformat(),
                    'model_access_confirmed':True, 'precedence_checked':True, 'final_tuple_checked':True,
                    'source_url':ca.PROFILES[profile]['source'], 'model':model, 'allowed_values':{'model':[model]}}
        req = {'path':str(path.relative_to(self.root)), 'profile':profile, 'agent':name,
               'settings':{'model':model}, 'compatibility':evidence, 'backup_consent':True,
               'expected_sha256':hashlib.sha256(path.read_bytes()).hexdigest()}
        return self.cli('client_adapters.py','prepare',root=self.root,state=self.state,input=self.file(name+'-request.json',req))

    @unittest.skipUnless(os.name=='posix','Групповая блокировка требует POSIX')
    def test_inventory_to_selection_to_group_and_rollback(self):
        system = json.loads((ROOT/'assets/system-optimization-example.json').read_text(encoding='utf-8'))
        # Синтетическая совместимость: настройки GigaCode ограничены моделью.
        for agent in system['agents']:
            for candidate in agent['candidates']:
                candidate['settings'] = {}
        # Увеличенный синтетический бюджет позволяет оптимуму изменить оба файла.
        system['pools'][0]['limits']={'normal':200,'peak':200}
        ids = {a['id']:{c['id']:c['model_id'] for c in a['candidates']} for a in system['agents']}
        paths = {a['id']:self.agent('gigacode',a['id'],ids[a['id']][a['baseline']]) for a in system['agents']}
        before = {name:p.read_bytes() for name,p in paths.items()}
        scan = self.cli('client_adapters.py','scan',root=self.root)
        self.assertEqual({a['agent'] for a in scan['agents']},set(paths))
        self.assertFalse(scan['effective_verified'])
        snapshots=[]
        for route in sorted({c['route_id'] for a in system['agents'] for c in a['candidates']}):
            models=[c['model_id'] for a in system['agents'] for c in a['candidates'] if c['route_id']==route]
            snapshots.append(self.cli('model_registry.py','import-client',provider='fixture',route=route,
                                      input=self.file(route+'.json',{'client':'GigaCode fixture','models':models})))
        reg=self.cli('model_registry.py','registry',input=self.file('snapshots.json',snapshots))
        self.assertTrue(reg['requires_current_access_confirmation'])
        self.assertTrue(all(c['access_status']=='unknown' for r in reg['routes'] for c in r['models']))
        # Только фикстура моделирует последующее отдельное подтверждение доступа.
        system_path=self.file('system.json',system)
        solved=self.cli('system_optimizer.py','solve',input=system_path)
        selected=solved['recommendations']['quality']['selection']
        self.assertTrue(self.cli('system_optimizer.py','simulate',input=system_path,selection=self.file('selection.json',selected))['feasible'])
        refs=[]
        for name,path in paths.items():
            if selected[name]!=next(a['baseline'] for a in system['agents'] if a['id']==name):
                plan=self.adapter_plan(path,'gigacode-cli',name,ids[name][selected[name]])
                refs.append({'kind':'adapter','id':plan['id']})
        self.assertEqual(len(refs),2)
        group=self.cli('group_transactions.py','prepare',root=self.root,state=self.state,input=self.file('group.json',{'backup_consent':True,'plans':refs}))
        self.assertEqual({name:p.read_bytes() for name,p in paths.items()},before)
        gid=group['id']
        self.cli('group_transactions.py','apply',fail=True,root=self.root,state=self.state,id=gid,approve='wrong')
        self.assertEqual({name:p.read_bytes() for name,p in paths.items()},before)
        self.assertEqual(self.cli('group_transactions.py','apply',root=self.root,state=self.state,id=gid,approve=gid)['status'],'committed')
        after=self.cli('client_adapters.py','scan',root=self.root)
        self.assertEqual({a['agent']:a['declared_settings']['model'] for a in after['agents']},{name:ids[name][c] for name,c in selected.items()})
        for name,p in paths.items():
            self.assertEqual(p.read_bytes().split(b'---',2)[-1],before[name].split(b'---',2)[-1])
        self.cli('client_adapters.py','rollback',fail=True,root=self.root,state=self.state,id=refs[0]['id'],approve=refs[0]['id'])
        self.cli('group_transactions.py','rollback-preview',root=self.root,state=self.state,id=gid)
        self.assertEqual(self.cli('group_transactions.py','rollback',root=self.root,state=self.state,id=gid,approve=gid)['status'],'rolled_back')
        self.assertEqual({name:p.read_bytes() for name,p in paths.items()},before)

    @unittest.skipUnless(os.name=='posix','Проверка прав POSIX')
    def test_single_adapter_refuses_changed_permissions(self):
        p=self.agent('gigacode','writer','old')
        p.chmod(0o640)
        plan=self.adapter_plan(p,'gigacode-cli','writer','new')
        before=p.read_bytes(); p.chmod(0o600)
        self.cli('client_adapters.py','apply',fail=True,root=self.root,state=self.state,id=plan['id'],approve=plan['id'])
        self.assertEqual(p.read_bytes(),before)
        self.assertEqual(p.stat().st_mode & 0o777,0o600)

    @unittest.skipUnless(os.name=='posix','Проверка прав POSIX')
    def test_single_json_refuses_changed_permissions(self):
        p=self.root/'custom.json'; p.write_text('{"model":"old"}',encoding='utf-8'); p.chmod(0o640)
        before=p.read_bytes()
        req={'path':p.name,'expected_sha256':o.sha(before),'edits':[{'path':'/model','value':'new'}]}
        plan=self.cli('optimizer.py','prepare',root=self.root,state=self.state,input=self.file('req.json',req))
        p.chmod(0o600)
        self.cli('optimizer.py','apply',fail=True,root=self.root,state=self.state,id=plan['id'],approve=plan['id'])
        self.assertEqual(p.read_bytes(),before)

    def test_benchmark_cli_local_http_to_blind_review(self):
        requests=[]
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                requests.append(body)
                result={'model':body['model'],'choices':[{'message':{'content':'Русский текст.'},'finish_reason':'stop'}], 'usage':{'prompt_tokens':12,'completion_tokens':8}}
                self.send_response(200); self.end_headers(); self.wfile.write(json.dumps(result,ensure_ascii=False).encode())
            def log_message(self,*a): pass
        server=HTTPServer(('127.0.0.1',0),Handler)
        thread=threading.Thread(target=server.serve_forever,daemon=True); thread.start()
        try:
            plan={'schema_version':1,'baseline_id':'base','repetitions':1,'estimated_budget_usd':0,'retain_outputs':True,
                  'candidates':[{'id':i,'provider':'local-openai','route_id':'local','model':'fixture-'+i,'port':server.server_port,'max_output_tokens':100,'parameters':{},'compatibility_evidence':'Синтетический HTTP-сервер','estimated_max_call_usd':0} for i in ('base','other')],
                  'cases':[{'id':'case','prompt':'Напиши короткий абзац.','system':'Пиши на русском.','criteria':['язык'],'critical_checks':['нет ошибок']}]}
            pf=self.file('benchmark.json',plan)
            pid=self.cli('benchmark_runner.py','preview',plan=pf)['approval_id']
            self.cli('benchmark_runner.py','run',fail=True,plan=pf,state=self.state,approve='wrong')
            self.assertEqual(requests,[])
            run=self.cli('benchmark_runner.py','run',plan=pf,state=self.state,approve=pid)
            self.assertEqual(run['statuses']['completed'],2)
            self.assertEqual(requests[0]['messages'],requests[1]['messages'])
            items=self.cli('benchmark_runner.py','blind',state=self.state,id=pid)['items']
            self.assertTrue(all('candidate_id' not in x for x in items))
            review={'plan_id':pid,'reviewer':'fixture','ratings':[{'blind_id':x['blind_id'],'scores':{'язык':5},'critical_pass':{'нет ошибок':True}} for x in items]}
            result=self.cli('benchmark_runner.py','summary',state=self.state,id=pid,review=self.file('ratings.json',review))
            self.assertEqual([x['matched_runs'] for x in result['results']],[1,1])
            self.assertEqual([x['passes'] for x in result['results']],[1,1])
        finally:
            server.shutdown(); server.server_close(); thread.join()

    def test_all_entrypoints_help(self):
        for p in sorted(SCRIPTS.glob('*.py')):
            with self.subTest(script=p.name):
                result=subprocess.run([sys.executable,str(p),'--help'],cwd=self.root,capture_output=True,encoding='utf-8',timeout=10)
                self.assertEqual(result.returncode,0,result.stderr)
                self.assertIn('Использование:',result.stdout)

if __name__=='__main__': unittest.main()
