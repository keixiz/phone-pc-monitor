#!/usr/bin/env python3
"""把准备好的发布目录递归打成 zip，并校验关键文件。

用法: python tools/make_dist_zip.py <发布目录> <输出.zip>
说明: 不要用“只 zip 顶层条目”的写法——那样 static/ 只会写入一个空目录项，
      更新包上传后就会缺少 static/index.html，页面不更新。
"""
import os
import sys
import zipfile

REQUIRED = ("phone-pc-monitor.exe", "static/index.html", "update-manifest.json")


def main():
    if len(sys.argv) != 3:
        raise SystemExit("用法: python tools/make_dist_zip.py <发布目录> <输出.zip>")
    src, dst = os.path.abspath(sys.argv[1]), os.path.abspath(sys.argv[2])
    missing = [x for x in REQUIRED if not os.path.isfile(os.path.join(src, x))]
    if missing:
        raise SystemExit("发布目录缺少: " + ", ".join(missing))
    count = 0
    with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as z:
        for root, _dirs, files in os.walk(src):
            for name in sorted(files):
                path = os.path.join(root, name)
                rel = os.path.relpath(path, src).replace(os.sep, "/")
                z.write(path, rel)
                count += 1
    with zipfile.ZipFile(dst) as z:
        names = set(z.namelist())
        for need in REQUIRED:
            if need not in names:
                raise SystemExit("打包结果缺少: " + need)
    print("OK %s (%d files, %.1f MB)" % (dst, count, os.path.getsize(dst) / 1048576.0))


if __name__ == "__main__":
    main()
