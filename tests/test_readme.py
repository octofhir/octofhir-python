import re
import unittest
from pathlib import Path


class TestReadme(unittest.TestCase):
    def test_examples(self):
        text = (Path(__file__).resolve().parents[1] / "README.md").read_text()
        examples = re.findall(r"```python\n(.*?)```", text, re.DOTALL)
        self.assertEqual(len(examples), 4)
        namespace = {}
        for example in examples:
            exec(example, namespace)  # noqa: S102 - local README examples under test
