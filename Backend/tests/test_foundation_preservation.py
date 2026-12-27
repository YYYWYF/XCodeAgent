"""共享骨架的完整表视图和写前保护。"""

from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from app.agents.data_source.foundation_files import FoundationFilesystemBackend
from app.agents.data_source.prompt_context import _foundation_source_snapshots


class FoundationPreservationTests(TestCase):
    """只使用通用表和重载方法验证跨接口的保留规则。"""

    def setUp(self):
        """构造同表的两份互补引用及额外未被接口引用的列。"""
        self.table = {"sourceId": "inventory", "schema": "warehouse", "table": "items",
                      "columns": [{"name": key, "type": "int"} for key in ("id", "qty", "revision")]}
        self.designs = [{"sourceSnapshots": [{"sourceType": "database", "sourceId": "inventory",
                         "details": {**self.table, "columns": [column]}}]}
                        for column in self.table["columns"][:2]]

    @patch("app.services.api_design.load_database_columns")
    def test_complete_table_once_without_mutating_design(self, load):
        """读取真实列一次，不向模型泄露其他表，也不改变接口的冻结快照。"""
        load.return_value = {**self.table, "tables": [{"name": "unrelated"}]}
        before = deepcopy(self.designs)
        snapshots = _foundation_source_snapshots(self.designs, "workspace")
        self.assertEqual([row["details"] for row in snapshots], [self.table])
        load.assert_called_once_with("workspace", "inventory", "items")
        self.assertEqual(self.designs, before)

    @patch("app.services.api_design.load_database_columns")
    def test_incomplete_or_rebound_table_blocks_generation(self, load):
        """每份引用都需核对，不能把另一张表或已失效的映射当作完整结构。"""
        for change in ({"schema": "other"}, {"table": "other"}, {"managedDatasourceKey": "changed"},
                       {"columns": []}, {"columns": self.table["columns"][:1]}):
            load.return_value = {**self.table, **change}
            with self.subTest(change=change), self.assertRaises(ValueError):
                _foundation_source_snapshots(self.designs, "workspace")

    def test_guarded_edits_and_writes_preserve_existing_members(self):
        """覆盖整文件、局部替换、重载、语法错误、CRLF 和非 ASCII 路径。"""
        source = ('@TableName("items") class Stock {\r\n'
                  '  @TableField("qty") int count;\r\n'
                  '  int read(){return count;}\r\n'
                  '  int read(int n){return count + n;}\r\n}\r\n')
        with TemporaryDirectory(prefix="共享 骨架 ") as root:
            backend = FoundationFilesystemBackend(root_dir=root, virtual_mode=True)
            path = Path(root) / "Stock.java"
            path.write_bytes(source.encode())
            for old, new in (('"items"', '"other"'), ('"qty"', 'exist=false'),
                             (" + n", " - n"), ("int read(){return count;}", ""), ("count;", "{")):
                with self.subTest(old=old):
                    self.assertTrue(backend.edit("/Stock.java", old, new, replace_all=True).error)
                    self.assertTrue(backend.write("/Stock.java", source.replace(old, new)).error)
                    self.assertEqual(path.read_bytes(), source.encode())
            self.assertFalse(backend.edit("/Stock.java", "int count;", "int count;\n  int revision;").error)
            self.assertIn(b"\r\n  int revision;\r\n", path.read_bytes())
            self.assertFalse(backend.edit("/Stock.java", "return count;", "return /* note */ count;").error)
            self.assertFalse(backend.write("/Mapper.java", "interface Mapper {}").error)
