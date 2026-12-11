"""一次性脚本：把 ms_vendor 里 vendored 代码的顶层导入改成包内绝对导入。

跑一次即可；结果写回文件。之后 ms_vendor 就是自洽的包，不再依赖顶层
core / platform_adapters / douyin_parser / watermark 这些名字。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "ms_vendor"

RULES = [
    (re.compile(r"^(\s*)from\s+core\.", re.M), r"\1from ms_vendor.core."),
    (re.compile(r"^(\s*)from\s+core\s+import", re.M), r"\1from ms_vendor.core import"),
    (re.compile(r"^(\s*)from\s+platform_adapters\.", re.M), r"\1from ms_vendor.platform_adapters."),
    (re.compile(r"^(\s*)from\s+platform_adapters\s+import", re.M), r"\1from ms_vendor.platform_adapters import"),
    (re.compile(r"^(\s*)from\s+douyin_parser\s+import", re.M), r"\1from ms_vendor.douyin_parser import"),
    (re.compile(r"^(\s*)from\s+watermark\s+import", re.M), r"\1from ms_vendor.watermark import"),
    (re.compile(r"^(\s*)import\s+core\.", re.M), r"\1import ms_vendor.core."),
]


def main() -> int:
    changed = 0
    for path in sorted(ROOT.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        new = text
        for pattern, repl in RULES:
            new = pattern.sub(repl, new)
        if new != text:
            path.write_text(new, encoding="utf-8", newline="\n")
            changed += 1
    print(f"rewritten files: {changed}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
