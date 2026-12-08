"""Испытания многофайловой записи на временных проектах, без реальных клиентов."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS))
import optimizer as o
import group_transactions as g
import client_adapters as ca


@unittest.skipUnless(os.name == 'posix', 'Групповая блокировка требует POSIX')
class GroupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.state = self.root / 'state'
        self.paths = [self.root / 'a.json', self.root / '.claude/agents/b.md']
        self.paths[1].parent.mkdir(parents=True)
        self.paths[0].write_text('{"model":"old"}\n')
        self.paths[1].write_text('---\nname: b\ndescription: "Редактор"\nmodel: old\n---\n# Инструкции\nНе менять текст.\n')
        self.paths[1].chmod(0o640)
        self.before = [p.read_bytes() for p in self.paths]
        req = self.input({'path':'a.json','expected_sha256':o.sha(self.before[0]),'edits':[{'path':'/model','value':'new'}]})
        a = o.prepare(self.args('prepare', input=req))
        ev = {'client_version':'synthetic','checked_at':'2026-12-03T00:00:00Z','model_access_confirmed':True,'precedence_checked':True,'final_tuple_checked':True,'source_url':'https://example.org/docs','model':'new','allowed_values':{'model':['new']}}
        req = self.input({'path':'.claude/agents/b.md','profile':'claude-code','expected_sha256':o.sha(self.before[1]),'backup_consent':True,'agent':'b','settings':{'model':'new'},'compatibility':ev})
        b = ca.prepare(self.args('prepare', input=req))
        self.refs = [{'kind':'json','id':a['id']},{'kind':'adapter','id':b['id']}]
        self.after = [o.read(self.state / d / (r['id']+'.json'))['after_text'].encode() for d,r in zip(('transactions','adapter-transactions'),self.refs)]

    def input(self, value):
        p = self.root / 'input.json'; p.write_text(json.dumps(value)); return p

    def args(self, cmd, **kw):
        return SimpleNamespace(cmd=cmd, root=self.root, state=self.state, **kw)

    def run_group(self, cmd, **kw):
        return g.dispatch(self.args(cmd, **kw))

    def prepare(self):
        return self.run_group('prepare',input=self.input({'backup_consent':True,'plans':self.refs}))['id']

    def apply(self, gid):
        return self.run_group('apply', id=gid, approve=gid)

    def assert_files(self, expected):
        self.assertEqual([p.read_bytes() for p in self.paths], expected)
        self.assertEqual(self.paths[1].stat().st_mode & 0o777, 0o640)

    def test_group_roundtrip_and_confirmation(self):
        gid = self.prepare(); self.assert_files(self.before)
        self.assertEqual(len(self.run_group('preview',id=gid)['files']),2)
        with self.assertRaises(ValueError): self.run_group('apply',id=gid,approve='wrong')
        self.assert_files(self.before)
        self.assertEqual(self.apply(gid)['status'],'committed'); self.assert_files(self.after)
        self.assertEqual(self.run_group('rollback-preview',id=gid)['direction'],'rollback')
        with self.assertRaises(ValueError): self.run_group('rollback',id=gid,approve='wrong')
        self.assert_files(self.after)
        self.assertEqual(self.run_group('rollback',id=gid,approve=gid)['status'],'rolled_back'); self.assert_files(self.before)
        self.assertEqual(self.run_group('history')[0]['phase'],'rolled_back')

    def test_committed_components_cannot_be_rolled_back_individually(self):
        gid=self.prepare(); self.apply(gid)
        for ref,fn in zip(self.refs,(o.transaction,ca.transaction)):
            with self.assertRaisesRegex(ValueError,'групповой откат'):
                fn(self.args('rollback',id=ref['id'],approve=ref['id']))
        self.assert_files(self.after)
        self.run_group('rollback',id=gid,approve=gid)
        self.assert_files(self.before)

    def test_permission_conflict_before_group_prepare(self):
        self.paths[1].chmod(0o600)
        with self.assertRaisesRegex(ValueError,'Права файла изменились'):
            self.prepare()
        self.assertEqual([p.read_bytes() for p in self.paths],self.before)

    def test_preflight_all_before_write(self):
        gid=self.prepare(); self.paths[1].write_text('external')
        with self.assertRaises(ValueError): self.apply(gid)
        self.assertEqual(self.paths[0].read_bytes(),self.before[0]); self.assertEqual(self.paths[1].read_text(),'external')
        self.assertEqual(self.run_group('history')[0]['phase'],'prepared')

    def test_permissions_conflict(self):
        gid=self.prepare(); self.paths[1].chmod(0o600)
        with self.assertRaises(ValueError): self.apply(gid)
        self.assertEqual(self.paths[0].read_bytes(),self.before[0])

    def test_duplicate_and_missing_consent(self):
        for data in ({'plans':self.refs},{'plans':self.refs+[self.refs[0]],'backup_consent':True}):
            with self.assertRaises(ValueError): self.run_group('prepare',input=self.input(data))
        self.assert_files(self.before)

    def test_failure_compensates(self):
        gid=self.prepare(); original=o.atomic
        def fail(p,b,mode=0o600):
            if p==self.paths[1] and b==self.after[1]: raise OSError('synthetic')
            return original(p,b,mode)
        with patch.object(o,'atomic',side_effect=fail), self.assertRaises(ValueError): self.apply(gid)
        self.assert_files(self.before)
        self.assertEqual(self.run_group('history')[0]['phase'],'aborted')

    def crash(self,gid,cmd='apply'):
        # Реальное завершение дочернего процесса ПОСЛЕ замены первого файла,
        # до записи следующего намерения; finally и компенсация не выполняются.
        code = '''import sys,os
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0,sys.argv[1]); import group_transactions as g, optimizer as o
root,state,gid,cmd=sys.argv[2:]; original=o.atomic
def crash(p,b,mode=0o600):
    original(p,b,mode)
    if p==Path(root)/'a.json': os._exit(73)
o.atomic=crash
g.dispatch(SimpleNamespace(root=root,state=state,id=gid,cmd=cmd,approve=gid))
'''
        proc=subprocess.run([sys.executable,'-c',code,str(SCRIPTS),str(self.root),str(self.state),gid,cmd],capture_output=True,text=True)
        self.assertEqual(proc.returncode,73,proc.stdout+proc.stderr)

    def test_process_exit_and_recover(self):
        gid=self.prepare(); self.crash(gid)
        self.assertEqual(self.paths[0].read_bytes(),self.after[0]); self.assertEqual(self.paths[1].read_bytes(),self.before[1])
        self.assertEqual(self.run_group('history')[0]['phase'],'running')
        with self.assertRaises(ValueError): ca.transaction(self.args('apply',id=self.refs[1]['id'],approve=self.refs[1]['id']))
        with self.assertRaises(ValueError): o.transaction(self.args('rollback',id=self.refs[0]['id'],approve=self.refs[0]['id']))
        preview=self.run_group('recover-preview',id=gid); self.assertEqual(len(preview['files']),1)
        with self.assertRaises(ValueError): self.run_group('recover',id=gid,approve=gid)
        self.assertEqual(self.run_group('recover',id=gid,approve=preview['approval_id'])['status'],'aborted'); self.assert_files(self.before)

    def test_recovery_conflict_preserves_external(self):
        gid=self.prepare(); self.crash(gid)
        preview=self.run_group('recover-preview',id=gid)
        self.paths[1].write_text('external')
        with self.assertRaises(ValueError): self.run_group('recover',id=gid,approve=preview['approval_id'])
        self.assertEqual(self.paths[0].read_bytes(),self.after[0]); self.assertEqual(self.paths[1].read_text(),'external')
        self.assertEqual(self.run_group('history')[0]['phase'],'running')

    def test_crash_in_rollback_restores_applied_state(self):
        gid=self.prepare(); self.apply(gid); self.crash(gid,'rollback')
        preview=self.run_group('recover-preview',id=gid)
        self.assertEqual(self.run_group('recover',id=gid,approve=preview['approval_id'])['status'],'committed'); self.assert_files(self.after)
        self.run_group('rollback',id=gid,approve=gid); self.assert_files(self.before)

    def test_rollback_conflict_no_partial_write(self):
        gid=self.prepare(); self.apply(gid); self.paths[1].write_text('external')
        with self.assertRaises(ValueError): self.run_group('rollback',id=gid,approve=gid)
        self.assertEqual(self.paths[0].read_bytes(),self.after[0]); self.assertEqual(self.paths[1].read_text(),'external')

    def test_lock(self):
        gid=self.prepare()
        with o.project_lock(self.root):
            with self.assertRaises(ValueError): self.apply(gid)
        self.assert_files(self.before)

    def test_corrupted_plan(self):
        gid=self.prepare(); p=self.state/'transactions'/(self.refs[0]['id']+'.json')
        obj=o.read(p); obj['after_text']='{}'; p.write_text(json.dumps(obj))
        with self.assertRaises(ValueError): self.apply(gid)
        self.assert_files(self.before)

    def test_hardlink_rejected(self):
        gid=self.prepare(); os.link(self.paths[1], self.root/'alias.md')
        with self.assertRaises(ValueError): self.apply(gid)
        self.assert_files(self.before)

    def test_tampered_journal_blocks_legacy(self):
        gid=self.prepare(); self.apply(gid)
        p=g.journal_path(self.state,gid); j=o.read(p); j['journal']['phase']='running'; p.write_text(json.dumps(j))
        with self.assertRaises(ValueError): o.transaction(self.args('rollback',id=self.refs[0]['id'],approve=self.refs[0]['id']))
        self.assert_files(self.after)


class ResearchSafety(unittest.TestCase):
    def test_url_credentials_and_signed_query(self):
        for value in ('https://user:pass@example.org','https://example.org?q=1&X-Amz-Signature=synthetic','https://example.org?%61ccess_token=synthetic','file:///etc/passwd','https:///missing'):
            with self.subTest(value=value), self.assertRaises(ValueError): o.validate_source_url(value)
        o.validate_source_url('https://example.org/benchmark?version=1')

    def test_secret_patterns_in_text(self):
        for text in ('api_key = synthetic123456','password: synthetic123456','Bearer synthetic123456'):
            with self.subTest(text=text), self.assertRaises(ValueError): o.clean({'claim':text})


if __name__ == '__main__': unittest.main()
