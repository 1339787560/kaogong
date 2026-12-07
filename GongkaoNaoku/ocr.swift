// 题目截图 OCR —— 用 macOS 自带 Vision 框架识别中文，输出 JSON。
// 用法: ./ocrbin /path/to/image.(png|jpg|webp)
// 输出: {"ok":true,"text":"...","lines":N} 或 {"ok":false,"error":"..."}
// 只需要本机 Xcode 命令行工具（swiftc），不引入任何 Python 依赖。
import Foundation
import Vision
import AppKit

let args = CommandLine.arguments
guard args.count > 1 else {
    print("{\"ok\":false,\"error\":\"usage: ocrbin <image>\"}")
    exit(2)
}
let url = URL(fileURLWithPath: args[1])
guard let img = NSImage(contentsOf: url),
      let cg = img.cgImage(forProposedRect: nil, context: nil, hints: nil) else {
    print("{\"ok\":false,\"error\":\"cannot read image\"}")
    exit(3)
}

let req = VNRecognizeTextRequest()
req.recognitionLevel = .accurate
req.recognitionLanguages = ["zh-Hans", "en-US"]
req.usesLanguageCorrection = true

let handler = VNImageRequestHandler(cgImage: cg, options: [:])
do {
    try handler.perform([req])
} catch {
    print("{\"ok\":false,\"error\":\"vision failed\"}")
    exit(4)
}

// Vision 的坐标原点在左下，按纵向位置排序才能还原阅读顺序
let obs = (req.results ?? []).sorted { a, b in
    abs(a.boundingBox.midY - b.boundingBox.midY) > 0.01
        ? a.boundingBox.midY > b.boundingBox.midY
        : a.boundingBox.minX < b.boundingBox.minX
}
var lines: [String] = []
for o in obs {
    if let c = o.topCandidates(1).first { lines.append(c.string) }
}
let payload: [String: Any] = ["ok": true, "text": lines.joined(separator: "\n"), "lines": lines.count]
let data = try JSONSerialization.data(withJSONObject: payload, options: [.withoutEscapingSlashes])
FileHandle.standardOutput.write(data)
