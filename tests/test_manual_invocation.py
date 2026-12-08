from pathlib import Path
import unittest
import yaml

ROOT = Path(__file__).resolve().parents[1]

class ManualInvocation(unittest.TestCase):
    def test_native_frontmatter(self):
        front = yaml.safe_load((ROOT/'SKILL.md').read_text().split('---', 2)[1])
        self.assertIs(front['disable-model-invocation'], True)
        self.assertIs(front['user-invocable'], True)
        self.assertNotIn('paths', front)
        self.assertNotIn('opencode/autoinvoke', front.get('metadata', {}))
        self.assertIn('Только ручной запуск', front['description'])

    def test_codex_policy(self):
        cfg = yaml.safe_load((ROOT/'agents/openai.yaml').read_text())
        self.assertIs(cfg['policy']['allow_implicit_invocation'], False)

    def test_gate_before_discovery(self):
        text = (ROOT/'SKILL.md').read_text()
        self.assertLess(text.index('## Обязательная проверка ручного запуска'), text.index('## 1. Обнаружение среды'))
        self.assertIn('остановись без обнаружения конфигураций', text)
        self.assertIn('всех девяти режимов', text)
        self.assertIn('проверка ручного запуска', (ROOT/'references/workflows.md').read_text())

    def test_fallback_documented(self):
        text = (ROOT/'references/manual-invocation.md').read_text()
        self.assertIn('вне каталогов автоматического обнаружения', text)
        self.assertIn('не является принудительной границей контроля доступа', text)
        self.assertIn('references/manual-invocation.md', (ROOT/'README.md').read_text())
        self.assertIn('README.ru.md', (ROOT/'README.md').read_text())
        self.assertTrue((ROOT/'README.ru.md').read_text().startswith('# Model & Agent Optimizer — русская редакция'))
