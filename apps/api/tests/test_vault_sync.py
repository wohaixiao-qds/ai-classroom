"""知识库只读边界回归。"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.core.config import settings
from app.services.vault_sync import sync_outline


class VaultSyncTests(unittest.TestCase):
    def test_read_only_skips_filesystem_and_framework_writes(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            knowledge_base = root / "knowledge-base"
            knowledge_base.mkdir()
            data_dir = root / "data"
            framework_dir = data_dir / "research"
            framework_dir.mkdir(parents=True)
            framework = {
                "topic": "测试主题",
                "courses": [{"title": "测试课程", "part": "第一篇"}],
            }
            framework_file = framework_dir / "测试主题.framework.json"
            framework_file.write_text('{"topic":"测试主题"}', encoding="utf-8")

            with (patch.object(settings, "kb_dir", knowledge_base),
                  patch.object(settings, "data_dir", data_dir),
                  patch.object(settings, "kb_read_only", True)):
                self.assertIsNone(sync_outline(framework, topic="测试主题"))

            self.assertEqual(list(knowledge_base.iterdir()), [])
            self.assertEqual(framework_file.read_text(encoding="utf-8"),
                             '{"topic":"测试主题"}')


if __name__ == "__main__":
    unittest.main()
