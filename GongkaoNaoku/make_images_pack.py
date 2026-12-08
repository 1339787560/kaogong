# -*- coding: utf-8 -*-
"""把 90-图片 打成 images.pack（Android 内置图片包）。

格式（小端）：
    ["KGI1" 4B][索引长度 uint32][gzip(JSON: name -> [offset,length])][图片原始字节...]

为什么不用 zip：39,692 个 zip 条目会给每个文件名存两遍（本地头 + 中央目录），
产生约 5.7MB 结构性开销；单文件 + 偏移索引没有这个开销，且取图只需一次 seek
（zip 要先查中央目录）。图片字节**原样搬运，逐字节不重编码** —— 画质零改变。

用法：
    python make_images_pack.py                                  # 默认路径
    python make_images_pack.py <图片目录> <输出pack>
"""
import gzip
import json
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_SRC = os.path.join(HERE, "90-图片")
DEFAULT_OUT = os.path.join(HERE, "..", "android", "app", "src", "main", "assets", "images.pack")
MAGIC = b"KGI1"


def main():
    src = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_SRC
    out = sys.argv[2] if len(sys.argv) > 2 else DEFAULT_OUT
    if not os.path.isdir(src):
        print("图片目录不存在：%s" % src)
        return 1
    items = []
    for root, _dirs, files in os.walk(src):
        for f in files:
            fp = os.path.join(root, f)
            items.append((os.path.relpath(fp, src).replace(os.sep, "/"), fp, os.path.getsize(fp)))
    items.sort()
    idx = {}
    off = 0
    for rel, _fp, sz in items:
        idx[rel] = [off, sz]
        off += sz
    idx_blob = gzip.compress(json.dumps(idx, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), 9)
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with open(out, "wb") as w:
        w.write(MAGIC)
        w.write(struct.pack("<I", len(idx_blob)))
        w.write(idx_blob)
        n = 0
        for rel, fp, sz in items:
            with open(fp, "rb") as r:
                data = r.read()
            if len(data) != sz:
                print("!! 读到的长度与 stat 不符：%s" % rel)
                return 1
            w.write(data)
            n += 1
    print("打包完成：%d 个文件, 载荷 %.1f MB, pack %.1f MB（索引 %.0f KB）"
          % (n, off / 1024 / 1024, os.path.getsize(out) / 1024 / 1024, len(idx_blob) / 1024))
    print("输出：%s" % os.path.abspath(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())