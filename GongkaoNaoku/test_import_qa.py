# -*- coding: utf-8 -*-
"""import_qa 自检：编码 / docx / pdf（含中文十六进制串）/ 切题 / OCR。

跑法：python test_import_qa.py     （零第三方依赖，退出码 0 = 全过）
OCR 用例在没有 Windows OCR 的环境里自动跳过（不算失败）。
"""
import io
import os
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import import_qa as iq   # noqa: E402

SAMPLE = """2023年四川省考《行测》
1. 下列关于乡村振兴的说法，正确的是（ ）。
A. 只需发展农业
B. 要产业、人才、文化、生态、组织全面振兴
C. 与城镇化相互排斥
D. 只靠政府投入
【答案】B
【解析】乡村振兴是五位一体全面推进，故选 B。

2. 根据材料，下列说法错误的是：
A、甲
B、乙
C、丙
D、丁
答案：ABD
解析：多选，甲丙丁均错。
"""


def _docx_bytes(paragraphs):
    """拼一个最小可用 docx（Word 能打开，我们只关心 document.xml）。"""
    body = "".join(
        '<w:p><w:r><w:t xml:space="preserve">%s</w:t></w:r></w:p>' % p for p in paragraphs)
    doc = ('<?xml version="1.0" encoding="UTF-8"?>'
           '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
           '<w:body>%s</w:body></w:document>' % body)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", doc)
        z.writestr("[Content_Types].xml", "<Types/>")
    return buf.getvalue()


def _pdf_bytes(lines, use_hex=False):
    """拼一个未压缩的文本型 PDF（够我们抽文本用）。"""
    ops = []
    for ln in lines:
        if use_hex:
            hexs = ln.encode("utf-16-be").hex().upper()
            ops.append("<%s> Tj" % hexs)
        else:
            esc = ln.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")
            ops.append("(%s) Tj" % esc)
    stream = "BT /F1 12 Tf 72 720 Td " + " ".join(ops) + " ET"
    body = ("%PDF-1.4\n1 0 obj\n<< /Length " + str(len(stream)) + " >>\nstream\n"
            + stream + "\nendstream\nendobj\ntrailer\n<<>>\n%%EOF\n")
    return body.encode("latin-1", "replace")


# ---------------- 编码 / 类型 ----------------
def t_ext_and_magic():
    assert iq.ext_of("A.TXT") == ".txt"
    assert iq.ext_of("noext") == ""
    assert iq.img_ext(b"\xff\xd8\xff\xee") == ".jpg"
    assert iq.img_ext(b"\x89PNG\r\n") == ".png"
    assert iq.img_ext(b"\x00\x01", ".png") == ".png"


def t_decode_encodings():
    zh = "第一题 题干"
    for enc in ("utf-8", "gb18030"):
        txt, used = iq.decode_text(zh.encode(enc))
        assert txt == zh, (enc, txt)
    # gbk 文本不能被当成 utf-8 硬解
    txt, _ = iq.decode_text("中文".encode("gbk"))
    assert txt == "中文"


# ---------------- 文件抽取 ----------------
def t_docx():
    data = _docx_bytes(["1. 题干第一行", "A. 选项甲", "B. 选项乙", "【答案】A"])
    text = iq.extract_docx(data)
    assert "题干第一行" in text and "选项甲" in text, text
    assert text.count("\n") >= 2, "段落应变成换行"


def t_pdf_literal():
    data = _pdf_bytes(["1. Q one", "A. aaa", "B. bbb"])
    text = iq.extract_pdf(data)
    assert "Q one" in text and "aaa" in text, text


def t_pdf_hex_cjk():
    """中文 PDF 多为 UTF-16BE 十六进制串 —— 必须能解出汉字。"""
    data = _pdf_bytes(["1. 下列关于乡村振兴的说法", "A. 甲", "B. 乙"], use_hex=True)
    text = iq.extract_pdf(data)
    assert "乡村振兴" in text, text
    assert iq.cjk_ratio(text) > 0.5


def t_pdf_scanned_warns():
    empty = ("%PDF-1.4\n1 0 obj\n<< /Length 10 >>\nstream\nBT ET\nendstream\nendobj\n"
             "trailer\n<<>>\n%%EOF\n").encode("latin-1")
    r = iq.extract_text("scan.pdf", empty)
    assert r["kind"] == "pdf"
    assert not r["ok"] or r["warning"], r


