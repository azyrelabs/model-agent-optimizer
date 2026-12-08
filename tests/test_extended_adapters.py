"""Проверки расширенных адаптеров: синтетические файлы, без обращения к клиентам."""
from pathlib import Path
from types import SimpleNamespace as NS
import json
import unittest
import test_client_adapters as helpers
import client_adapters as a
import optimizer as o
import group_transactions as g

YAML='''name: Проект
version: 1.0.0
schema: v1
models:
  - name: reviewer
    provider: ollama
    model: old # комментарий
    roles: [chat, edit]
    defaultCompletionOptions:
      temperature: 0.4 # сохранить
      topP: 0.8
      maxTokens: 2000
      contextLength: 16000
      reasoning: false
      reasoningBudgetTokens: 1000
  - name: writer
    provider: ollama
    model: other
    roles: [chat]
rules:
  - |
    Не менять инструкции.
'''
CLINE='''---
name: reviewer
description: Проверка
providerId: old-provider # комментарий
modelId: old-model
tools: [read_files]
maxIterations: 12
---
Не менять инструкции.
'''

class Extended(unittest.TestCase):
    setUp=helpers.Adapters.setUp
    put=helpers.Adapters.put
    plan=helpers.Adapters.plan
    tx=helpers.Adapters.tx
    def cplan(self,rel,changes,profile='continue-yaml',agent='reviewer',**kw):
        ev={'provider':'ollama','shared_roles_checked':True};ev.update(kw)
        return self.plan(rel,profile,agent,changes,**ev)
    def test_yaml_roundtrip_all_fields(self):
        rel='.continue/config.yaml';p=self.put(rel,YAML.replace('\n','\r\n')); old=p.read_bytes()
        plan=self.cplan(rel,{'model':'new','temperature':0.2,'top_p':0.6,'max_output_tokens':3000,'context_length':20000,'reasoning':True,'thinking_budget':1500})
        self.assertEqual(p.read_bytes(),old);self.tx(plan)
        result=a.load(p.read_bytes().decode(),'yaml'); self.assertEqual(result['models'][0]['model'],'new'); self.assertEqual(result['models'][0]['defaultCompletionOptions']['reasoning'],True); self.assertEqual(result['models'][0]['defaultCompletionOptions']['contextLength'],20000);self.assertEqual(result['models'][1]['model'],'other');self.assertIn(b'\r\n',p.read_bytes());self.assertIn('# сохранить',p.read_bytes().decode());self.tx(plan,'rollback');self.assertEqual(p.read_bytes(),old)
    def test_yaml_no_schema(self):
        rel='.continue/config.yaml';self.put(rel,YAML.replace('schema: v1\n',''));self.assertRaises(ValueError,self.cplan,rel,{'model':'new'})
    def test_yaml_hub_not_writable(self):
        self.put('.continue/config.yaml',YAML+''); p=self.root/'.continue/config.yaml';p.write_text(YAML.replace('  - name: writer\n    provider: ollama\n    model: other\n    roles: [chat]','  - uses: account/model'))
        rows=a.scan(NS(root=self.root))['agents'];self.assertEqual({r['agent'] for r in rows},{'reviewer','account/model'});self.assertFalse(next(r for r in rows if r['agent']=='account/model')['write_supported'])
        self.assertRaises(ValueError,self.cplan,'.continue/config.yaml',{'model':'new'},agent='account/model')
    def test_shared_roles_confirmation(self):
        rel='.continue/config.yaml';self.put(rel,YAML);self.assertRaises(ValueError,self.cplan,rel,{'model':'new'},shared_roles_checked=False)
    def test_provider_confirmation(self):
        rel='.continue/config.yaml';self.put(rel,YAML);self.assertRaises(ValueError,self.cplan,rel,{'model':'new'},provider='openai')
    def test_no_provider_change_continue(self):
        rel='.continue/config.yaml';self.put(rel,YAML);self.assertRaises(ValueError,self.cplan,rel,{'model':'new','provider':'openai'})
    def test_yaml_existing_only(self):
        rel='.continue/config.yaml';self.put(rel,YAML.replace('      temperature: 0.4 # сохранить\n',''));self.assertRaises(ValueError,self.cplan,rel,{'model':'new','temperature':0.2})
    def test_yaml_rejects_duplicate_and_alias(self):
        rel='.continue/config.yaml'
        for extra in ('    model: duplicate\n','    another: &x [chat]\n'):
            self.put(rel,YAML.replace('    model: old # комментарий\n','    model: old # комментарий\n'+extra));self.assertRaises(ValueError,self.cplan,rel,{'model':'new'})
    def test_yaml_range_and_boolean(self):
        rel='.continue/config.yaml';self.put(rel,YAML)
        for k,v in [('temperature',1.5),('reasoning',1),('thinking_budget',0),('context_length',True),('top_p',-0.1)]:self.assertRaises(ValueError,self.cplan,rel,{'model':'new',k:v})
    def test_yaml_duplicate_model_names(self):
        rel='.continue/config.yaml';self.put(rel,YAML.replace('name: writer','name: reviewer'));self.assertRaises(ValueError,self.cplan,rel,{'model':'new'});self.assertTrue(all(not r['write_supported'] for r in a.scan(NS(root=self.root))['agents']))
    def test_json_legacy_title_and_add_options(self):
        rel='.continue/config.json';original='{"models":[{"title":"reviewer","provider":"ollama","model":"old"}],"completionOptions":{"temperature":0.6}}\n';p=self.put(rel,original)
        plan=self.cplan(rel,{'model':'new','temperature':0.1,'max_output_tokens':2000},profile='continue-json');self.tx(plan);d=json.loads(p.read_bytes());self.assertEqual(d['models'][0]['completionOptions'],{'temperature':0.1,'maxTokens':2000});self.assertEqual(d['completionOptions'],{'temperature':0.6});self.tx(plan,'rollback');self.assertEqual(p.read_text(),original)
    def test_continue_autodetect_or_secret_rejected(self):
        rel='.continue/config.yaml'
        for text in (YAML.replace('model: old','model: AUTODETECT'),YAML.replace('model: old','apiKey: example-secret\n    model: old')):
            self.put(rel,text);self.assertRaises(ValueError,self.cplan,rel,{'model':'new'})
    def test_global_continue_scope(self):
        self.root=self.root/'.continue';self.root.mkdir();rel='config.yaml';p=self.put(rel,YAML);self.assertEqual(len(a.scan(NS(root=self.root))['agents']),2);plan=self.cplan(rel,{'model':'new'});self.tx(plan);self.assertIn('"new"',p.read_text())
    def test_unrelated_root_refused(self):
        self.put('config.yaml',YAML);self.assertRaises(ValueError,self.cplan,'config.yaml',{'model':'new'})
        self.put('agents/reviewer.yml',CLINE);self.assertRaises(ValueError,self.plan,'agents/reviewer.yml','cline-sdk','reviewer',{'model':'new'},provider='old-provider')
    def test_cline_yaml_and_squad_roundtrip(self):
        for profile,ext in [('cline-sdk','yml'),('cline-squad','md')]:
            rel=f'.cline/agents/reviewer.{ext}';p=self.put(rel,CLINE);plan=self.plan(rel,profile,'reviewer',{'model':'new-model','provider':'new-provider'},provider='new-provider');self.tx(plan);self.assertIn('providerId: "new-provider" # комментарий',p.read_text());self.assertIn('tools: [read_files]',p.read_text());self.assertIn('Не менять инструкции.',p.read_text());self.tx(plan,'rollback');self.assertEqual(p.read_text(),CLINE)
    def test_cline_requires_provider_and_description(self):
        rel='.cline/agents/reviewer.yaml';self.put(rel,CLINE);self.assertRaises(ValueError,self.plan,rel,'cline-sdk','reviewer',{'model':'new-model'});self.put(rel,CLINE.replace('description: Проверка\n',''));self.assertRaises(ValueError,self.plan,rel,'cline-sdk','reviewer',{'model':'new-model'},provider='old-provider')
    def test_cline_unsupported_fields(self):
        rel='.cline/agents/reviewer.yaml';self.put(rel,CLINE);self.assertRaises(ValueError,self.plan,rel,'cline-sdk','reviewer',{'model':'new','effort':'high'},provider='old-provider')
    def test_cline_scan_and_private_scope(self):
        self.root=self.root/'.cline';self.root.mkdir();self.put('agents/reviewer.yml',CLINE);self.put('data/settings/agents/writer.md',CLINE.replace('name: reviewer','name: writer'));self.put('data/teams/private.yaml',CLINE.replace('name: reviewer','name: private'));rows=a.scan(NS(root=self.root))['agents'];self.assertEqual({r['agent'] for r in rows},{'reviewer','writer'});self.assertEqual({r['profile_hint'] for r in rows},{'cline-sdk','cline-squad'})
    def test_mixed_group(self):
        rel='.continue/config.yaml';p=self.put(rel,YAML);q=self.put('.cline/agents/reviewer.yml',CLINE)
        aa=self.cplan(rel,{'model':'new'});bb=self.plan('.cline/agents/reviewer.yml','cline-sdk','reviewer',{'model':'new'},provider='old-provider')
        f=Path(self.tmp.name)/'group.json';f.write_text(json.dumps({'backup_consent':True,'plans':[{'kind':'adapter','id':aa['id']},{'kind':'adapter','id':bb['id']}]}));gid=g.dispatch(NS(cmd='prepare',root=self.root,state=self.state,input=f))['id'];g.dispatch(NS(cmd='apply',root=self.root,state=self.state,id=gid,approve=gid));self.assertIn('"new"',p.read_text());self.assertIn('"new"',q.read_text());g.dispatch(NS(cmd='rollback',root=self.root,state=self.state,id=gid,approve=gid));self.assertEqual(p.read_text(),YAML);self.assertEqual(q.read_text(),CLINE)
    def test_global_claude_codex_scan(self):
        for directory,filename,text,client in [('.claude','reviewer.md',CLINE.replace('modelId: old-model','model: old-model'),'Claude Code'),('.codex','reviewer.toml','name="reviewer"\nmodel="old"\n','Codex')]:
            sub=self.root/directory;sub.mkdir();d=sub/'agents';d.mkdir();(d/filename).write_text(text);rows=a.scan(NS(root=sub))['agents'];self.assertEqual([r['client'] for r in rows],[client])
