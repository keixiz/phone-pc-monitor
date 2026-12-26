#!/usr/bin/env python3
"""校验 git tag 与 lan/monitor-lan.py 的 APP_VERSION 是否一致。

发布包里的 update-manifest.json 用 tag 当版本号，而程序自身判断"要不要更新"
用的是 APP_VERSION。两边不一致就会出现"发了新版但老客户端不认"或者
"标着 4.12 实际是 4.11"的问题，所以打 tag 的时候先卡一道。

用法: python tools/check_version.py v4.12
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def main(argv):
    if len(argv) != 2:
        print("用法: python tools/check_version.py <tag，如 v4.12>")
        return 2
    tag = argv[1].strip()
    src = open(os.path.join(ROOT, "lan", "monitor-lan.py"), encoding="utf-8").read()
    m = re.search(r'APP_VERSION\s*=\s*"([^"]+)"', src)
    if not m:
        print("在 lan/monitor-lan.py 里找不到 APP_VERSION", file=sys.stderr)
        return 2
    code_ver = m.group(1)
    tag_ver = tag[1:] if tag[:1] in ("v", "V") else tag
    if tag_ver != code_ver:
        print("tag %s 与代码里的 APP_VERSION %s 不一致，先改版本号再打 tag" % (tag, code_ver),
              file=sys.stderr)
        return 1
    print("版本一致: %s" % code_ver)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
