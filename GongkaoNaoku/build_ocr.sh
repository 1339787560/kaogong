#!/bin/bash
# 编译 macOS Vision OCR 小工具 → ./ocrbin（只在首次或换机器时跑一次）
set -e
cd "$(dirname "$0")"
if ! command -v swiftc >/dev/null 2>&1; then
  echo "缺少 swiftc。先装 Xcode 命令行工具：xcode-select --install" >&2
  exit 1
fi
swiftc -O ocr.swift -o ocrbin
echo "OK: $(pwd)/ocrbin"
