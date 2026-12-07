#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
prep.py —— 在 export_vault.py 造出的 Obsidian 库上，做「考情」和「诊断」两件事。

    python3 prep.py profile                  # 国考 / 浙江省考 的考点考频画像 → 00-总览/考情-*.md
    python3 prep.py diagnose                 # 读你标的「掌握/错因」→ 00-总览/诊断-薄弱点.md
    python3 prep.py profile --exam 国考       # 只做一场
    python3 prep.py diagnose --days 7         # 只统计最近 7 天复习过的

工作方式：
  profile  只读 kaogong.db，统计每场考试每个考点「出现过几年、年均几题、近三年升降」。
  diagnose 只读 vault，扫描每道题笔记 frontmatter 里的 掌握 / 错因，
           再和考频做交叉，输出「考得多 + 我错得多」的优先级清单。

两者都不改题目笔记，可以随便重跑。
"""
from __future__ import annotations

import argparse
import collections
import json
import math
import os
import re
import sqlite3
import sys
from datetime import date, datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DB = os.path.join(HERE, "GongkaoNaoku", "kaogong.db")
DEFAULT_VAULT = os.path.join(HERE, "vault")

SEP = re.compile(r"\s+/\s+")
RE_PAREN_CN = re.compile(r"（[^（）]*）")
RE_PAREN_EN = re.compile(r"\([^()]*\)")
RE_KEEP = re.compile(r"^(掌握|错因|复习)\s*:\s*(.*)$")

MASTERY_WRONG = {"错", "做错", "×", "x", "X"}
MASTERY_HALF = {"半懂", "含糊", "猜对", "△"}
MASTERY_OK = {"对", "会", "○", "√"}


def norm_leaf(kadian: str) -> str:
    parts = SEP.split((kadian or "").strip())
    leaf = parts[-1].strip() if parts else ""
    prev = None
    while prev != leaf:
        prev = leaf
        leaf = RE_PAREN_CN.sub("", leaf).strip()
        leaf = RE_PAREN_EN.sub("", leaf).strip()
    return leaf.strip(" 、-/")


def unquote(raw: str) -> str:
    raw = raw.strip()
    if raw.startswith('"'):
        try:
            return json.loads(raw)
        except Exception:
            return raw.strip('"')
    return raw


# --------------------------------------------------------------------------
# 考频（从数据库算，和 diagnose 共用）
# --------------------------------------------------------------------------
def load_freq(db_path: str, regions):
    """返回 {(region, module, leaf): {"years": set, "n": int}}"""
    if not os.path.exists(db_path):
        sys.exit("找不到 %s" % db_path)
    con = sqlite3.connect(db_path)
    freq = collections.defaultdict(lambda: {"years": set(), "n": 0})
    for region, module, kadian, category, year in con.execute(
            "SELECT region,module,kadian,category,year FROM questions"):
        if regions and region not in regions:
            continue
        leaf = norm_leaf(kadian) or category
        d = freq[(region, module, leaf)]
        d["n"] += 1
        if year:
            d["years"].add(year)
    con.close()
    return freq


def valid_years(db_path: str, region: str, ratio: float = 0.5):
    con = sqlite3.connect(db_path)
    per = dict(con.execute(
        "SELECT year, COUNT(*) FROM questions WHERE region=? GROUP BY year", (region,)).fetchall())
    con.close()
    if not per:
        return [], per
    top = max(per.values())
    keep = sorted(y for y, n in per.items() if n >= max(50, top * ratio))
    return keep, per


def category_matrix(db_path: str, region: str, key: str = "module", limit: int = 10):
    """返回 (rows=[(category, {year: n})], years)"""
    con = sqlite3.connect(db_path)
    cells = collections.defaultdict(lambda: collections.Counter())
    for y, cat, n in con.execute(
            f"SELECT year, {key}, COUNT(*) FROM questions WHERE region=? GROUP BY 1,2", (region,)):
        if y:
            cells[cat][y] += n
    con.close()
    years = sorted({y for c in cells.values() for y in c})
    order = sorted(cells, key=lambda c: -sum(cells[c].values()))[:limit]
    return [(c, cells[c]) for c in order], years


# --------------------------------------------------------------------------
# 写考情
# --------------------------------------------------------------------------
def profile_one(db_path, region, vault, freq, title):
    years, per_year = valid_years(db_path, region)
    if not years:
        return None
    total = sum(per_year.values())
    ny = len(years)
    thin = [y for y in sorted(per_year) if y not in years]
    L = ["---", "type: 考情", "考试: %s" % json.dumps(region, ensure_ascii=False), "---", ""]
    L.append("# %s · 考情画像" % title)
    L.append("")
    L.append("> 题库里 %s 共 **%d** 题，覆盖 %s–%s 共 %d 个年份；%d 个年份题量完整，参与统计。" % (
        region, total, min(per_year), max(per_year), len(per_year), ny))
    if thin:
        L.append(">")
        L.append("> 未计入（回忆版缺题）：%s。" % "、".join(thin))
    L.append(">")
    if region == "国考":
        L.append("> ⚠️ 国考 2022 年起分副省/地市/执法三套卷，题库把三套合并去重，**每年采集题量少于真实卷面**；"
                 "所以下面看**占比**和**出现年数**，不要看绝对题量。")
    else:
        L.append("> ⚠️ 题库是考生回忆版整理，**每年采集题量可能少于真实卷面**；"
                 "所以下面看**占比**和**出现年数**，不要看绝对题量。")
    L.append("")

    rows, ys = category_matrix(db_path, region, "module", 8)
    ys = [y for y in ys if y in years]
    tot_by_year = {y: sum(cell.get(y, 0) for _, cell in rows) for y in ys}

    L.append("## 模块占比（每年）")
    L.append("")
    L.append("| | " + " | ".join(ys) + " | 近三年均值 |")
    L.append("| :--- |" + " --: |" * (len(ys) + 1))
    med = sorted(tot_by_year.values())[len(tot_by_year) // 2]
    thin_marks = []
    cells = []
    for y in ys:
        n = tot_by_year[y]
        if n < med * 0.85:
            cells.append("%d ⚠️" % n)
            thin_marks.append("%s（%d 题）" % (y, n))
        else:
            cells.append(str(n))
    L.append("| *采集题量* | %s | %d |" % (" | ".join(cells), sum(tot_by_year.values()) // max(len(ys), 1)))
    recent = ys[-3:]
    for cat, cell in rows:
        shares = [100.0 * cell.get(y, 0) / max(tot_by_year[y], 1) for y in ys]
        ravg = sum(100.0 * cell.get(y, 0) / max(tot_by_year[y], 1) for y in recent) / max(len(recent), 1)
        L.append("| **%s** | %s | %.0f%% |" % (
            cat, " | ".join("%.0f%%" % v for v in shares), ravg))
    L.append("")
    if thin_marks:
        L.append("⚠️ 这些年份采集量偏低（回忆版缺题），占比可能失真——不代表当年真少考：%s。" % "、".join(thin_marks))
        L.append("")

    # 结构变化：按占比，不按绝对题量
    early = [y for y in ys if y not in recent]
    trend = []
    for cat, cell in rows:
        f = lambda scope: sum(100.0 * cell.get(y, 0) / max(tot_by_year[y], 1) for y in scope) / max(len(scope), 1)
        a, b = f(recent), f(early) if early else 0.0
        if b == 0 and a >= 2:
            trend.append("**%s**：近三年才成体系考（占 %.0f%%），老卷子里几乎没有" % (cat, a))
        elif b >= 2 and a == 0:
            trend.append("**%s**：近三年不再出现（此前占 %.0f%%）" % (cat, b))
        elif abs(a - b) >= 3:
            trend.append("**%s**：占 %s %.0f%% → %.0f%%" % (cat, "上升" if a > b else "收缩", b, a))
    if trend:
        L.append("### 结构变化")
        L.append("")
        for t in trend:
            L.append("- " + t)
        L.append("")

    # 必考清单
    need = math.ceil(ny * 0.8)
    L.append("## 必考清单")
    L.append("")
    L.append("> 口径：在 %d 个完整年份里出现 ≥%d 年的考点。年覆盖是最抗「回忆版缺题」的指标。" % (ny, need))
    L.append("")
    items = []
    for (r, module, leaf), d in freq.items():
        if r != region:
            continue
        cover = len(d["years"] & set(years))
        if cover >= need:
            items.append((module, leaf, cover, d["n"] / max(cover, 1), d["n"]))
    items.sort(key=lambda x: -x[3])
    L.append("| 考点 | 出现年数 | 题库年均题量 | 累计 |")
    L.append("| :--- | --: | --: | --: |")
    for module, leaf, cover, avg_n, n in items[:30]:
        L.append("| %s | %d/%d | %.1f | %d |" % (leaf, cover, ny, avg_n, n))
    L.append("")
    if not items:
        L.append("（没有稳定到 80% 年份的细考点，按大类准备即可。）")
        L.append("")

    L.append("## 优先投入顺序")
    L.append("")
    for i, (module, leaf, cover, avg_n, n) in enumerate(items[:8], 1):
        L.append("%d. **%s** — %d/%d 年出现，题库年均 %.1f 题。%s" % (
            i, leaf, cover, ny, avg_n,
            "主力题型，练到看题干就出套路。" if avg_n >= 8 else "量不大但年年考，属于必须拿住的基础分。"))
    L.append("")
    L.append("## 这份报告怎么用")
    L.append("")
    L.append("1. 先按「优先投入顺序」把前 4 个考点的题刷一遍：在库里打开考点笔记，底部就是按年份排的题。")
    L.append("2. 每做完一题，把笔记属性里的 `掌握` 改成 `错` / `半懂` / `对`，错的再填一句 `错因`。")
    L.append("3. 一周后跑 `python3 prep.py diagnose`，会生成「考得多 + 我错得多」的排序，按那个补。")
    L.append("")
    return "\n".join(L)


def compare_note(db_path, regions, title="国考 vs 浙江省考"):
    rows = {}
    for region in regions:
        years, per = valid_years(db_path, region)
        if not years:
            continue
        con = sqlite3.connect(db_path)
        cnt = dict(con.execute(
            "SELECT module,COUNT(*) FROM questions WHERE region=? GROUP BY 1", (region,)).fetchall())
        con.close()
        tot = sum(cnt.values())
        rows[region] = (cnt, tot, len(years))
    if len(rows) < 2:
        return None
    mods = sorted({m for r in rows for m in rows[r][0]}, key=lambda m: -sum(rows[r][0].get(m, 0) for r in rows))
    L = ["---", "type: 考情", "---", "", "# %s · 结构差异" % title, ""]
    L.append("> 用模块占比看两场考试的重心差异，占比差 ≥3 个百分点才列出来。")
    L.append("")
    head = list(rows)
    L.append("| 模块 | " + " | ".join("%s 占比" % r for r in head) + " | 差异 |")
    L.append("| :--- |" + " --: |" * len(head) + " --: |")
    for m in mods:
        shares = [100.0 * rows[r][0].get(m, 0) / rows[r][1] for r in head]
        diff = shares[0] - shares[-1]
        if abs(diff) < 3:
            continue
        L.append("| %s | %s | %+.0f pp |" % (
            m, " | ".join("%.0f%%" % s for s in shares), diff))
    L.append("")
    return "\n".join(L)


# --------------------------------------------------------------------------
# 读库里的笔记
# --------------------------------------------------------------------------
def index_vault(vault):
    """扫库：题目笔记的用户标记 + 考点笔记的基名。"""
    qdir = os.path.join(vault, "01-题目")
    kdir = os.path.join(vault, "02-考点")
    marks = []
    if os.path.isdir(qdir):
        for base, _, files in os.walk(qdir):
            for fn in files:
                if not fn.endswith(".md"):
                    continue
                p = os.path.join(base, fn)
                try:
                    with open(p, encoding="utf-8") as f:
                        head = f.read(1600)
                except Exception:
                    continue
                if not head.startswith("---"):
                    continue
                parts = head.split("---", 2)
                if len(parts) < 3:
                    continue
                fm = {}
                for line in parts[1].splitlines():
                    if ":" not in line:
                        continue
                    k, v = line.split(":", 1)
                    fm[k.strip()] = unquote(v)
                mastery = (fm.get("掌握") or "").strip()
                if mastery in ("", "未做"):
                    continue
                marks.append({
                    "qid": fm.get("qid", ""), "掌握": mastery, "错因": (fm.get("错因") or "").strip(),
                    "模块": fm.get("模块", ""), "大类": fm.get("大类", ""),
                    "细考点": (fm.get("细考点") or "").strip(),
                    "地区": fm.get("地区", ""), "年份": fm.get("年份", ""),
                    "note": fn[:-3],
                })
    kmap = {}
    if os.path.isdir(kdir):
        for base, _, files in os.walk(kdir):
            for fn in files:
                if not fn.endswith(".md"):
                    continue
                p = os.path.join(base, fn)
                try:
                    with open(p, encoding="utf-8") as f:
                        head = f.read(900)
                except Exception:
                    continue
                m = re.search(r"^模块\s*:\s*(.+)$", head, re.M)
                t = re.search(r"^type\s*:\s*(.+)$", head, re.M)
                h = re.search(r"^#\s+(.+)$", head, re.M)
                if not (m and h):
                    continue
                module = unquote(m.group(1))
                kind = unquote(t.group(1)) if t else ""
                kmap.setdefault((module, h.group(1).strip()), fn[:-3] if kind else fn[:-3])
                kmap[(module, h.group(1).strip(), kind)] = fn[:-3]
    return marks, kmap


def kadian_link(kmap, module, leaf):
    for kind in ("考点", "大类"):
        b = kmap.get((module, leaf, kind))
        if b:
            return b
    return kmap.get((module, leaf))


# --------------------------------------------------------------------------
# 诊断
# --------------------------------------------------------------------------
def leaf_cat_map(db_path):
    """(module, leaf) → category；以及 category → 其下所有 leaf。"""
    con = sqlite3.connect(db_path)
    pair = collections.Counter()
    for module, kadian, category in con.execute("SELECT module,kadian,category FROM questions"):
        leaf = norm_leaf(kadian) or category
        pair[(module, leaf, category)] += 1
    con.close()
    l2c, c2l = {}, collections.defaultdict(set)
    for (module, leaf, category), _ in sorted(pair.items(), key=lambda kv: -kv[1]):
        l2c.setdefault((module, leaf), category)
        c2l[(module, category)].add(leaf)
    return l2c, c2l


def _freq_for(freq, c2l, exam, module, key, is_cat, vset):
    """返回 (覆盖年数, 年均题量)；is_cat=True 时对该大类下所有叶子求和。"""
    keys = c2l.get((module, key), {key}) if is_cat else {key}
    years, total = set(), 0
    for leaf in keys:
        d = freq.get((exam, module, leaf))
        if not d:
            continue
        years |= (d["years"] & vset)
        total += d["n"]
    cover = len(years)
    return cover, (total / cover if cover else 0.0)


def diagnose(vault, db_path, exams, days=0):
    marks, kmap = index_vault(vault)
    if not marks:
        return None
    freq = load_freq(db_path, set(exams))
    vyears = {r: set(valid_years(db_path, r)[0]) for r in exams}
    l2c, c2l = leaf_cat_map(db_path)

    if days:
        cut = (date.today() - timedelta(days=days)).isoformat()
        marks = [m for m in marks if (m.get("复习") or "9999") >= cut] or marks

    wrong = [m for m in marks if m["掌握"] in MASTERY_WRONG]
    half = [m for m in marks if m["掌握"] in MASTERY_HALF]
    ok = [m for m in marks if m["掌握"] in MASTERY_OK]
    done = len(wrong) + len(half) + len(ok)

    def key_of(m, level):
        if level == "cat":
            return (m["模块"], m["大类"] or m["模块"])
        return (m["模块"], m["细考点"] or m["大类"] or m["模块"])

    L = ["---", "type: 诊断", "---", "", "# 我的薄弱点", ""]
    L.append("> 数据来源：库里标注了 `掌握` 的 %d 道题（错 %d · 半懂 %d · 对 %d）。" % (done, len(wrong), len(half), len(ok)))
    L.append("> 标法：打开题目笔记 → 右侧属性 → `掌握` 改 `错`/`半懂`/`对`，错的再填 `错因`。改完跑 `python3 prep.py diagnose`。")
    L.append("")

    L.append("## 模块掌握度")
    L.append("")
    L.append("| 模块 | 已做 | 错 | 半懂 | 正确率 |")
    L.append("| :--- | --: | --: | --: | --: |")
    bym = collections.defaultdict(lambda: [0, 0, 0])
    for m in marks:
        i = 0 if m["掌握"] in MASTERY_WRONG else (1 if m["掌握"] in MASTERY_HALF else 2)
        bym[m["模块"] or "未分"][i] += 1
    for mod, (w, h, o) in sorted(bym.items(), key=lambda kv: -(kv[1][0] + kv[1][1] + kv[1][2])):
        t = w + h + o
        L.append("| %s | %d | %d | %d | %.0f%% |" % (mod, t, w, h, 100.0 * o / max(t, 1)))
    L.append("")

    exam_cols = list(exams)
    def table(level, caption, limit):
        agg = collections.defaultdict(lambda: {"w": 0, "t": 0})
        for m in marks:
            a = agg[key_of(m, level)]
            a["t"] += 1
            if m["掌握"] in MASTERY_WRONG:
                a["w"] += 1
        scored = []
        for (module, key), a in agg.items():
            if a["w"] == 0:
                continue
            cov, pya, bonus = [], [], 0.0
            for e in exam_cols:
                c, av = _freq_for(freq, c2l, e, module, key, level == "cat", vyears[e])
                cov.append("%d/%d" % (c, max(len(vyears[e]), 1)))
                pya.append("%.1f" % av)
                bonus += (c / max(len(vyears[e]), 1)) * 2 + (av / 5.0)
            score = a["w"] * (1 + bonus) + (a["w"] / max(a["t"], 1)) * 3
            scored.append((score, module, key, a, cov, pya))
        scored.sort(key=lambda x: -x[0])
        if not scored:
            return
        L.append("## %s" % caption)
        L.append("")
        L.append("> 排序：我在这个考点上错过多少 × 它在目标考试里出现几年、年均几题。")
        L.append("")
        L.append("| 考点 | 我错 | 已做 | 错误率 | " + " | ".join("%s覆盖" % e for e in exam_cols) +
                 " | " + " | ".join("%s年均" % e for e in exam_cols) + " | 优先级 |")
        L.append("| :--- | --: | --: | --: |" + " --: |" * (len(exam_cols) * 2) + " --: |")
        for score, module, key, a, cov, pya in scored[:limit]:
            link = kadian_link(kmap, module, key)
            name = "[[%s]]" % link if link and link == key else ("[[%s|%s]]" % (link, key) if link else key)
            L.append("| %s | %d | %d | %.0f%% | %s | %s | %.0f |" % (
                name, a["w"], a["t"], 100.0 * a["w"] / max(a["t"], 1),
                " | ".join(cov), " | ".join(pya), score))
        L.append("")
        return scored

    cat_scored = table("cat", "先看大类：哪一块整体偏弱", 12)
    leaf_scored = table("leaf", "再看细考点：具体哪一类题总错", 20)

    causes = collections.Counter(m["错因"] for m in wrong if m["错因"])
    if causes:
        L.append("## 错因分布")
        L.append("")
        for c, n in causes.most_common(12):
            L.append("- %s — %d 次" % (c, n))
        L.append("")

    L.append("## 错题清单")
    L.append("")
    byk = collections.defaultdict(list)
    for m in wrong:
        byk[key_of(m, "leaf")].append(m)
    for (module, leaf), items in sorted(byk.items(), key=lambda kv: -len(kv[1])):
        L.append("### %s · %s（%d 题）" % (module, leaf, len(items)))
        L.append("")
        for m in sorted(items, key=lambda x: (x["年份"] or "", x["地区"])):
            L.append("- %s · %s · [[%s]]" % (m["年份"] or "—", m["地区"] or "—", m["note"]))
        L.append("")

    L.append("## 这周做什么")
    L.append("")
    picks = (leaf_scored or cat_scored or [])[:3]
    if not picks:
        L.append("- 目前没有标错题，继续练新题。")
    for i, (score, module, key, a, cov, pya) in enumerate(picks, 1):
        detail = "；".join("%s %s 年出现、年均 %s 题" % (e, c, p) for e, c, p in zip(exam_cols, cov, pya))
        L.append("%d. **%s** — 我错 %d 题（%s）。先把上面这 %d 题重做一遍，再刷 10 道同类。" % (
            i, key, a["w"], detail, a["w"]))
    L.append("")
    return "\n".join(L)


# --------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["profile", "diagnose"])
    ap.add_argument("--db", default=DEFAULT_DB)
    ap.add_argument("--vault", default=DEFAULT_VAULT)
    ap.add_argument("--exam", nargs="*", default=["国考", "浙江"])
    ap.add_argument("--days", type=int, default=0, help="diagnose: 只统计最近 N 天复习过的")
    args = ap.parse_args()

    outdir = os.path.join(args.vault, "00-总览")
    os.makedirs(outdir, exist_ok=True)

    if args.cmd == "profile":
        freq = load_freq(args.db, set(args.exam))
        made = []
        for region in args.exam:
            title = "浙江省考" if region == "浙江" else region
            txt = profile_one(args.db, region, args.vault, freq, title)
            if not txt:
                print("跳过 %s：题库里没有" % region)
                continue
            fn = os.path.join(outdir, "考情-%s.md" % title)
            with open(fn, "w", encoding="utf-8") as f:
                f.write(txt)
            made.append((title, fn))
            print("写出 %s" % fn)
        if len(args.exam) >= 2:
            txt = compare_note(args.db, args.exam)
            if txt:
                fn = os.path.join(outdir, "考情-对比.md")
                with open(fn, "w", encoding="utf-8") as f:
                    f.write(txt)
                print("写出 %s" % fn)
        return 0

    txt = diagnose(args.vault, args.db, args.exam, args.days)
    if not txt:
        print("还没人在库里标过「掌握」。"
              "打开任意题目 → 右侧属性面板 → 把 `掌握` 改成 `错`/`半懂`/`对`，再跑一次。")
        return 1
    fn = os.path.join(outdir, "诊断-薄弱点.md")
    with open(fn, "w", encoding="utf-8") as f:
        f.write(txt)
    print("写出 %s" % fn)
    return 0


if __name__ == "__main__":
    sys.exit(main())
