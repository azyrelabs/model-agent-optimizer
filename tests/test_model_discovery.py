from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]

class ModelDiscovery(unittest.TestCase):
    def test_protocol_linked(self):
        for path in ('SKILL.md','README.md','references/research.md','references/workflows.md','references/evaluation.md','references/decision-brief.md','references/russian-language.md'):
            with self.subTest(path=path):
                self.assertIn('references/model-discovery.md',(ROOT/path).read_text(encoding='utf-8'))

    def test_open_catalog(self):
        text=(ROOT/'references/model-discovery.md').read_text(encoding='utf-8')
        for name in ('Gemini','Qwen','DeepSeek','Kimi','GLM','MiniMax','GigaChat','Alice AI','Ollama','OpenRouter','Не ограничивай поиск таблицей'):
            self.assertIn(name,text)

    def test_scope_and_constraints(self):
        text=(ROOT/'references/model-discovery.md').read_text(encoding='utf-8')
        for item in ('ручного запуска','Скорость — 0%','Основной контур','Дополнительный контур','Не включай такие модели','отдельного согласия','квантизацию','Не придумывай рейтинг'):
            self.assertIn(item,text)
