#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
export_vault.py —— 把 GongkaoNaoku 的 SQLite 题库导出成 Obsidian vault。

只读 kaogong.db，不改动原项目。产出结构：

    vault/
      00-总览/            README + 模块 / 地区 / 年份 MOC
      01-题目/<模块>/      Q-<qid> …            一题一笔记
      02-考点/            <大类> 与 <细考点>      双向链接的中枢
      03-材料/            资料分析共用材料组
      04-试卷/            一份试卷 → 它的全部题目（按原卷题序）
      09-图片/            题目配图（可选）

用法:
    python3 export_vault.py                        # 全量导出到 ./vault
    python3 export_vault.py --annotated-only       # 只导有深度标注的 11,282 题
    python3 export_vault.py --module 判断推理 --limit 200
    python3 export_vault.py --no-images            # 不复制配图
    python3 export_vault.py --min-kadian 3         # 少于 3 题的细考点并入大类
    python3 export_vault.py --cluster-map clusters.json   # 接入 LLM 母题聚类
"""
from __future__ import annotations

import argparse
import collections
import html as htmllib
import json
import os
import re
import shutil
import sqlite3
import sys
import time
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DB = os.path.join(HERE, "GongkaoNaoku", "kaogong.db")
IMG_SRC = os.path.join(HERE, "GongkaoNaoku", "90-图片")

# --------------------------------------------------------------------------
# 文本清洗
# --------------------------------------------------------------------------
KADIAN_SEP = re.compile(r"\s+/\s+")
RE_IMG = re.compile(r"<img[^>]*?src\s*=\s*[\"']([^\"']+)[\"'][^>]*>", re.I)
RE_TAG = re.compile(r"</?([a-zA-Z][a-zA-Z0-9]*)[^>]*>")
RE_PAREN_CN = re.compile(r"（[^（）]*）")
RE_PAREN_EN = re.compile(r"\([^()]*\)")
# 文件名 / wikilink 里不能出现的字符
RE_BAD_NAME = re.compile(r'[\\/:*?"<>|#^\[\]\x00-\x1f]')
RE_WS = re.compile(r"\s+")


def clean_name(s: str, limit: int = 70) -> str:
    """把任意文本压成安全的笔记基名（不含扩展名、不含路径分隔符）。"""
    s = (s or "").strip()
    s = RE_BAD_NAME.sub("", s)
    s = s.replace("·", "·")  # 允许保留中点做消歧后缀
    s = RE_WS.sub(" ", s).strip(" .-_")
    if len(s) > limit:
        s = s[:limit].rstrip(" .-_")
    return s or "未命名"


def norm_leaf(kadian: str) -> str:
    """`图形推理 / 位置规律（黑白交替）` → `位置规律`；去不掉括号说明就拿原串。"""
    parts = KADIAN_SEP.split((kadian or "").strip())
    leaf = parts[-1].strip() if parts else ""
    prev = None
    while prev != leaf:
        prev = leaf
        leaf = RE_PAREN_CN.sub("", leaf).strip()
        leaf = RE_PAREN_EN.sub("", leaf).strip()
    leaf = leaf.strip(" 、-/")
    return leaf


def img_basename(src: str) -> str:
    return os.path.basename(src.split("?")[0].strip())


def html_to_md(s: str) -> str:
    """题库里的 HTML 片段 → Obsidian markdown。"""
    if not s:
        return ""
    s = RE_IMG.sub(lambda m: "\n![[%s]]\n" % img_basename(m.group(1)), s)
    s = re.sub(r"<br\s*/?>", "\n", s, flags=re.I)
    s = re.sub(r"</p>\s*<p[^>]*>", "\n\n", s, flags=re.I)
    s = re.sub(r"</?p[^>]*>", "\n\n", s, flags=re.I)
    s = re.sub(r"</li>\s*<li[^>]*>", "\n", s, flags=re.I)
    s = re.sub(r"</?(u|b|i|em|strong|span|font|div|li|ul|ol|sub|sup|table|tbody|tr|td|th)[^>]*>", "", s, flags=re.I)
    s = RE_TAG.sub("", s)                       # 兜底：其余标签直接剥掉
    s = htmllib.unescape(s).replace("\xa0", " ").replace("\u200b", "")
    s = re.sub(r"[ \t]+\n", "\n", s)
    s = re.sub(r"\n[ \t]+", "\n", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def strip_fastest_tail(reasoning: str) -> str:
    """题库把「最快解法」也拼在推理链末尾，单独成节后要去掉重复。"""
    if not reasoning:
        return ""
    i = reasoning.find("**最快解法**")
    return reasoning[:i].rstrip() if i > 0 else reasoning


def first_sentence(text: str, limit: int = 60) -> str:
    t = RE_WS.sub(" ", (text or "").strip())
    for sep in ("。", "？", "！", "；", "\n"):
        i = t.find(sep)
        if 0 < i <= limit:
            t = t[:i]
            break
    return t[:limit] + ("…" if len(t) > limit else "")


RE_EMBED = re.compile(r"!\[\[([^\]]*)\]\]")


def snippet(text: str, limit: int = 46) -> str:
    """列表用的一句话摘要：先去掉图片嵌入，避免把 ![[x.webp]] 截半。"""
    t = RE_EMBED.sub("", text or "")
    t = RE_WS.sub(" ", t).strip(" ·—-")
    if len(t) > limit:
        t = t[:limit].rstrip() + "…"
    return t


def yaml_str(v) -> str:
    """把标量写成合法的 YAML 双引号字符串。"""
    if v is None:
        return '""'
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    return json.dumps(str(v), ensure_ascii=False)


def wikilink(basename: str, display: str | None = None) -> str:
    if display and display != basename:
        return "[[%s|%s]]" % (basename, display.replace("|", "｜").replace("]", "］"))
    return "[[%s]]" % basename


# --------------------------------------------------------------------------
# 笔记命名登记表：保证基名全局唯一（Obsidian 的 [[短链]] 才能准确解析）
# --------------------------------------------------------------------------
class Registry:
    def __init__(self):
        self.used: dict[str, str] = {}   # basename.lower() -> 原始 basename

    def claim(self, base: str, fallback_suffix: str = "") -> str:
        """占用一个全局唯一的笔记基名；重名时追加 `·2`/`·3`… 或指定后缀。"""
        cand, n = base, 2
        while cand.lower() in self.used:
            if fallback_suffix and n == 2:
                cand = "%s·%s" % (base, fallback_suffix)
            else:
                cand = "%s·%s%d" % (base, fallback_suffix, n)
            n += 1
            if n > 60:
                cand = "%s·%d" % (base, int(time.time() * 1000) % 100000)
                break
        self.used[cand.lower()] = cand
        return cand


# --------------------------------------------------------------------------
# 载入
# --------------------------------------------------------------------------
def load(db_path: str, args):
    if not os.path.exists(db_path):
        sys.exit("找不到 %s —— 先运行 GongkaoNaoku/assemble_db.py" % db_path)
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    where, params = [], []
    if args.module:
        where.append("module = ?")
        params.append(args.module)
    if args.annotated_only:
        where.append("mother <> '' AND mother IS NOT NULL")
    sql = "SELECT * FROM questions"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY CAST(year AS INT), region, id"
    qs = [dict(r) for r in con.execute(sql, params)]
    if args.limit:
        qs = qs[: args.limit]
    qids = {q["qid"] for q in qs}

    apps = collections.defaultdict(list)          # paper -> [(seq, qid)]
    for r in con.execute("SELECT qid,paper,seq FROM appearances"):
        if r["qid"] in qids:
            apps[r["paper"]].append((r["seq"] or 0, r["qid"]))
    for q in qs:                                   # 没进 appearances 的，用 questions.paper 兜底
        if q["paper"] and not any(q["qid"] == x[1] for x in apps.get(q["paper"], ())):
            apps[q["paper"]].append((10 ** 6, q["qid"]))

    mats = {r["mid"]: dict(r) for r in con.execute("SELECT * FROM materials")}
    verified = {r["qid"]: dict(r) for r in con.execute("SELECT * FROM review_verified")}
    con.close()
    return qs, apps, mats, verified


# --------------------------------------------------------------------------
# 单篇笔记
# --------------------------------------------------------------------------
KEEP_KEYS = ("掌握", "错因", "复习")
RE_KEEP = re.compile(r"^(掌握|错因|复习)\s*:\s*(.*)$")
NOTE_MARK = "## 我的笔记"


def read_prev(path):
    """读回上一版笔记里用户填的属性与「我的笔记」正文，重导出时原样保留。"""
    if not os.path.exists(path):
        return {}, ""
    try:
        with open(path, encoding="utf-8") as f:
            txt = f.read()
    except Exception:
        return {}, ""
    props = {}
    if txt.startswith("---"):
        parts = txt.split("---", 2)
        if len(parts) >= 3:
            for line in parts[1].splitlines():
                m = RE_KEEP.match(line.strip())
                if not m:
                    continue
                raw = m.group(2).strip()
                if raw.startswith('"'):
                    try:
                        raw = json.loads(raw)
                    except Exception:
                        raw = raw.strip('"')
                if raw and not (m.group(1) == "掌握" and raw == "未做"):
                    props[m.group(1)] = raw
    tail = ""
    i = txt.rfind(NOTE_MARK)
    if i >= 0:
        tail = txt[i + len(NOTE_MARK):].strip("\n").strip()
    return props, tail


def question_note(q, ctx, prev=None) -> str:
    """prev = (props, tail)：上一版笔记里的用户属性与「我的笔记」正文，重导出时保留。"""
    prev = prev or ({}, "")
    keep = prev[0]
    L = []
    kadian_link = ctx["kadian_link"](q)
    cat_link = ctx["cat_link"](q["module"], q["category"])
    paper_link = ctx["paper_link"](q.get("paper"))
    opt = json.loads(q["options"] or "[]")
    answer = (q["answer"] or "").strip()

    L.append("---")
    L.append("type: 题目")
    L.append("qid: %s" % yaml_str(q["qid"]))
    L.append("模块: %s" % yaml_str(q["module"]))
    L.append("大类: %s" % yaml_str(q["category"]))
    L.append("考点: %s" % yaml_str(wikilink(*kadian_link) if kadian_link else ""))
    if q["kadian"] and norm_leaf(q["kadian"]) != q["category"]:
        L.append("细考点: %s" % yaml_str(norm_leaf(q["kadian"])))
    cl = ctx["cluster_link"](q)
    if cl:
        L.append("母题: %s" % yaml_str(wikilink(*cl)))
    L.append("地区: %s" % yaml_str(q["region"]))
    L.append("年份: %s" % yaml_str(q["year"]))
    if paper_link:
        L.append("试卷: %s" % yaml_str(wikilink(*paper_link)))
    L.append("答案: %s" % yaml_str(answer))
    L.append("掌握: %s" % yaml_str(keep.get("掌握", "未做")))
    if keep.get("错因"):
        L.append("错因: %s" % yaml_str(keep["错因"]))
    if keep.get("复习"):
        L.append("复习: %s" % yaml_str(keep["复习"]))
    L.append("题型: %s" % yaml_str({"single": "单选", "multi": "多选", "judge": "判断", "blank": "填空"}.get(q["qtype"], q["qtype"])))
    if (q["n_paper"] or 1) > 1:
        L.append("原卷重复: %d" % q["n_paper"])
    L.append("带图: %s" % ("true" if q["has_image"] else "false"))
    if q["path"]:
        L.append("源路径: %s" % yaml_str(q["path"]))
    L.append("tags:")
    for t in ("公考", "行测", q["module"], q["category"]):
        L.append("  - %s" % clean_name(t, 40))
    L.append("---")
    L.append("")

    # 出处
    bits = [q["region"] or "未知地区", "%s年" % q["year"] if q["year"] else "", q["paper"] or ""]
    L.append("> [!info] 出处")
    L.append("> %s" % " · ".join(b for b in bits if b))
    if kadian_link:
        L.append("> 考点：%s" % wikilink(*kadian_link))
    if (q["n_paper"] or 1) > 1:
        L.append("> 该题在 %d 份试卷中重复出现（已去重）" % q["n_paper"])
    L.append("")

    # 题干
    L.append("## 题干")
    L.append("")
    L.append(html_to_md(q["stem"]) or "（无题干）")
    L.append("")

    mat_txt = html_to_md(q["material"])
    if not mat_txt and q["material_ref"]:
        mat_txt = html_to_md(ctx["material_body"]((q["material_ref"] or "").strip(), [q])[1])
    if mat_txt:
        L.append("## 材料")
        L.append("")
        L.append(mat_txt)
        L.append("")

    # 选项
    if opt:
        L.append("## 选项")
        L.append("")
        for o in opt:
            txt = html_to_md(o.get("html") or o.get("label") or "").replace("\n", " ").strip()
            tick = " ✅" if o.get("is_answer") else ""
            star = "**" if o.get("is_answer") else ""
            L.append("- %s%s. %s%s%s" % (star, o.get("key", "?"), txt, star, tick))
        L.append("")
        L.append("**答案：%s**" % (answer or "—"))
        L.append("")

    # 标注
    blocks = [
        ("🧩 母题抽象", q["mother"]),
        ("🔗 推理链", strip_fastest_tail(q["reasoning"])),
        ("⚡ 最快解法", q["fastest"]),
        ("⚠ 易错点", q["pitfalls"]),
        ("📘 官方解析", q["analysis"]),
        ("❓ 疑点待复核", q["doubt"]),
    ]
    for title, body in blocks:
        body = html_to_md(body)
        if not body:
            continue
        L.append("## %s" % title)
        L.append("")
        L.append(body)
        L.append("")

    v = ctx["verified"].get(q["qid"])
    if v:
        L.append("## ✅ 联网复核")
        L.append("")
        L.append("- 官方答案：%s；复核答案：%s（%s）" % (v["official_answer"], v["verified_answer"], v["status"]))
        if v["supplement"]:
            L.append("- 补全：%s" % html_to_md(v["supplement"]))
        if v["reasoning"]:
            L.append("- 理由：%s" % html_to_md(v["reasoning"]))
        if v["source_url"]:
            L.append("- 来源：[%s](%s)" % (v["source_name"] or "查看", v["source_url"]))
        L.append("")

    # 关联
    L.append("## 关联")
    L.append("")
    if kadian_link:
        L.append("- 考点：%s" % wikilink(*kadian_link))
    if cat_link and (not kadian_link or cat_link[0] != kadian_link[0]):
        L.append("- 大类：%s" % wikilink(*cat_link))
    if cl:
        L.append("- 母题：%s" % wikilink(*cl))
    if paper_link:
        L.append("- 试卷：%s" % wikilink(*paper_link))
    if q["material_ref"]:
        ml = ctx["material_link"]((q["material_ref"] or "").strip())
        if ml:
            L.append("- 材料组：%s" % wikilink(*ml))
    sib = ctx["siblings"](q)
    if sib:
        L.append("- 同考点其他题：%s" % "，".join(wikilink(*s) for s in sib))
    rel = [x.strip() for x in (q["related"] or "").replace("，", ",").split(",") if x.strip()]
    rel_links = [ctx["q_link"](x) for x in rel if ctx["q_link"](x)]
    if rel_links:
        L.append("- 相似题：%s" % "，".join(wikilink(*r) for r in rel_links[:8]))
    L.append("")
    L.append("## 我的笔记")
    L.append("")
    if prev[1]:
        L.append(prev[1])
    L.append("")
    return "\n".join(L)


def kadian_note(key, qs, ctx, is_category: bool) -> str:
    module, name = key
    years = collections.Counter(q["year"] for q in qs if q["year"])
    regions = collections.Counter(q["region"] for q in qs if q["region"])
    papers = collections.Counter(q["paper"] for q in qs if q["paper"])
    L = []
    L.append("---")
    L.append("type: %s" % ("大类" if is_category else "考点"))
    L.append("模块: %s" % yaml_str(module))
    L.append("题量: %d" % len(qs))
    L.append("tags:")
    L.append("  - 公考")
    L.append("  - 行测")
    L.append("  - %s" % clean_name(module, 40))
    L.append("---")
    L.append("")
    L.append("# %s" % name)
    L.append("")
    if not is_category:
        cat_link = ctx["cat_link"](module, qs[0]["category"])
        if cat_link:
            L.append("> 所属大类：%s" % wikilink(*cat_link))
            L.append(">")
    L.append("> %s 类共有 **%d** 道题，分布于 %d 个地区、%d 个年份。" % (
        module, len(qs), len(regions), len(years)))
    L.append("")

    L.append("## 分布")
    L.append("")
    top_y = "，".join("%s年 %d" % (y, c) for y, c in sorted(years.items(), reverse=True)[:8])
    top_r = "，".join("%s %d" % (r, c) for r, c in regions.most_common(8))
    L.append("- **年份**：%s" % (top_y or "—"))
    L.append("- **地区**：%s" % (top_r or "—"))
    L.append("- **试卷**：%d 份" % len(papers))
    L.append("")

    if not is_category:
        L.append("## 母题摘录")
        L.append("")
        heads, seen = [], set()
        for q in sorted(qs, key=lambda x: -(len(x["mother"] or ""))):
            h = first_sentence(re.sub(r"^>\s*", "", RE_EMBED.sub("", html_to_md(q["mother"]) or "")), 44)
            if h and h not in seen:
                seen.add(h)
                heads.append((h, q))
            if len(heads) >= 8:
                break
        for h, q in heads:
            L.append("- %s（%s）" % (h, wikilink(*ctx["q_link"](q["qid"]))))
        if not heads:
            L.append("- （该考点暂无母题标注）")
        L.append("")
    else:
        subs = ctx["sub_kadian_of"](module, name)
        if subs:
            L.append("## 细分考点")
            L.append("")
            for (k, n) in subs:
                link = ctx["kadian_link_for"](k)
                L.append("- %s（%d 题）" % (wikilink(*link) if link else k[1], n))
            L.append("")

    L.append("## 题目")
    L.append("")
    L.append("> 按年份倒序，最多列记 %d 题。" % ctx["list_cap"])
    L.append("")
    shown = sorted(qs, key=lambda x: (-int(x["year"] or 0), x["region"] or "", x["qid"]))[: ctx["list_cap"]]
    for q in shown:
        stem = snippet(html_to_md(q["stem"]))
        L.append("- %s · %s · %s —— %s" % (
            q["year"] or "—", q["region"] or "—", wikilink(*ctx["q_link"](q["qid"])), stem))
    if len(qs) > len(shown):
        L.append("- … 其余 %d 题见 [真题浏览]（可用 Dataview 列出全部）" % (len(qs) - len(shown)))
    L.append("")
    return "\n".join(L)


def material_note(title, body, members, ctx) -> str:
    L = ["---", "type: 材料", "题量: %d" % len(members),
         "地区: %s" % yaml_str(members[0]["region"]), "年份: %s" % yaml_str(members[0]["year"]),
         "---", ""]
    L.append("# %s" % title)
    L.append("")
    if body:
        L.append(html_to_md(body))
        L.append("")
    L.append("## 本组题目")
    L.append("")
    for q in members:
        L.append("- %s · %s · %s" % (q["year"], q["region"], wikilink(*ctx["q_link"](q["qid"]))))
    L.append("")
    return "\n".join(L)


def cluster_note(name, members, ctx) -> str:
    ks = collections.Counter()
    for q in members:
        leaf = norm_leaf(q["kadian"]) or q["category"]
        ks[(q["module"], leaf)] += 1
    L = ["---", "type: 母题", "题量: %d" % len(members),
         "地区: %s" % yaml_str("%d 个" % len({q['region'] for q in members})),
         "---", ""]
    L.append("# %s" % name)
    L.append("")
    L.append("> 由 LLM 聚类生成，覆盖 **%d** 道题、%d 个考点。" % (len(members), len(ks)))
    L.append("")
    L.append("## 主要考点")
    L.append("")
    for (module, leaf), n in ks.most_common(10):
        link = ctx["kadian_link_for"]((module, leaf))
        L.append("- %s — %d 题" % (wikilink(*link) if link else leaf, n))
    L.append("")
    L.append("## 题目")
    L.append("")
    for q in sorted(members, key=lambda x: (-int(x["year"] or 0), x["qid"]))[: ctx["list_cap"]]:
        L.append("- %s · %s · %s —— %s" % (q["year"] or "—", q["region"] or "—",
                                          wikilink(*ctx["q_link"](q["qid"])),
                                          snippet(html_to_md(q["stem"]), 44)))
    if len(members) > ctx["list_cap"]:
        L.append("- … 其余 %d 题" % (len(members) - ctx["list_cap"]))
    L.append("")
    return "\n".join(L)


def paper_note(paper, rows, ctx) -> str:
    qs = [ctx["qmap"][qid] for _, qid in sorted(rows) if qid in ctx["qmap"]]
    if not qs:
        return ""
    L = ["---", "type: 试卷", "地区: %s" % yaml_str(qs[0]["region"]), "年份: %s" % yaml_str(qs[0]["year"]),
         "题量: %d" % len(qs), "---", ""]
    L.append("# %s" % paper)
    L.append("")
    L.append("> %s · %s 年 · %d 题" % (qs[0]["region"], qs[0]["year"], len(qs)))
    L.append("")
    L.append("按原卷题序列出：")
    L.append("")
    for i, q in enumerate(qs, 1):
        stem = snippet(html_to_md(q["stem"]), 44)
        L.append("%d. %s · %s —— %s" % (i, wikilink(*ctx["q_link"](q["qid"])), q["category"], stem))
    L.append("")
    return "\n".join(L)


def index_note(title, subtitle, qs, ctx, group_by, row_link=None) -> str:
    L = ["---", "type: 索引", "---", "", "# %s" % title, "", "> %s" % subtitle, ""]
    groups = collections.defaultdict(list)
    for q in qs:
        key = q.get(group_by) or "未分类"
        groups[key].append(q)
    total = len(qs)
    label = {"category": "大类", "year": "年份", "region": "地区"}.get(group_by, group_by)
    L.append("| %s | 题量 | 占比 |" % label)
    L.append("| :--- | --: | --: |")
    for key, items in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        L.append("| %s | %d | %.1f%% |" % (key, len(items), 100.0 * len(items) / max(total, 1)))
    L.append("")
    rows = []
    for key, items in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        link = row_link(key, items) if row_link else None
        rows.append("- %s — %d 题" % (wikilink(*link) if link else key, len(items)))
    if rows:
        L.append("## 按%s查看" % label)
        L.append("")
        L.extend(rows)
        L.append("")
    return "\n".join(L)


# --------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=DEFAULT_DB)
    ap.add_argument("--out", default=os.path.join(HERE, "vault"))
    ap.add_argument("--module", default="")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--annotated-only", action="store_true", help="只导出有母题/推理链/最快解法的题")
    ap.add_argument("--no-images", action="store_true", help="不复制 90-图片")
    ap.add_argument("--all-images", action="store_true", help="复制全部配图（默认只复制被引用的）")
    ap.add_argument("--no-papers", action="store_true", help="不生成试卷笔记")
    ap.add_argument("--min-kadian", type=int, default=2, help="细考点少于 N 题则并入大类")
    ap.add_argument("--list-cap", type=int, default=200, help="考点页最多列题数")
    ap.add_argument("--cluster-map", default="", help='JSON: {"qid": "母题簇名"}，用于接入 LLM 聚类结果')
    args = ap.parse_args()

    t0 = time.time()
    print("[1/6] 读取题库 %s" % args.db)
    qs, apps, mats, verified = load(args.db, args)
    if not qs:
        sys.exit("没有匹配的题目，检查 --module / --limit")
    print("      题目 %d 道，试卷 %d 份，材料 %d 组" % (len(qs), len(apps), len(mats)))

    cluster_map, clbase = {}, {}
    if args.cluster_map:
        try:
            with open(args.cluster_map, encoding="utf-8") as f:
                raw = json.load(f)
        except Exception as e:
            sys.exit("cluster-map 读取失败：%s" % e)
        known = {q["qid"] for q in qs}
        cluster_map = {str(k): str(v).strip() for k, v in raw.items()
                       if str(v).strip() and str(k) in known}
        print("      cluster-map：命中 %d / %d 题，%d 个母题簇" % (
            len(cluster_map), len(known), len(set(cluster_map.values()))))

    out = os.path.abspath(args.out)
    dirs = {
        "q": os.path.join(out, "01-题目"),
        "k": os.path.join(out, "02-考点"),
        "m": os.path.join(out, "03-材料"),
        "p": os.path.join(out, "04-试卷"),
        "i": os.path.join(out, "00-总览"),
    }
    if cluster_map:
        dirs["c"] = os.path.join(out, "05-母题")
    for d in dirs.values():
        os.makedirs(d, exist_ok=True)

    # ---- 基名登记 ----------------------------------------------------------
    reg = Registry()
    qbase = {}
    for q in qs:
        leaf = norm_leaf(q["kadian"]) or q["category"]
        short = clean_name(leaf, 22)
        qbase[q["qid"]] = reg.claim(clean_name("Q-%s %s%s %s" % (
            q["qid"], q["region"] or "", q["year"] or "", short), 60))

    # 考点键：先按 (模块, 叶子) 归并
    kq_raw = collections.defaultdict(list)
    for q in qs:
        leaf = norm_leaf(q["kadian"]) or q["category"]
        kq_raw[(q["module"], leaf)].append(q)
    # 大类键总是存在（大类笔记收录该大类全部题目）
    cats = collections.defaultdict(list)
    for q in qs:
        cats[(q["module"], q["category"])].append(q)
    # 细考点笔记：叶子就是大类名 → 交给大类笔记；题量过少 → 回退到大类链接
    kq = {}
    for key, items in kq_raw.items():
        if key in cats:
            continue
        if len(items) < args.min_kadian:
            continue
        kq[key] = items

    kbase, cbase = {}, {}
    for key in sorted(kq):
        kbase[key] = reg.claim(clean_name(key[1], 50))
    for key in sorted(cats):
        cbase[key] = reg.claim(clean_name(key[1], 50))

    mbase, mtitle, mbody = {}, {}, {}
    for q in qs:                                   # 先登记，再在写题前求值
        ref = (q["material_ref"] or "").strip()
        if not ref or ref in mbase:
            continue
        mbase[ref] = None                          # 占位，标题求完再登记
    M_REF_RE = re.compile(r"^M[0-9a-f]{12,}$")
    for ref in list(mbase):
        if ref in mats:
            title, body = mats[ref].get("title") or ref, mats[ref].get("body") or ""
        else:
            title = ref.split(" ", 1)[1] if " " in ref else ref
            body = ""
            for q in qs:                           # 优先用 owner 题的正文
                if (q["material_ref"] or "").strip() == ref and q["qid"] == ref.split(" ", 1)[0]:
                    body = q["material"] or ""
                    break
            if not body:
                body = next((q["material"] or "" for q in qs
                             if (q["material_ref"] or "").strip() == ref), "")
        mtitle[ref], mbody[ref] = title, body
        mbase[ref] = reg.claim(clean_name("材料-%s" % title, 56))
    pbase = {}
    if not args.no_papers:
        for paper in sorted(p for p in apps if p):
            pbase[paper] = reg.claim(clean_name("试卷-%s" % paper, 60))

    for name in sorted(set(cluster_map.values())):
        clbase[name] = reg.claim(clean_name("母题-%s" % name, 56))

    idx_base = {}
    for module in {q["module"] for q in qs}:
        idx_base[("module", module)] = reg.claim(clean_name("模块-%s" % module, 30))
    for region in {q["region"] for q in qs}:
        idx_base[("region", region)] = reg.claim(clean_name("地区-%s" % region, 30))
    for year in {q["year"] for q in qs if q["year"]}:
        idx_base[("year", year)] = reg.claim(clean_name("年份-%s" % year, 30))

    # ---- 上下文 ------------------------------------------------------------
    sib_index = collections.defaultdict(list)
    for key, items in kq.items():
        for q in items:
            sib_index[q["qid"]] = (key, items)

    qmap = {q["qid"]: q for q in qs}

    def _q_link(qid, display=None):
        b = qbase.get(qid)
        return (b, display) if b else None

    def _kadian_link(q):
        leaf = norm_leaf(q["kadian"]) or q["category"]
        key = (q["module"], leaf)
        if key in kbase:
            return (kbase[key], leaf)
        key = (q["module"], q["category"])
        return (cbase[key], q["category"]) if key in cbase else None

    def _kadian_link_for(key):
        if key in kbase:
            return (kbase[key], key[1])
        return (cbase[key], key[1]) if key in cbase else None

    def _cat_link(module, category):
        key = (module, category)
        return (cbase[key], category) if key in cbase else None

    def _paper_link(paper):
        if not paper or paper not in pbase:
            return None
        return (pbase[paper], paper)

    def _material_link(ref):
        return (mbase[ref], mtitle[ref]) if ref in mbase else None

    def _cluster_link(q):
        name = cluster_map.get(q["qid"])
        return (clbase[name], name) if name else None

    def _material_body(ref, members):
        return mtitle.get(ref, ""), mbody.get(ref, "")

    def _siblings(q, cap=12):
        key, items = sib_index.get(q["qid"], (None, []))
        out = []
        for o in sorted(items, key=lambda x: -int(x["year"] or 0)):
            if o["qid"] != q["qid"] and o["qid"] in qbase:
                out.append(_q_link(o["qid"]))
            if len(out) >= cap:
                break
        return out

    def _sub_kadian_of(module, category):
        rows = [(k, len(v)) for k, v in kq.items()
                if k[0] == module and k[1] != category and all(q["category"] == category for q in v)]
        return sorted(rows, key=lambda kv: -kv[1])[:30]

    ctx = {
        "verified": verified, "qmap": qmap, "list_cap": args.list_cap,
        "q_link": _q_link, "kadian_link": _kadian_link, "kadian_link_for": _kadian_link_for,
        "cat_link": _cat_link, "paper_link": _paper_link, "material_link": _material_link,
        "material_body": _material_body, "cluster_link": _cluster_link,
        "siblings": _siblings, "sub_kadian_of": _sub_kadian_of,
    }

    # ---- 写题目 ------------------------------------------------------------
    print("[2/6] 写题目笔记")
    written = 0
    img_refs_needed = set()
    for q in qs:
        d = os.path.join(dirs["q"], clean_name(q["module"] or "未分模块", 20))
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, qbase[q["qid"]] + ".md")
        txt = question_note(q, ctx, read_prev(path))
        with open(path, "w", encoding="utf-8") as f:
            f.write(txt)
        for m in RE_EMBED.finditer(txt):
            img_refs_needed.add(img_basename(m.group(1)))
        written += 1
        if written % 5000 == 0:
            print("      … %d/%d" % (written, len(qs)))

    # ---- 写考点 ------------------------------------------------------------
    print("[3/6] 写考点笔记")
    for (module, name), items in cats.items():
        d = os.path.join(dirs["k"], clean_name(module, 20))
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, cbase[(module, name)] + ".md"), "w", encoding="utf-8") as f:
            f.write(kadian_note((module, name), items, ctx, True))
    for (module, name), items in kq.items():
        d = os.path.join(dirs["k"], clean_name(module, 20))
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, kbase[(module, name)] + ".md"), "w", encoding="utf-8") as f:
            f.write(kadian_note((module, name), items, ctx, False))

    # ---- 写材料 ------------------------------------------------------------
    print("[4/6] 写材料组 / 试卷")
    mat_members = collections.defaultdict(list)
    for q in qs:
        ref = (q["material_ref"] or "").strip()
        if ref:
            mat_members[ref].append(q)
    n_mat = 0
    for ref, members in mat_members.items():
        title, body = ctx["material_body"](ref, members)
        if not title and not body:
            continue
        with open(os.path.join(dirs["m"], mbase[ref] + ".md"), "w", encoding="utf-8") as f:
            f.write(material_note(title, body, sorted(members, key=lambda x: x["qid"]), ctx))
        n_mat += 1

    n_cluster = 0
    if cluster_map:
        groups = collections.defaultdict(list)
        for q in qs:
            name = cluster_map.get(q["qid"])
            if name:
                groups[name].append(q)
        for name, members in groups.items():
            with open(os.path.join(dirs["c"], clbase[name] + ".md"), "w", encoding="utf-8") as f:
                f.write(cluster_note(name, members, ctx))
            n_cluster += 1

    n_paper = 0
    if not args.no_papers:
        for paper, rows in apps.items():
            if paper not in pbase:
                continue
            txt = paper_note(paper, rows, ctx)
            if not txt:
                continue
            with open(os.path.join(dirs["p"], pbase[paper] + ".md"), "w", encoding="utf-8") as f:
                f.write(txt)
            n_paper += 1

    # ---- 索引 --------------------------------------------------------------
    print("[5/6] 写索引")
    mod_n = collections.Counter(q["module"] for q in qs)
    reg_n = collections.Counter(q["region"] for q in qs)
    yr_n = collections.Counter(q["year"] for q in qs)
    for module, n in mod_n.most_common():
        sub = [q for q in qs if q["module"] == module]
        idx = idx_base[("module", module)]
        with open(os.path.join(dirs["i"], idx + ".md"), "w", encoding="utf-8") as f:
            f.write(index_note(module, "共 %d 题 · %d 个大类" % (n, len({q['category'] for q in sub})), sub, ctx,
                               "category", lambda k, items, m=module: ctx["cat_link"](m, k)))
    for region, n in reg_n.most_common():
        idx = idx_base[("region", region)]
        with open(os.path.join(dirs["i"], idx + ".md"), "w", encoding="utf-8") as f:
            f.write(index_note(region, "共 %d 题" % n, [q for q in qs if q["region"] == region], ctx, "year",
                               lambda k, items: (idx_base[("year", k)], "%s 年" % k) if ("year", k) in idx_base else None))
    for year, n in sorted(yr_n.items(), reverse=True):
        if not year:
            continue
        idx = idx_base[("year", year)]
        with open(os.path.join(dirs["i"], idx + ".md"), "w", encoding="utf-8") as f:
            f.write(index_note("%s 年" % year, "共 %d 题" % n, [q for q in qs if q["year"] == year], ctx, "region",
                               lambda k, items: (idx_base[("region", k)], k) if ("region", k) in idx_base else None))

    # ---- 图片 --------------------------------------------------------------
    n_img = 0
    if not args.no_images and os.path.isdir(IMG_SRC):
        dst = os.path.join(out, "09-图片")
        os.makedirs(dst, exist_ok=True)
        src_index = {}
        for base, _, fs in os.walk(IMG_SRC):
            for fn in fs:
                src_index.setdefault(fn, os.path.join(base, fn))
        want = src_index.keys() if args.all_images else img_refs_needed
        miss = added = 0
        for name in want:
            src = src_index.get(name)
            if not src:
                miss += 1
                continue
            out_p = os.path.join(dst, name)
            if not os.path.exists(out_p):
                shutil.copy2(src, out_p)
                added += 1
        n_img = len(os.listdir(dst))
        print("      图片 %d 张（本次新增 %d%s）" % (n_img, added, "，源缺 %d" % miss if miss else ""))

    # ---- README ------------------------------------------------------------
    readme = readme_text(qs, kbase, cbase, mats, mod_n, reg_n, yr_n, n_paper, n_mat, args,
                         has_cluster=bool(cluster_map))
    with open(os.path.join(out, "README.md"), "w", encoding="utf-8") as f:
        f.write(readme)

    # ---- Obsidian 最小配置 --------------------------------------------------
    conf_dir = os.path.join(out, ".obsidian")
    os.makedirs(conf_dir, exist_ok=True)
    app_json = os.path.join(conf_dir, "app.json")
    if not os.path.exists(app_json):
        with open(app_json, "w", encoding="utf-8") as f:
            json.dump({"attachmentFolderPath": "09-图片",
                       "alwaysUpdateLinks": True,
                       "showUnsupportedFiles": False}, f, ensure_ascii=False, indent=2)

    # ---- 校验 --------------------------------------------------------------
    print("[6/6] 校验 wikilink")
    stats, bad_links, miss_img = validate(out)
    print("      笔记 %d 篇，解析成功链接 %d 条，断链 %d 条，缺图 %d 处" % (
        stats["notes"], stats["links"], len(bad_links), len(miss_img)))
    for b in bad_links[:8]:
        print("        ✗ %s → [[%s]]" % (b[0], b[1]))
    if miss_img and args.no_images:
        print("        （缺图是因为本次用了 --no-images）")
    elif miss_img:
        print("        （这些图在源仓库 90-图片/ 里本来就没有，不是导出问题）")

    dt = time.time() - t0
    print("\n完成：%s" % out)
    print("  题目 %d · 大类 %d · 考点 %d · 材料 %d · 试卷 %d · 图片 %d · 用时 %.1fs" % (
        len(qs), len(cats), len(kq), n_mat, n_paper, n_img, dt))
    return 0


def readme_text(qs, kbase, cbase, mats, mod_n, reg_n, yr_n, n_paper, n_mat, args, has_cluster=False) -> str:
    total = len(qs)
    ann = sum(1 for q in qs if q["mother"])
    L = []
    L.append("---\ntype: 索引\n---\n")
    L.append("# 考公行测知识库\n")
    L.append("> 由 `GongkaoNaoku`（去重行测真题库）导出。共 **%s** 题 · **%d** 个大类 · **%d** 个细分考点 · **%d** 份试卷 · **%s** 组材料。" % (
        f"{total:,}", len(cbase), len(kbase), n_paper, f"{n_mat:,}"))
    if n_mat < len(mats):
        L.append("> （材料表共 %s 组，本批导出实际引用 %s 组。）" % (f"{len(mats):,}", f"{n_mat:,}"))
    L.append("> 其中 **%s** 题带完整深度标注（母题 / 推理链 / 最快解法 / 易错点），占 %.0f%%。\n" % (
        f"{ann:,}", 100.0 * ann / max(total, 1)))
    L.append("## 怎么用\n")
    L.append("1. **从考点进**：`02-考点/` 是大类与细分考点，每篇底部按年份列出该考点的全部题目。")
    L.append("2. **从试卷进**：`04-试卷/` 每篇按原卷题序排列，适合整卷刷题时对照。")
    L.append("3. **从地区/年份进**：`00-总览/地区-*.md`、`00-总览/年份-*.md`。")
    L.append("4. **看图谱**：右侧栏 → 图谱。题目 → 考点 → 相似题构成三跳网络。")
    L.append("   建议在图谱设置里把 `01-题目` 的过滤关掉或调低，只看考点层，否则 2.7 万个点会很密。\n")
    L.append("## 模块分布\n")
    L.append("| 模块 | 题量 | 占比 |")
    L.append("| :--- | --: | --: |")
    for m, n in mod_n.most_common():
        L.append("| %s | %s | %.1f%% |" % (m, f"{n:,}", 100.0 * n / total))
    L.append("")
    L.append("## 备考怎么用（每周循环）\n")
    have_profile = [x for x in ("考情-国考", "考情-浙江省考", "考情-对比")
                    if os.path.exists(os.path.join(os.path.dirname(os.path.abspath(__file__)), "vault", "00-总览", x + ".md"))]
    if have_profile:
        L.append("1. 先读 " + " / ".join("[[%s]]" % x for x in have_profile) +
                 "：哪些考点年年考、占比在涨还是在跌。")
    else:
        L.append("1. 先跑 `python3 prep.py profile`，生成 `00-总览/考情-国考.md`、`考情-浙江省考.md`：哪些考点年年考、占比在涨还是在跌。")
    L.append("2. 按里面的「优先投入顺序」打开考点笔记，底部就是按年份排的题。")
    L.append("3. 做完一题，把属性 `掌握` 改成 `错` / `半懂` / `对`；错的再填一句 `错因`。")
    L.append("   正文末尾的 `## 我的笔记` 区随便写，**重导出不会覆盖**（`掌握`、`错因`、`复习` 这三个属性同样保留）。")
    L.append("4. 每周跑一次 `python3 prep.py diagnose`，生成 `00-总览/诊断-薄弱点.md`：")
    L.append("   把「我错的」和「考得多的」交叉排序，直接给出一周该补什么。\n")
    L.append("## 笔记里有什么\n")
    L.append("每道题是一篇笔记，frontmatter 可直接被 Dataview 查询：\n")
    L.append("```yaml")
    L.append("type: 题目")
    L.append("qid: \"1788646\"")
    L.append("模块: \"判断推理\"")
    L.append("大类: \"图形推理\"")
    L.append("考点: \"[[字符位置规律]]\"")
    L.append("地区: \"江苏\"")
    L.append("年份: \"2016\"")
    L.append("试卷: \"[[试卷-2016年江苏省公务员录用考试《行测》题（A类）]]\"")
    L.append("答案: \"C\"")
    L.append("```\n")
    L.append("安装 **Dataview** 插件后可以这样查：\n")
    L.append("````markdown")
    L.append("```dataview")
    L.append("TABLE 地区, 年份, 答案, 考点")
    L.append('FROM "01-题目/判断推理"')
    L.append('WHERE 大类 = "图形推理" AND 年份 >= "2022"')
    L.append("SORT 年份 DESC")
    L.append("LIMIT 50")
    L.append("```")
    L.append("````\n")
    L.append("或者查某个考点的全部题目：\n")
    L.append("````markdown")
    L.append("```dataview")
    L.append("LIST FROM [[字符位置规律]]")
    L.append("SORT 年份 DESC")
    L.append("```")
    L.append("````\n")
    L.append("## 结构说明\n")
    L.append("| 目录 | 内容 |")
    L.append("| :--- | :--- |")
    L.append("| `00-总览/` | 模块 / 地区 / 年份索引 |")
    L.append("| `01-题目/<模块>/` | 一题一篇，`Q-<qid> 地区年份 考点` |")
    L.append("| `02-考点/` | 大类 + 细分考点，题量、分布、母题摘录、题目清单 |")
    L.append("| `03-材料/` | 资料分析共用材料组 |")
    L.append("| `04-试卷/` | 按原卷题序的整卷 |")
    if has_cluster:
        L.append("| `05-母题/` | LLM 聚类出的母题簇，每簇聚合同一解题模型的题目 |")
    L.append("| `09-图片/` | 题干与选项配图 |\n")
    L.append("## 还缺的一层：母题 / 方法 / 易错点\n")
    L.append("这套题库的 `母题`、`最快解法`、`易错点` 是**逐题自由文本**，")
    L.append("实测 11,279 条母题里几乎没有两条完全重复，所以无法靠字符串直接聚成公共节点。")
    L.append("要得到「母题 / 解题方法 / 易错陷阱」这三类共享节点，需要一次 LLM 聚类：\n")
    L.append("1. 按考点分批（单个考点内的题通常 2–50 道，一次能喂完）；")
    L.append("2. 让模型把该考点下的母题归并成 1–5 个「母题模型」，方法归并成「解法」，易错归并成「陷阱」；")
    L.append("3. 产出 `{\"qid\": \"母题簇名\"}` 的 JSON；")
    L.append("4. `python3 export_vault.py --cluster-map clusters.json` 重跑，就会立刻多出母题节点与 `题目 → 母题` 边。\n")
    L.append("## 数据来源\n")
    L.append("题库来自 [GongkaoNaoku](https://github.com/jangviktor-web/GongkaoNaoku)，")
    L.append("其原始语料来自 [ERRRC/xingcezhenti](https://github.com/ERRRC/xingcezhenti)，")
    L.append("真题为考生回忆版整理，仅供个人学习使用。\n")
    L.append("---\n")
    L.append("*导出时间：%s*" % datetime.now().strftime("%Y-%m-%d %H:%M"))
    return "\n".join(L) + "\n"


def validate(root: str):
    """扫描所有 .md：收集笔记与附件基名 → 检查每条 [[link]] 是否可解析。

    返回 (统计, 真断链, 缺图)。fenced code block 里的示例链接不参与校验。
    """
    notes, existing, links = 0, set(), 0
    bad, missing_img = [], []
    files, attachments = [], set()
    for base, _, fnames in os.walk(root):
        for fn in fnames:
            name, ext = os.path.splitext(fn)
            existing.add(name.lower())
            existing.add(fn.lower())
            if ext.lower() in (".webp", ".png", ".jpg", ".jpeg", ".gif", ".svg"):
                attachments.add(name.lower())
            if ext == ".md":
                files.append(os.path.join(base, fn))
    link_re = re.compile(r"!?\[\[([^\]\|#]+)")
    fence_re = re.compile(r"^(`{3,}|~{3,}).*?^\1", re.S | re.M)
    for p in files:
        notes += 1
        with open(p, encoding="utf-8") as f:
            txt = f.read()
        for m in link_re.finditer(fence_re.sub("", txt)):
            target = m.group(1).strip()
            if not target:
                continue
            links += 1
            if target.lower() in existing:
                continue
            rel = os.path.relpath(p, root)
            if target.lower().endswith((".webp", ".png", ".jpg", ".jpeg", ".gif", ".svg")):
                missing_img.append((rel, target))
                existing.add(target.lower())          # 图片整批未导出时只报一次
            else:
                bad.append((rel, target))
    return {"notes": notes, "links": links}, bad, missing_img


if __name__ == "__main__":
    sys.exit(main())