def t_dispatch_errors():
    for name, data, kw in (("a.doc", b"\xd0\xcf\x11\xe0", "docx"),
                          ("a.xyz", b"abc", "不支持")):
        try:
            iq.extract_text(name, data)
        except ValueError as e:
            assert kw in str(e), (name, e)
        else:
            raise AssertionError("应当拒绝 %s" % name)


def t_dispatch_txt():
    r = iq.extract_text("q.txt", "1. 题干\nA. 甲\nB. 乙\n答案：A".encode("gbk"))
    assert r["ok"] and r["kind"] == "txt" and "题干" in r["text"]


# ---------------- 切题 ----------------
def t_split_two_questions():
    items = iq.split_questions(SAMPLE)
    assert len(items) == 2, [i["stem"][:20] for i in items]
    a, b = items
    assert a["answer"] == "B" and a["qtype"] == "single"
    assert len(a["options"]) == 4 and a["options"][0]["key"] == "A"
    assert "五位一体" in a["analysis"], a["analysis"]
    assert "乡村振兴" in a["stem"]
    assert b["answer"] == "ABD" and b["qtype"] == "multi", b
    assert not a["warn"], a["warn"]


def t_split_inline_options():
    txt = ("1. 三个选项以上的行要能拆开：\n"
           "A. 甲  B. 乙  C. 丙  D. 丁\n"
           "答案：C\n")
    items = iq.split_questions(txt)
    assert len(items) == 1
    keys = [o["key"] for o in items[0]["options"]]
    assert keys == ["A", "B", "C", "D"], keys
    assert items[0]["options"][2]["label"] == "丙"


def t_split_judge():
    txt = "1. 判断：地球是圆的。\n答案：正确\n解析：略\n"
    items = iq.split_questions(txt)
    it = items[0]
    assert it["qtype"] == "judge", it
    assert it["answer"] == "A"
    assert [o["label"] for o in it["options"]] == ["正确", "错误"], it["options"]


def t_judge_stem_not_polluted():
    """回归：判断题没有选项，不能触发「整块当题干」的兜底把答案行塞进题干。"""
    it = iq.split_questions("1. 判断：光速在真空中恒定。\n答案：正确\n")[0]
    assert it["qtype"] == "judge" and it["answer"] == "A"
    assert "答案" not in it["stem"], it["stem"]
    assert it["stem"].startswith("判断：光速"), it["stem"]


def t_split_missing_parts_warn():
    txt = "1. 这道题没有选项也没有答案。\n就一句话。\n"
    it = iq.split_questions(txt)[0]
    assert it["answer"] == "" and it["options"] == []
    assert any("选项" in w for w in it["warn"]), it["warn"]
    assert any("答案" in w for w in it["warn"]), it["warn"]


def t_split_keeps_continuation():
    """选项内容的悬挂续行要拼回该选项，不能丢。"""
    txt = "1. 题干\nA. 前半句\n后半句\nB. 乙\n答案：A\n"
    it = iq.split_questions(txt)[0]
    assert "后半句" in it["options"][0]["label"], it["options"]


def t_split_numbering_guard():
    """题号不递增时不该切碎（材料里的小编号）。"""
    txt = "1. 第一题\n材料：\n3 个子项如下\nA. 甲\nB. 乙\n答案：A\n"
    items = iq.split_questions(txt)
    assert len(items) == 1, len(items)


# ---------------- OCR ----------------
def t_ocr_real_image():
    img = os.path.join(os.environ.get("TEMP", "/tmp"), "kg-index.png")
    if not os.path.exists(img):
        print("      (skip: 没有测试图片)")
        return
    data = open(img, "rb").read()
    try:
        text = iq.ocr_bytes(data, ".png")
    except RuntimeError as e:
        print("      (skip: 本机无 OCR -> %s)" % str(e)[:60])
        return
    assert len(text) > 10, text
    assert iq.cjk_ratio(text) > 0.3, text[:80]


def t_py38_syntax():
    import ast
    for fn in ("import_qa.py",):
        ast.parse(open(os.path.join(HERE, fn), encoding="utf-8").read(), filename=fn,
                  feature_version=(3, 8))


def main():
    tests = [(k, v) for k, v in sorted(globals().items()) if k.startswith("t_") and callable(v)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print("  PASS  %s" % name)
        except Exception as e:
            failed += 1
            print("  FAIL  %s -> %s: %s" % (name, type(e).__name__, e))
    print("\n%d/%d passed" % (len(tests) - failed, len(tests)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
