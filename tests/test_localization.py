from pathlib import Path
import subprocess
import sys
import unittest
import json

ROOT = Path(__file__).resolve().parents[1]

class Localization(unittest.TestCase):
    def run_cli(self, script, *args):
        return subprocess.run([sys.executable, str(ROOT/'scripts'/script), *args], capture_output=True, text=True, encoding='utf-8')

    def test_russian_help(self):
        for script in ('optimizer.py', 'client_adapters.py'):
            with self.subTest(script=script):
                result = self.run_cli(script, '--help')
                self.assertEqual(result.returncode, 0)
                self.assertIn('Использование:', result.stdout)
                self.assertIn('Команды', result.stdout)
                self.assertIn('Показать справку и выйти', result.stdout)

    def test_russian_error_and_machine_key(self):
        result = self.run_cli('client_adapters.py', 'scan', '--root', str(ROOT/'nonexistent-directory-for-test'))
        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stdout)['error'], 'Корень должен быть существующим каталогом')

    def test_russian_instructions(self):
        for path in [ROOT/'SKILL.md', *sorted((ROOT/'references').glob('*.md'))]:
            with self.subTest(path=path.name):
                text = path.read_text(encoding='utf-8')
                self.assertGreater(sum('А' <= c <= 'я' for c in text), 500)
        self.assertIn('на русском языке', (ROOT/'SKILL.md').read_text(encoding='utf-8'))
