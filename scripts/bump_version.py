"""发布新版本前运行：自动将 VERSION_CODE 递增 1，并可递增展示版本号末位。

用法：
    python scripts/bump_version.py            # 只把 VERSION_CODE +1
    python scripts/bump_version.py --patch    # VERSION_CODE +1，同时 APP_VERSION 末位 +1
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description="递增 versionCode")
    parser.add_argument("--patch", action="store_true", help="同时递增 APP_VERSION 的末位数字")
    args = parser.parse_args()

    path = Path(__file__).resolve().parent.parent / "app" / "version.py"
    text = path.read_text(encoding="utf-8")

    m_code = re.search(r"^VERSION_CODE\s*=\s*(\d+)\s*$", text, re.M)
    if not m_code:
        raise SystemExit("未找到 VERSION_CODE 定义")
    new_code = int(m_code.group(1)) + 1
    text = text[: m_code.start()] + f"VERSION_CODE = {new_code}" + text[m_code.end():]

    if args.patch:
        m_ver = re.search(r'^APP_VERSION\s*=\s*"([^"]+)"\s*$', text, re.M)
        if m_ver:
            parts = m_ver.group(1).lstrip("v").split(".")
            while len(parts) < 3:
                parts.append("0")
            parts[-1] = str(int(parts[-1]) + 1)
            new_ver = ".".join(parts)
            text = text[: m_ver.start()] + f'APP_VERSION = "{new_ver}"' + text[m_ver.end():]
            print(f"APP_VERSION -> {new_ver}")

    path.write_text(text, encoding="utf-8")
    print(f"VERSION_CODE -> {new_code}")


if __name__ == "__main__":
    main()
