#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
tests/test_aligner_meta_fields.py
scripts/sensevoice_aligner.py 视觉元数据继承白名单回归测试。

背景 (真实缺陷): W7-8 交付的组件族 (CommentThread / MathFormula / SequenceDiagram /
IdeWindow / AsciicastPlayer / TrendingRankCard / PinoutStream) 其嵌套配置字段未登记进
aligner 的继承白名单, 导致这些分镜在标准流水线 (pipeline.py) 下渲染为
"未提供 xxx 数据" 占位 —— 本地手写 timeline 时不可见, 只有走完整流水线才暴露。
本测试锁定白名单, 防止新增组件再次静默失效。
"""

import os
import sys
import unittest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from scripts.sensevoice_aligner import VISUAL_META_FIELDS


class TestVisualMetaFields(unittest.TestCase):

    def test_core_fields_present(self):
        # 注: text / rawText / words 等由 aligner 依据音频自行计算, 不属继承白名单
        for field in ("title", "type", "theme", "category", "highlightWords", "subtitle"):
            self.assertIn(field, VISUAL_META_FIELDS, f"核心字段缺失: {field}")

    def test_legacy_nested_configs_present(self):
        """既有组件族嵌套配置不得被裁剪。"""
        for field in ("tweet", "binaryBento", "browser", "wechat",
                      "protocolTower", "packetAssembly", "routerInspection"):
            self.assertIn(field, VISUAL_META_FIELDS, f"既有嵌套配置缺失: {field}")

    def test_w78_nested_configs_present(self):
        """W7-8 组件族嵌套配置必须登记 (本次缺陷的回归锁)。"""
        expected = {
            "mathFormula": "MathFormulaScene (KaTeX 公式)",
            "sequenceDiagram": "SequenceDiagramScene (时序图/状态机)",
            "pinoutStream": "PinoutStream (引脚流)",
            "ide": "IdeWindowScene (IDE 窗口)",
            "asciicast": "AsciicastPlayer (终端回放)",
            "commentThread": "CommentThreadScene (评论串)",
            "trending": "TrendingRankCard (热点榜)",
            "hookCounter": "HookCounterScene (黄金三秒钩子)",
        }
        for field, desc in expected.items():
            self.assertIn(field, VISUAL_META_FIELDS, f"W7-8 嵌套配置未登记: {field} ({desc})")

    def test_no_duplicate_entries(self):
        self.assertEqual(
            len(VISUAL_META_FIELDS), len(set(VISUAL_META_FIELDS)),
            "白名单存在重复字段 (会导致重复赋值, 掩盖登记遗漏)",
        )

    def test_no_unsafe_fields(self):
        """白名单只允许透传视觉/布局字段, 不得放行运行时敏感字段。"""
        for field in ("audioPath", "words", "startFrame", "durationInFrames", "rawText", "text"):
            self.assertNotIn(
                field, VISUAL_META_FIELDS,
                f"运行时字段不得进白名单 (会覆盖 aligner 计算结果): {field}",
            )


if __name__ == "__main__":
    unittest.main()
