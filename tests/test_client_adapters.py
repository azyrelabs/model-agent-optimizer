import json
from pathlib import Path
from types import SimpleNamespace as NS
import sys
import tempfile
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import optimizer as o
import client_adapters as a

class Adapters(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)/'project'; self.root.mkdir(); self.state=Path(self.tmp.name)/'state'; self.state.mkdir(mode=0o700)
    def put(self,rel,text):
        p=self.root/rel; p.parent.mkdir(parents=True,exist_ok=True); p.write_bytes(text.encode()); return p
    def plan(self,rel,profile,agent,changes,model=None,**overrides):
        p=self.root/rel
        evidence={'client_version':'synthetic-fixture','checked_at':'2026-12-03T00:00:00Z','source_url':a.PROFILES[profile]['source'],'model_access_confirmed':True,'precedence_checked':True,'final_tuple_checked':True,'model':model or changes.get('model'),'allowed_values':{k:[v] for k,v in changes.items()}}
        evidence.update(overrides)
        req={'path':rel,'profile':profile,'agent':agent,'expected_sha256':o.sha(p.read_bytes()),'settings':changes,'compatibility':evidence,'backup_consent':True}
        f=Path(self.tmp.name)/'request.json'; f.write_text(json.dumps(req)); return a.prepare(NS(root=str(self.root),state=str(self.state),input=str(f)))
    def tx(self,p,cmd='apply',approve=None):
        return a.transaction(NS(root=str(self.root),state=str(self.state),id=p['id'],cmd=cmd,approve=approve if approve is not None else p['id']))
    def roundtrip(self,rel,text,profile,changes,expected):
        p=self.put(rel,text); plan=self.plan(rel,profile,'reviewer',changes); self.assertEqual(p.read_bytes(),text.encode()); self.tx(plan); self.assertEqual(p.read_bytes(),expected.encode()); self.tx(plan,'rollback-preview'); self.tx(plan,'rollback'); self.assertEqual(p.read_bytes(),text.encode())
    def test_claude_preserves_prompt_comments_crlf(self):
        self.roundtrip('.claude/agents/reviewer.md','---\r\nname: reviewer\r\nmodel: sonnet # keep\r\neffort: medium\r\ntools: Read, Grep\r\n---\r\nReview code.\r\n','claude-code',{'model':'opus','effort':'high'},'---\r\nname: reviewer\r\nmodel: "opus" # keep\r\neffort: "high"\r\ntools: Read, Grep\r\n---\r\nReview code.\r\n')
    def test_codex_preserves_tables_and_instructions(self):
        original='name = "reviewer"\nmodel = "old" # note\ndeveloper_instructions = """\nDo not edit.\n"""\n[features]\nshell_tool = false\n'
        self.roundtrip('.codex/agents/reviewer.toml',original,'codex',{'model':'new','effort':'high'},'model_reasoning_effort = "high"\n'+original.replace('"old"','"new"'))
    def test_opencode_v2_jsonc(self):
        original='{// comment\n"agents":{"reviewer":{"model":"p/old", "system":"keep",}, "other":{"model":"p/other"}}}\n'
        self.roundtrip('opencode.jsonc',original,'opencode-v2',{'model':'p/new#high'},original.replace('p/old','p/new#high'))
    def test_opencode_v1_temperature(self):
        original='{"agent":{"reviewer":{"model":"p/old","temperature":0.4}}}'
        self.roundtrip('opencode.json',original,'opencode-v1',{'model':'p/new','temperature':0.2},original.replace('p/old','p/new').replace('0.4','0.2'))
    def test_openclaw_entries_and_params(self):
        original='{"agents":{"entries":{"reviewer":{"model":"p/old","params":{"temperature":0.4}},"other":{"model":"p/other"}}}}'
        self.roundtrip('openclaw.json',original,'openclaw-entries',{'model':'p/new','temperature':0.1},original.replace('p/old','p/new').replace('0.4','0.1'))
    def test_openclaw_legacy_list(self):
        original='{"agents":{"list":[{"id":"other","model":"p/other"},{"id":"reviewer","model":"p/old","thinkingDefault":"low"}]}}'
        self.roundtrip('openclaw.json',original,'openclaw-list',{'model':'p/new','effort':'high'},original.replace('p/old','p/new').replace('"low"','"high"'))
    def test_create_missing_params(self):
        p=self.put('openclaw.json','{"agents":{"entries":{"reviewer":{"model":"p/old"}}}}'); plan=self.plan('openclaw.json','openclaw-entries','reviewer',{'temperature':0.3},model='p/old'); self.tx(plan); self.assertEqual(json.loads(p.read_bytes())['agents']['entries']['reviewer']['params']['temperature'],0.3)
    def test_unsupported_v2_temperature(self):
        self.put('opencode.json','{"agents":{"reviewer":{"model":"p/old"}}}'); self.assertRaises(ValueError,self.plan,'opencode.json','opencode-v2','reviewer',{'model':'p/new','temperature':0.1})
    def test_codex_provider_rejected(self):
        self.put('.codex/agents/r.toml','name="reviewer"\nmodel="old"\n'); self.assertRaises(ValueError,self.plan,'.codex/agents/r.toml','codex','reviewer',{'model':'new','provider':'other'})
    def test_incomplete_compatibility(self):
        self.put('opencode.json','{"agents":{"reviewer":{"model":"p/old"}}}'); self.assertRaises(ValueError,self.plan,'opencode.json','opencode-v2','reviewer',{'model':'p/new'},model_access_confirmed=False)
    def test_exact_value_evidence(self):
        self.put('opencode.json','{"agents":{"reviewer":{"model":"p/old"}}}'); self.assertRaises(ValueError,self.plan,'opencode.json','opencode-v2','reviewer',{'model':'p/new'},allowed_values={'model':['p/different']})
    def test_concurrent_edit_and_approval(self):
        p=self.put('opencode.json','{"agents":{"reviewer":{"model":"p/old"}}}'); plan=self.plan('opencode.json','opencode-v2','reviewer',{'model':'p/new'}); self.assertRaises(ValueError,self.tx,plan,approve='wrong'); self.tx(plan); p.write_text(p.read_text()+'\n'); self.assertRaises(ValueError,self.tx,plan,'rollback')
    def test_duplicate_and_json5_rejected(self):
        for text in ['{"x":1,"x":2}','{x:1}',"{'x':1}"]:
            self.assertRaises(ValueError,a.JSONC,text)
    def test_secret_config_rejected(self):
        self.put('opencode.json','{"apiKey":"placeholder","agents":{"reviewer":{"model":"p/old"}}}'); self.assertRaises(ValueError,self.plan,'opencode.json','opencode-v2','reviewer',{'model':'p/new'})
    def test_wrong_agent_rejected(self):
        self.put('opencode.json','{"agents":{"reviewer":{"model":"p/old"}}}'); self.assertRaises(ValueError,self.plan,'opencode.json','opencode-v2','other',{'model':'p/new'})
    def test_scan_detects_multiple_clients(self):
        self.put('opencode.json','{"agents":{"reviewer":{"model":"p/old"}}}'); self.put('.codex/agents/w.toml','name="writer"\nmodel="old"\n'); result=a.scan(NS(root=str(self.root))); self.assertEqual({i['agent'] for i in result['agents']},{'reviewer','writer'}); self.assertFalse(result['effective_verified'])
    def test_structured_fallback_rejected(self):
        self.put('openclaw.json','{"agents":{"entries":{"reviewer":{"model":{"primary":"p/old","fallbacks":["p/other"]}}}}}'); self.assertRaises(ValueError,self.plan,'openclaw.json','openclaw-entries','reviewer',{'model':'p/new'})
    def test_symlink_rejected(self):
        target=self.put('other.json','{}'); (self.root/'opencode.json').symlink_to(target); self.assertRaises(ValueError,self.plan,'opencode.json','opencode-v2','reviewer',{'model':'p/new'})
    def test_opencode_markdown(self):
        original='---\ndescription: review\nmodel: p/old\n---\nKeep this.\n'; self.roundtrip('.opencode/agents/reviewer.md',original,'opencode-v2',{'model':'p/new#high'},original.replace('p/old','"p/new#high"'))
    def test_history(self):
        self.put('opencode.json','{"agents":{"reviewer":{"model":"p/old"}}}'); plan=self.plan('opencode.json','opencode-v2','reviewer',{'model':'p/new'}); args=NS(root=str(self.root),state=str(self.state)); self.assertEqual(a.history(args)[0]['state'],'matches_before'); self.tx(plan); self.assertEqual(a.history(args)[0]['state'],'matches_after')

    def test_cursor_grok_preserves_readonly(self):
        original='---\nname: reviewer\nmodel: inherit\nreadonly: true\n---\nReview.\n'; self.roundtrip('.cursor/agents/reviewer.md',original,'cursor-grok',{'model':'selected-model'},original.replace('inherit','"selected-model"'))
    def test_grouped_agents_one_transaction(self):
        p=self.put('opencode.json','{"agents":{"a":{"model":"p/old"},"b":{"model":"p/old"}}}'); f=Path(self.tmp.name)/'group.json'
        selections=[]
        for name in ('a','b'):
            model='p/'+name; selections.append({'agent':name,'settings':{'model':model},'compatibility':{'client_version':'synthetic','checked_at':'2026-12-03T00:00:00Z','source_url':a.PROFILES['opencode-v2']['source'],'model_access_confirmed':True,'precedence_checked':True,'final_tuple_checked':True,'model':model,'allowed_values':{'model':[model]}}})
        f.write_text(json.dumps({'profile':'opencode-v2','path':'opencode.json','expected_sha256':o.sha(p.read_bytes()),'backup_consent':True,'selections':selections})); plan=a.prepare(NS(root=str(self.root),state=str(self.state),input=str(f))); self.assertEqual(len(plan['diff']),2); self.tx(plan); self.assertEqual(json.loads(p.read_bytes())['agents']['b']['model'],'p/b'); self.tx(plan,'rollback'); self.assertEqual(json.loads(p.read_bytes())['agents']['a']['model'],'p/old')
    def test_readonly_roo_continue(self):
        self.put('.roomodes','customModes:\n  - slug: writer\n    roleDefinition: Write docs\n'); self.put('.continue/config.yaml','name: config\nmodels:\n  - name: test-model\n    model: model-id\n    provider: local\n    roles: [chat, edit]\n'); result=a.scan(NS(root=str(self.root))); self.assertEqual({i['agent'] for i in result['agents']},{'writer','test-model'}); self.assertTrue(all(not i['write_supported'] for i in result['agents']))
    def test_backup_consent_required(self):
        p=self.put('opencode.json','{"agents":{"reviewer":{"model":"p/old"}}}'); f=Path(self.tmp.name)/'no.json'; f.write_text(json.dumps({'profile':'opencode-v2','path':'opencode.json','expected_sha256':o.sha(p.read_bytes())})); self.assertRaises(ValueError,a.prepare,NS(root=str(self.root),state=str(self.state),input=str(f)))

    def test_gigacode_provider_id_roundtrip(self):
        original='---\nname: reviewer\ndescription: Code review\nmodel: openai:old # keep\napprovalMode: plan\ntools:\n  - read_file\ndisallowedTools: [edit]\n---\nKeep instructions.\n'
        self.roundtrip('.gigacode/agents/reviewer.md',original,'gigacode-cli',{'model':'openai:new'},original.replace('openai:old','"openai:new"'))
    def test_gigacode_implicit_inherit_and_discovery(self):
        rel='.gigacode/agents/reviewer.md'; p=self.put(rel,'---\nname: reviewer\ndescription: Review\n---\nPrompt.\n'); self.put('.gigacode/settings.json','{"apiKey":"private-value"}'); result=a.scan(NS(root=str(self.root))); self.assertEqual(len(result['agents']),1); row=result['agents'][0]; self.assertEqual(row['client'],'GigaCode CLI'); self.assertEqual(row['model_selection'],'inherit'); self.assertFalse(row['effective_verified']); self.assertNotIn('private-value',json.dumps(result)); plan=self.plan(rel,'gigacode-cli','reviewer',{'model':'glm-5'}); self.tx(plan); self.assertEqual(a.frontmatter(p.read_text())[1]['model'],'glm-5')
    def test_gigacode_alias_needs_resolved_model(self):
        rel='.gigacode/agents/reviewer.md'; p=self.put(rel,'---\nname: reviewer\ndescription: Review\nmodel: glm-5\n---\nPrompt.\n'); self.assertRaises(ValueError,self.plan,rel,'gigacode-cli','reviewer',{'model':'fast'}); plan=self.plan(rel,'gigacode-cli','reviewer',{'model':'fast'},resolved_model='glm-5'); self.tx(plan); self.assertEqual(a.frontmatter(p.read_text())[1]['model'],'fast')
    def test_gigacode_unsupported_fields(self):
        rel='.gigacode/agents/reviewer.md'; self.put(rel,'---\nname: reviewer\ndescription: Review\nmodel: glm-5\n---\nPrompt.\n');
        for field,value in [('temperature',0.1),('effort','high'),('approvalMode','auto-edit'),('provider','other')]: self.assertRaises(ValueError,self.plan,rel,'gigacode-cli','reviewer',{'model':'new',field:value})
    def test_gigacode_personal_scope(self):
        self.root=self.root/'.gigacode'; self.root.mkdir(); rel='agents/reviewer.md'; p=self.put(rel,'---\nname: reviewer\ndescription: Review\nmodel: inherit\n---\nPrompt.\n'); result=a.scan(NS(root=str(self.root))); self.assertEqual([x['client'] for x in result['agents']],['GigaCode CLI']); plan=self.plan(rel,'gigacode-cli','reviewer',{'model':'openai:new'}); self.tx(plan); self.assertEqual(a.frontmatter(p.read_text())[1]['model'],'openai:new')
    def test_gigacode_reject_other_agent_locations(self):
        for rel in ('agents/reviewer.md','.claude/agents/reviewer.md','.gigacode/extensions/demo/agents/reviewer.md'):
            self.put(rel,'---\nname: reviewer\ndescription: Review\nmodel: inherit\n---\nPrompt.\n'); self.assertRaises(ValueError,self.plan,rel,'gigacode-cli','reviewer',{'model':'new'})
    def test_gigacode_missing_description_rejected(self):
        rel='.gigacode/agents/reviewer.md'; self.put(rel,'---\nname: reviewer\nmodel: inherit\n---\nPrompt.\n'); result=a.scan(NS(root=str(self.root))); self.assertEqual(result['agents'],[]); self.assertTrue(result['warnings']); self.assertRaises(ValueError,self.plan,rel,'gigacode-cli','reviewer',{'model':'new'})

if __name__=='__main__': unittest.main()
