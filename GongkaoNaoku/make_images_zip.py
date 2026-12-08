# -*- coding: utf-8 -*-
"""把 90-图片 打成 images.zip（Android 内置图片包）。

APK 里带着它，服务端缺图时直接从 zip 读取 —— 这样「下载即用」，
不需要电脑在同一局域网回源。图片本身不入库（见 .gitignore），
所以新机器先准备好 90-图片 再跑本脚本。

用法：
    python make_images_zip.py                    # 默认 本目录/90-图片 → android/.../assets/images.zip
    python make_images_zip.py <图片目录> <输出zip>
"""
import os
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_SRC = os.path.join(HERE, "90-图片")
DEFAULT_OUT = os.path.join(HERE, "..", "android", "app", "src", "main", "assets", "images.zip")


def main():
    src = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_SRC
    out = sys.argv[2] if len(sys.argv) > 2 else DEFAULT_OUT
    if not os.path.isdir(src):
        print("图片目录不存在：%s" % src)
        return 1
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    n = 0
    total = 0
    # webp 已经是压缩格式，用 STORED（不再压）：zip 更小、随机读也最快
    with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as z:
        for root, _dirs, files in os.walk(src):
            for f in files:
                fp = os.path.join(root, f)
                arc = os.path.relpath(fp, src).replace(os.sep, "/")
                z.write(fp, arc)
                n += 1
                total += os.path.getsize(fp)
    print("打包完成：%d 个文件, 原始 %.1f MB, zip %.1f MB"
          % (n, total / 1024 / 1024, os.path.getsize(out) / 1024 / 1024))
    print("输出：%s" % os.path.abspath(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())