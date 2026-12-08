from pathlib import Path
import json
import unittest

ROOT = Path(__file__).resolve().parents[1]

class RussianLanguage(unittest.TestCase):
    def test_profile_linked_in_workflows(self):
        for path in ['SKILL.md','README.md','references/research.md','references/evaluation.md','references/workflows.md','references/decision-brief.md']:
            with self.subTest(path=path):
                self.assertIn('references/russian-language.md', (ROOT/path).read_text(encoding='utf-8'))

    def test_profile_sources_and_constraints(self):
        text = (ROOT/'references/russian-language.md').read_text(encoding='utf-8')
        for name in ['POLLUX','MERA','LIBRA','RuQualBench','50%','30%','20%','скорость 0%','отдельного согласия','Критический дефект','не доказательство']:
            with self.subTest(name=name):
                self.assertIn(name.lower(),text.lower())

    def test_synthetic_cases(self):
        data = json.loads((ROOT/'assets/russian-benchmark-cases.json').read_text(encoding='utf-8'))
        cases=data['cases']
        self.assertIn('Не результаты тестов',data['note'])
        self.assertEqual(len({case['id'] for case in cases}),len(cases))
        self.assertTrue({'fiction_writer','literary_editor','nonfiction_writer','continuity_reviewer','technical_writer','documentation_reviewer','orchestrator'} <= {case['role'] for case in cases})
        for case in cases:
            self.assertEqual(case['language'],'ru')
            self.assertTrue(case['prompt'] and case['criteria'] and case['critical_checks'] and case['review'])
            self.assertNotIn('score',case)

    def test_no_model_calls_in_new_cases(self):
        cases=json.loads((ROOT/'assets/russian-benchmark-cases.json').read_text(encoding='utf-8'))
        self.assertNotIn('api_key',json.dumps(cases))
        self.assertIn('платные вызовы и передача данных только по отдельному согласию',cases['note'])

if __name__ == '__main__':
    unittest.main()
