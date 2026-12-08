# -*- coding: utf-8 -*-
"""静态站 API 覆盖守卫（README/CLAUDE.md「Static parity invariant」的回归测试）。

前端（dashboard/app.js 与 autopilot.js）消费的每个只读 GET 端点必须同时满足：

  * build/static-api-shim.js 有对应 case —— 否则页面拿到 STATIC_DATA_MISSING；
  * build/export_static.py 有对应 save() —— 否则快照缺失。

例外与口径：
  * 变更端点（POST/PUT/DELETE）在只读静态站不可用，列在 MUTATING 允许清单；
  * 单只 technical-signals 由 technical-signals-batch 的镜像结果覆盖（见
    export_static.py 内注释），列入 EXPORT_ALIASED。
"""
import re
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent

APP_JS = ROOT / "dashboard" / "app.js"
AUTOPILOT_JS = ROOT / "dashboard" / "autopilot.js"
SHIM_JS = ROOT / "build" / "static-api-shim.js"
EXPORT_PY = ROOT / "build" / "export_static.py"

# app.js 会调用、但只读静态站不需要的变更端点。
MUTATING = {"intraday-pnl/backfill", "paper-t/void"}
# 由其他 key 覆盖的端点（数据随 batch 一起导出）。
EXPORT_ALIASED = {"technical-signals"}


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def frontend_endpoints() -> set:
    """从 app.js / autopilot.js 提取 /api/ 路径字面量（去掉 /api/ 前缀与尾部斜杠）。"""
    endpoints = set()
    for source in (APP_JS, AUTOPILOT_JS):
        for raw in re.findall(r"[\"'`](/api/[A-Za-z0-9_/-]+)", _read(source)):
            endpoints.add(raw[5:].rstrip("/"))
    return endpoints


def shim_cases() -> set:
    return set(re.findall(r"case\s+\"([A-Za-z0-9_/-]+)\":", _read(SHIM_JS)))


class StaticParityTests(unittest.TestCase):
    def test_every_readonly_frontend_endpoint_has_a_shim_case(self) -> None:
        missing = sorted((frontend_endpoints() - MUTATING) - shim_cases())
        self.assertEqual([], missing, f"static-api-shim.js 缺少 case：{missing}")

    def test_every_readonly_frontend_endpoint_is_exported(self) -> None:
        export_text = _read(EXPORT_PY)
        missing = []
        for endpoint in sorted(frontend_endpoints() - MUTATING - EXPORT_ALIASED):
            # 词边界匹配：/api/news 不得被 /api/market-news 或
            # /api/technical-signals-batch 这类更长路径"顺带满足"。
            if not re.search(rf"/api/{re.escape(endpoint)}(?![A-Za-z0-9_-])", export_text):
                missing.append(endpoint)
        self.assertEqual([], missing, f"export_static.py 缺少 save：{missing}")

    def test_mutating_allowlist_stays_truthful(self) -> None:
        # 允许清单里的端点必须仍真实出现在前端，防止清单腐化成永久豁免。
        for endpoint in MUTATING:
            self.assertIn(endpoint, frontend_endpoints())


if __name__ == "__main__":
    unittest.main()
