# -*- coding: utf-8 -*-
"""题目导入：文件 / 图片 → 文本 → 切成单题（草稿）→ 交给 server 入库。

零第三方依赖：
  · txt / md  —— 直接解码（utf-8-sig → utf-8 → gb18030 → big5 逐个试）
  · docx      —— zipfile 读 word/document.xml，正则转纯文本（w:p / w:br / w:tab）
  · pdf       —— 标准库 zlib 解 FlateDecode 流，再抓 Tj / TJ 文本操作符（**仅文本型 PDF**）
  · 图片      —— Windows 自带 Windows.Media.Ocr（PowerShell 桥，zh-Hans 已可用）；
                  macOS 侧沿用 ocrbin（Vision）
  · .doc 旧二进制 —— 不支持，提示另存为 .docx

切题是启发式的：题号行切块 → 选项行 → 答案 / 解析行。
产出**一定是草稿**（OCR 与 PDF 抽取都会带错字），前端必须允许逐题校对后再入库。
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
import zlib

TEXT_EXT = (".txt", ".md", ".text", "")
DOCX_EXT = (".docx",)
PDF_EXT = (".pdf",)
IMG_EXT = (".png", ".jpg", ".jpeg", ".bmp", ".gif", ".tif", ".tiff", ".webp")

# 图片魔数 → 落盘后缀（与 server.IMG_MAGIC 同口径，这里只用于给 OCR 一个真后缀）
IMG_MAGIC = ((b"\xff\xd8\xff", ".jpg"), (b"\x89PNG", ".png"),
             (b"GIF8", ".gif"), (b"BM", ".bmp"), (b"RIFF", ".webp"))


def ext_of(name):
    return os.path.splitext((name or "").strip().lower())[1]


def img_ext(data, fallback=".png"):
    for magic, ext in IMG_MAGIC:
        if data.startswith(magic):
            return ext
    return fallback


# ---------------- 文本解码 ----------------
def decode_text(data):
    """中文文本常见三种编码，逐个试；都不行就 utf-8 + replace（保证不 500）。"""
    for enc in ("utf-8-sig", "utf-8", "gb18030", "big5"):
        try:
            return data.decode(enc), enc
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", "replace"), "utf-8(replace)"


# ---------------- docx ----------------
def extract_docx(data):
    try:
        with zipfile.ZipFile(_bytes_io(data)) as z:
            xml = z.read("word/document.xml").decode("utf-8", "replace")
    except (KeyError, zipfile.BadZipFile) as e:
        raise ValueError("不是有效的 .docx（%s）" % e)
    s = xml.replace("</w:p>", "\n").replace("<w:br/>", "\n").replace("<w:br />", "\n")
    s = s.replace("<w:tab/>", "\t").replace("<w:tab />", "\t")
    s = re.sub(r"<[^>]+>", "", s)
    for a, b in (("&amp;", "&"), ("&lt;", "<"), ("&gt;", ">"), ("&quot;", '"'), ("&apos;", "'")):
        s = s.replace(a, b)
    return _tidy(s)


# ---------------- pdf（文本型） ----------------
def extract_pdf(data):
    """扫 stream … endstream，能 zlib 解的就解，然后抓 Tj/TJ 里的字符串。

    对扫描件、或用 CID 自定义编码的中文字体无效 —— 调用方按 CJK 占比判断并给出提示。
    """
    out = []
    for m in re.finditer(rb"stream\r?\n(.*?)endstream", data, re.S):
        raw = m.group(1).rstrip(b"\r\n")
        try:
            raw = zlib.decompress(raw)
        except zlib.error:
            pass                                  # 未压缩的流，直接试
        chunk = raw.decode("latin-1", "replace")
        # 文本操作符：字面串 (...) 或十六进制串 <0048...>（中文 PDF 多为后者，UTF-16BE/CID）
        for tm in re.finditer(r"\((?:\\.|[^\\()])*\)\s*Tj|\[(?:[^\]\\]|\\.)*\]\s*TJ"
                              r"|<[0-9A-Fa-f\s]+>\s*Tj", chunk, re.S):
            seg = tm.group(0)
            for lit in re.findall(r"\((?:\\.|[^\\()])*\)", seg):
                p = lit[1:-1]
                p = (p.replace("\\(", "(").replace("\\)", ")")
                      .replace("\\\\", "\\").replace("\\n", "\n").replace("\\r", ""))
                out.append(p)
            for hx in re.findall(r"<([0-9A-Fa-f\s]+)>", seg):
                out.append(_hex_text(hx))
            if seg.rstrip().endswith("Tj"):
                out.append("\n")
    return _tidy("".join(out))


def _hex_text(hx):
    """PDF 十六进制串 → 文本。

    PDF 里十六进制串基本只有两种来源：UTF-16BE（中文/Unicode）或字形编号（CID）。
    所以先按 UTF-16BE 解，解出来「可打印或汉字」占比够高就用它；否则退回 latin-1。
    注意：中文的 UTF-16BE **不含 0 字节**，不能靠「有没有 0x00」来判。
    ponytail: CID 编码的文档会退化成乱码 —— 这类 PDF 建议走截图 OCR。
    """
    digits = re.sub(r"[^0-9A-Fa-f]", "", hx)
    if len(digits) % 2:
        digits += "0"
    try:
        b = bytes.fromhex(digits)
    except ValueError:
        return ""
    if len(b) >= 2 and len(b) % 2 == 0:
        try:
            u = b.decode("utf-16-be")
            ok = sum(1 for ch in u if "\u4e00" <= ch <= "\u9fff" or ch.isprintable())
            if u and ok >= len(u) * 0.8:
                return u
        except UnicodeDecodeError:
            pass
    return b.decode("latin-1", "replace")


def _bytes_io(data):
    import io
    return io.BytesIO(data)


def _tidy(s):
    s = (s or "").replace("\r\n", "\n").replace("\r", "\n")
    s = re.sub(r"[ \t\u00a0]+", " ", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def cjk_ratio(text):
    if not text:
        return 0.0
    cjk = len(re.findall(r"[\u4e00-\u9fff]", text))
    return cjk / max(1, len(text))


# ---------------- 图片 OCR ----------------
_PS_SCRIPT = r"""
param([string]$Path)
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime | Out-Null
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
  $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
  $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await($op, $t) {
  $task = $asTask.MakeGenericMethod($t).Invoke($null, @($op))
  $task.Wait(-1) | Out-Null
  $task.Result
}
[Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime] | Out-Null
[Windows.Globalization.Language, Windows.Globalization, ContentType=WindowsRuntime] | Out-Null
$file  = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($Path)) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bmp = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if (-not $engine) {
  $lang = New-Object Windows.Globalization.Language 'zh-Hans-CN'
  $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang)
}
if (-not $engine) { Write-Error 'no-ocr-engine'; exit 2 }
$res = Await ($engine.RecognizeAsync($bmp)) ([Windows.Media.Ocr.OcrResult])
foreach ($line in $res.Lines) { $line.Text }
"""


def ocr_bytes(data, ext=None, ocrbin=None, timeout=90):
    """图片字节 → 文本。优先 Windows 自带 OCR；其次 macOS 侧 ocrbin。

    ponytail: 只做「整图一次识别」，不做版面分析（表格/双栏会串行）；够切题用。
    """
    ext = ext or img_ext(data)
    tmpdir = tempfile.mkdtemp(prefix="kgocr_")
    try:
        img = os.path.join(tmpdir, "in" + ext)
        with open(img, "wb") as f:
            f.write(data)
        if os.name == "nt":
            ps1 = os.path.join(tmpdir, "ocr.ps1")
            with open(ps1, "w", encoding="utf-8-sig") as f:
                f.write(_PS_SCRIPT)
            r = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                 "-File", ps1, "-Path", img],
                capture_output=True, timeout=timeout)
            text = r.stdout.decode("utf-8", "replace")
            if r.returncode != 0 and not text.strip():
                raise RuntimeError((r.stderr.decode("utf-8", "replace") or "OCR 失败").strip()[:200])
            return _tidy(text)
        if ocrbin and os.path.exists(ocrbin):
            r = subprocess.run([ocrbin, img], capture_output=True, text=True, timeout=timeout)
            out = json.loads(r.stdout or "{}")
            if not out.get("ok"):
                raise RuntimeError(out.get("error") or "ocr-failed")
            return _tidy(out.get("text") or "")
        raise RuntimeError("本机没有可用的 OCR：Windows 需 Win10+ 自带 OCR，macOS 需先 bash build_ocr.sh")
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


# ---------------- 文件总入口 ----------------
def extract_text(name, data, ocrbin=None):
    """→ {ok, kind, text, warning}；kind ∈ txt/docx/pdf/image"""
    ext = ext_of(name)
    if ext in IMG_EXT:
        text = ocr_bytes(data, ext, ocrbin)
        return {"ok": True, "kind": "image", "text": text,
                "warning": "图片 OCR 结果一定有错字（同形字/标点），请逐题校对后再入库"}
    if ext in (".doc",):
        raise ValueError("旧版 .doc（二进制）不支持，请在 Word 里「另存为 .docx」后重试")
    if ext in DOCX_EXT:
        return {"ok": True, "kind": "docx", "text": extract_docx(data), "warning": ""}
    if ext in PDF_EXT:
        text = extract_pdf(data)
        ratio = cjk_ratio(text)
        warn = ""
        if len(text) < 50 or ratio < 0.2:
            warn = ("这份 PDF 几乎抽不到中文正文（可能是扫描件，或用了自定义字体编码）。"
                    "建议：截图后用「图片识别」，或在 PDF 里复制正文粘贴。")
        return {"ok": bool(text), "kind": "pdf", "text": text, "warning": warn}
    if ext in TEXT_EXT:
        text, enc = decode_text(data)
        return {"ok": True, "kind": "txt", "text": _tidy(text), "warning": "" if enc.startswith("utf-8") else ("按 %s 解码" % enc)}
    raise ValueError("不支持的文件类型 %s（支持 txt/md/docx/pdf 与图片）" % (ext or "(无后缀)"))


# ---------------- 切题 ----------------
Q_START = re.compile(r"^\s*(?:第\s*)?(\d{1,3})\s*[.、．)）]\s*(.*)$")
OPT_LINE = re.compile(r"^\s*([A-H])\s*[.、．)）:：]\s*(.*)$")
ANS_LINE = re.compile(r"^\s*(?:【\s*(?:正确|参考)?答案\s*】|(?:正确|参考)?答案)\s*[:：]?\s*"
                      r"([A-H]{1,4}|正确|错误|对|错)\s*[。.]?\s*$")
ANA_LINE = re.compile(r"^\s*(?:【\s*(?:解析|详解|分析)\s*】|(?:解析|详解|分析)\s*[:：])\s*(.*)$")
# 一行里塞了多个选项：「A.甲  B.乙  C.丙  D.丁」
MULTI_OPT = re.compile(r"(?:^|\s)([A-H])\s*[.、．)）]\s*")


def _split_inline_options(line):
    """把一行的 3+ 个选项拆成多行；不足 3 个就原样返回。"""
    hits = list(MULTI_OPT.finditer(line))
    if len(hits) < 3:
        return [line]
    out = []
    for i, m in enumerate(hits):
        end = hits[i + 1].start() if i + 1 < len(hits) else len(line)
        out.append(line[m.start():end].strip())
    return out


def split_questions_ex(text):
    """文本 → (试卷提示, 单题草稿列表)。

    试卷提示 = 第一个题号出现之前的那些行（通常是「2023年四川省考《行测》」这类标题），
    单独返回给前端预填「试卷名」，**不混进第一题的题干**。
    """
    lines = []
    for ln in (text or "").split("\n"):
        ln = ln.rstrip()
        if not ln.strip():
            continue
        lines.extend(_split_inline_options(ln))

    blocks, cur, preamble = [], None, []
    for ln in lines:
        m = Q_START.match(ln)
        if m:
            no = int(m.group(1))
            if cur is None:                       # 文件一开头就是题号
                cur = {"no": no, "lines": [m.group(2).strip()]}
                blocks.append(cur)
                continue
            if cur["no"] is None:                 # 编号前的行 → 归为试卷标题
                preamble.extend(cur["lines"])
                blocks.pop()
                cur = {"no": no, "lines": [m.group(2).strip()]}
                blocks.append(cur)
                continue
            # 题号递增且当前块已有内容，才认为开了新题（避免把材料里的小编号切碎）
            if no >= cur["no"] and len(cur["lines"]) >= 2:
                cur = {"no": no, "lines": [m.group(2).strip()]}
                blocks.append(cur)
                continue
        if cur is None:
            cur = {"no": None, "lines": [ln.strip()]}
            blocks.append(cur)
        else:
            cur["lines"].append(ln.strip())

    items = []
    for b in blocks:
        if b["no"] is None:                       # 末尾残留的无编号块 → 并入试卷提示
            preamble.extend(b["lines"])
            continue
        item = _parse_block(b["lines"])
        if item and item["stem"]:
            items.append(item)
    hint = " ".join(x for x in preamble if x).strip()[:120]
    return hint, items


def split_questions(text):
    """文本 → 单题草稿列表。返回 [{stem, options, answer, analysis, qtype, warn}]"""
    return split_questions_ex(text)[1]


def _parse_block(lines):
    stem, opts, ans, ana = [], [], "", ""
    in_ana = False
    for ln in lines:
        if in_ana:
            ana += ("\n" if ana else "") + ln
            continue
        m = ANS_LINE.match(ln)
        if m and not ans:
            ans = m.group(1)
            continue
        m = ANA_LINE.match(ln)
        if m and not ana:
            in_ana = True
            ana = m.group(1)
            continue
        m = OPT_LINE.match(ln)
        if m and (not opts or m.group(1) >= opts[-1]["key"]):
            opts.append({"key": m.group(1), "label": m.group(2).strip(), "html": ""})
            continue
        if opts:
            opts[-1]["label"] += ln          # 选项悬挂续行
        else:
            stem.append(ln)
    # 只有在「连题干都没分出来」时才退化成整块当题干。
    # 千万别写成 `if len(opts) < 2` —— 判断题本来就没有选项，那样会把已经分好的
    # 题干+答案行又整块塞回题干（2026-12-08 实测：判断题题干里混进了「答案：正确」）。
    if len(opts) < 2 and not stem:
        stem, opts = lines, []
    for o in opts:
        o["label"] = re.sub(r"\s+", " ", o["label"]).strip()
        o["html"] = o["label"]
        o["is_answer"] = False
        o.pop("is_answer", None)

    stem_txt = "\n".join(stem).strip()
    ans = (ans or "").strip().upper()
    if ans in ("正确", "错误", "对", "错"):
        qtype = "judge"
        ans = "A" if ans in ("正确", "对") else "B"
        if len(opts) < 2:
            opts = [{"key": "A", "label": "正确", "html": "正确"},
                    {"key": "B", "label": "错误", "html": "错误"}]
    elif len(ans) > 1:
        qtype = "multi"
    else:
        qtype = "single"

    warn = []
    if not opts:
        warn.append("没识别出选项，请手工补")
    if not ans:
        warn.append("没识别出答案")
    return {
        "stem": stem_txt.replace("\n", "<br>"),
        "options": [{"key": o["key"], "label": o["label"], "html": o["html"]} for o in opts],
        "answer": ans, "analysis": ana.strip(), "qtype": qtype, "warn": warn,
    }
