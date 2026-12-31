#!/usr/bin/env python3
"""卡牌库 API 服务:封装 LanceDB 向量检索 + 过滤 + 分页。

启动: python3 web/serve.py [--port 8103]
接口:
  GET /api/search?q=&mode=vector|fts|rules&colors=W,B&cmc_min=&cmc_max=&type=&rarity=
      &commander=1&keyword=&sets=M20,MH3&page=1&page_size=60&sort=rel|edhrec|cmc_asc|cmc_desc|name
  GET /api/sets?q=          # 系列清单(编号/中英名/卡数/图标),q 支持中英与编号过滤
  GET /api/card/{oracle_id}
  GET /api/meta
  POST /api/deck   {text: "1 Sol Ring\n..."} -> 牌表按卡名匹配,返回标签信息
"""
import argparse
import json
import os
import re
import urllib.request

import lancedb
import uvicorn
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastembed import TextEmbedding

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_DIR = os.path.join(ROOT, "data", "vectordb")
MODEL_NAME = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"

app = FastAPI(title="MTG CN Card DB")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

db = lancedb.connect(DB_DIR)
tbl = db.open_table("cards")
_model = None


def model():
    global _model
    if _model is None:
        _model = TextEmbedding(MODEL_NAME)
    return _model


LIST_COLS = ["oracle_id", "name_en", "name_zh", "type_line_en", "type_line_zh",
             "cmc", "mana_cost", "colors", "color_identity", "rarity", "layout",
             "is_dfc", "edhrec_rank", "image_url", "power", "toughness",
             "set_code", "released_at", "commander_legal", "sf_tags", "keywords"]


# ---------------- 拼音首字母检索 ----------------
SLANG_FILE = os.path.join(ROOT, "data", "slang.txt")
_slang_map = None
_slang_mtime = 0.0


def slang_map():
    """黑话词典,从 data/slang.txt 懒加载;文件变了自动重读(无需重启)。"""
    global _slang_map, _slang_mtime
    try:
        mtime = os.path.getmtime(SLANG_FILE)
    except OSError:
        mtime = 0.0
    if _slang_map is None or mtime != _slang_mtime:
        m = {}
        if os.path.exists(SLANG_FILE):
            with open(SLANG_FILE, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    m[k.strip()] = v.strip()
        _slang_map = m
        _slang_mtime = mtime
    return _slang_map


def expand_query(q):
    """把查询里的黑话展开成描述性短语,供向量嵌入。

    返回 (扩展后文本, 命中的展开值列表);无命中时原样返回。
    长词优先:若「单向扫场」命中,则不再叠加其短子词「扫场」的展开,避免语义被稀释。
    """
    m = slang_map()
    keys = [k for k in m if k in q]
    keys = [k for k in keys if not any(k != o and k in o for o in keys)]
    extras = [m[k] for k in keys]
    return (q + " " + " ".join(extras)) if extras else q, extras


# ---------------- 标签筛选 ----------------
_tag_index = None
_ai_tag_counts = None
_sf_tag_counts = None


def tag_index():
    """{tag: set(oracle_id)},ai_tags + sf_tags 倒排索引,懒加载自 cards.jsonl。
    分别统计两类词频:筛选条只展示 Scryfall Tagger 社区标签(人工策划、准确),
    AI 标签保留在详情页展示并参与语义嵌入。"""
    global _tag_index, _ai_tag_counts, _sf_tag_counts
    if _tag_index is None:
        idx = {}
        ai_counts = {}
        sf_counts = {}
        with open(os.path.join(ROOT, "data", "cards.jsonl"), encoding="utf-8") as f:
            for line in f:
                c = json.loads(line)
                ai = set(c.get("ai_tags") or [])
                sf = set(c.get("sf_tags") or [])
                for t in ai:
                    ai_counts[t] = ai_counts.get(t, 0) + 1
                for t in sf:
                    sf_counts[t] = sf_counts.get(t, 0) + 1
                for t in ai | sf:
                    idx.setdefault(t, set()).add(c["oracle_id"])
        _tag_index = idx
        _ai_tag_counts = ai_counts
        _sf_tag_counts = sf_counts
    return _tag_index


# ---------------- 系列筛选 ----------------
_set_index = None


def set_index():
    """{set_code: set(oracle_id)},懒加载自 cards.jsonl 的 all_sets(该牌印过的全部系列),
    供系列筛选与 /api/sets 卡数统计。"""
    global _set_index
    if _set_index is None:
        idx = {}
        with open(os.path.join(ROOT, "data", "cards.jsonl"), encoding="utf-8") as f:
            for line in f:
                c = json.loads(line)
                oid = c["oracle_id"]
                for s in c.get("all_sets") or []:
                    idx.setdefault(s, set()).add(oid)
        _set_index = idx
    return _set_index


@app.get("/api/sets")
def sets_list(q: str = ""):
    """系列清单:编号/英文名/中文译名/本地卡数/图标,按发售时间倒序。
    只列库内确有卡牌的系列;q 支持中文名、英文名、编号(大小写不敏感)过滤。"""
    idx = set_index()
    raw = {s["code"]: s for s in sets_raw()}
    items = []
    for code, oids in idx.items():
        s = raw.get(code) or {}
        items.append({
            "code": code,
            "name_en": s.get("name") or code,
            "name_zh": s.get("translated_name") or "",
            "set_type": s.get("set_type") or "",
            "released_at": s.get("released_at") or "",
            "n": len(oids),
            "icon": f"https://svgs.scryfall.io/sets/{code.lower()}.svg",
        })
    items.sort(key=lambda x: x["released_at"], reverse=True)
    ql = (q or "").strip().lower()
    if ql:
        items = [it for it in items
                 if ql in it["code"].lower() or ql in it["name_en"].lower()
                 or ql in it["name_zh"].lower()]
    return {"items": items}


_sets_raw_list = None


def sets_raw():
    """sets.json 原始数组,懒加载。"""
    global _sets_raw_list
    if _sets_raw_list is None:
        try:
            with open(os.path.join(ROOT, "data", "raw", "sets.json"),
                      encoding="utf-8") as f:
                _sets_raw_list = json.load(f)
        except Exception:
            _sets_raw_list = []
    return _sets_raw_list


# ---------------- Tagger 标签中英对照 ----------------
TAGDICT_FILE = os.path.join(ROOT, "data", "tagdict.txt")
_tagdict = None
_tagdict_mtime = 0.0


def tagdict():
    """{英文标签: 中文},从 data/tagdict.txt 懒加载;文件变了自动重读。"""
    global _tagdict, _tagdict_mtime
    try:
        mtime = os.path.getmtime(TAGDICT_FILE)
    except OSError:
        mtime = 0.0
    if _tagdict is None or mtime != _tagdict_mtime:
        m = {}
        if os.path.exists(TAGDICT_FILE):
            with open(TAGDICT_FILE, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    m[k.strip()] = v.strip()
        _tagdict = m
        _tagdict_mtime = mtime
    return _tagdict


@app.get("/api/tagdict")
def tagdict_get():
    return {"items": [{"key": k, "value": v} for k, v in tagdict().items()]}


@app.put("/api/tagdict")
def tagdict_put(body: dict):
    items = body.get("items")
    if not isinstance(items, list):
        raise HTTPException(400, "items 必须是数组")
    lines = ["# Scryfall Tagger 标签中英对照",
             "# 每行一条:英文标签=中文,界面优先显示中文;未收录的标签原样显示英文",
             "# 保存后立即生效,无需重启"]
    seen = set()
    for it in items:
        k = str(it.get("key") or "").strip()
        v = str(it.get("value") or "").strip()
        if not k or not v or k in seen or "=" in k:
            continue
        seen.add(k)
        lines.append(f"{k}={v}")
    tmp = TAGDICT_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    os.replace(tmp, TAGDICT_FILE)
    tagdict()  # 立即重载
    return {"ok": True, "count": len(seen)}


@app.get("/api/slang")
def slang_get():
    return {"items": [{"key": k, "value": v} for k, v in slang_map().items()]}


@app.put("/api/slang")
def slang_put(body: dict):
    items = body.get("items")
    if not isinstance(items, list):
        raise HTTPException(400, "items 必须是数组")
    lines = ["# MTG 语义搜索黑话词典",
             "# 每行一条:黑话=展开描述(向量搜索时自动把黑话展开成描述再嵌入)",
             "# 以 # 开头的行是注释;保存后立即生效,无需重启"]
    seen = set()
    for it in items:
        k = str(it.get("key") or "").strip()
        v = str(it.get("value") or "").strip()
        if not k or not v or k in seen or "=" in k:
            continue
        seen.add(k)
        lines.append(f"{k}={v}")
    tmp = SLANG_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    os.replace(tmp, SLANG_FILE)
    slang_map()  # 立即重载
    return {"ok": True, "count": len(seen)}

_py_index = None


def pinyin_index():
    """[(name_py, oracle_id, edhrec_rank)],懒加载自 cards.jsonl。"""
    global _py_index
    if _py_index is None:
        idx = []
        with open(os.path.join(ROOT, "data", "cards.jsonl"), encoding="utf-8") as f:
            for line in f:
                c = json.loads(line)
                if c.get("name_py"):
                    idx.append((c["name_py"], c["oracle_id"],
                                c.get("edhrec_rank") or 9_999_999))
        _py_index = idx
    return _py_index


def pinyin_hits(q):
    """中文牌名拼音首字母匹配:完全匹配 > 前缀 > 包含,各按 EDHREC 排名截断。"""
    s = "".join((q or "").lower().split())
    if not (2 <= len(s) <= 15) or not s.isalpha() or not s.isascii():
        return []
    exact, starts, contains = [], [], []
    for py, oid, rk in pinyin_index():
        if py == s:
            exact.append((rk, oid))
        elif py.startswith(s):
            starts.append((rk, oid))
        elif s in py:
            contains.append((rk, oid))
    exact.sort()
    starts.sort()
    contains.sort()
    return [oid for _, oid in exact[:30] + starts[:60] + contains[:60]]


# ---------------- 卡名模糊检索 ----------------
import difflib
import re as _re_name

_name_idx = None


def _norm_name(s):
    """小写 + 去掉非字母数字汉字,便于子串/模糊比较。"""
    return _re_name.sub(r"[^a-z0-9一-鿿]", "", (s or "").lower())


def name_index():
    """[(norm_en, norm_zh, en_tokens, oid, edhrec_rank)],懒加载自 cards.jsonl。"""
    global _name_idx
    if _name_idx is None:
        idx = []
        with open(os.path.join(ROOT, "data", "cards.jsonl"), encoding="utf-8") as f:
            for line in f:
                c = json.loads(line)
                ne = _norm_name(c.get("name_en"))
                nz = _norm_name(c.get("name_zh"))
                toks = tuple(t for t in _re_name.split(r"[^a-z0-9]+", (c.get("name_en") or "").lower()) if t)
                idx.append((ne, nz, toks, c["oracle_id"],
                            c.get("edhrec_rank") or 9_999_999))
        _name_idx = idx
    return _name_idx


def name_hits(q, limit=80):
    """卡名三层匹配:精确/子串 > 英文分词前缀 > 模糊纠错(difflib)。"""
    s = _norm_name(q)
    if len(s) < 2:
        return []
    q_toks = tuple(t for t in _re_name.split(r"[^a-z0-9]+", q.lower()) if t)
    exact, subs, prefix = [], [], []
    fuzzy_pool = []
    for ne, nz, toks, oid, rk in name_index():
        hit_e, hit_z = s in ne, s in nz
        if hit_e or hit_z:
            if s == ne or s == nz:
                exact.append((rk, oid))
            else:
                pos = min([p for p in (ne.find(s), nz.find(s)) if p >= 0])
                subs.append((pos, rk, oid))
        elif q_toks and toks and len(q_toks) <= len(toks) and all(
                any(t.startswith(qt) for t in toks) for qt in q_toks):
            # 每个查询词都是某个名字词的前缀: "llan sen" -> Llanowar Sentinel
            prefix.append((rk, oid))
        else:
            fuzzy_pool.append((ne, oid))
            if nz:
                fuzzy_pool.append((nz, oid))
    exact.sort()
    subs.sort()
    prefix.sort()
    out = [oid for _, oid in exact[:20]]
    out += [oid for _, _, oid in subs[:40]]
    out += [oid for _, oid in prefix[:40]]
    # 模糊纠错:只在前两层没填满时跑(省时间),difflib 扫全库
    if len(out) < limit and fuzzy_pool:
        # 中文短词容错率低(3 字错 1 字约 0.67), cutoff 放宽;英文保持 0.72
        cutoff = 0.6 if any('一' <= ch <= '鿿' for ch in s) else 0.72
        close = difflib.get_close_matches(s, [n for n, _ in fuzzy_pool],
                                          n=limit, cutoff=cutoff)
        ratio = {n: difflib.SequenceMatcher(None, s, n).ratio() for n in close}
        ranked = sorted(((ratio[n], oid) for n, oid in fuzzy_pool if n in ratio),
                        reverse=True)
        out += [oid for _, oid in ranked[:limit - len(out)]]
    seen, uniq = set(), []
    for oid in out:
        if oid not in seen:
            seen.add(oid)
            uniq.append(oid)
        if len(uniq) >= limit:
            break
    return uniq


# ---------------- 规则文本模糊检索 ----------------
_rules_idx = None

# 中文规则文本的简繁/新旧译法差异归一:"之"是旧式译法(=的),"由你操控"="你操控"
_RULES_CHARMAP = str.maketrans({
    "之": "的", "於": "于", "為": "为", "爲": "为", "個": "个", "們": "们",
    "時": "时", "將": "将", "無": "无", "張": "张", "棄": "弃", "庫": "库",
    "頂": "顶", "該": "该", "與": "与", "從": "从", "這": "这", "裝": "装",
    "備": "备", "擊": "击", "場": "场", "數": "数", "體": "体", "類": "类",
    "進": "进", "過": "过", "選": "选", "擇": "择", "點": "点", "滅": "灭",
    "產": "产", "費": "费", "獲": "获", "得": "得", "應": "应", "頭": "头",
    "發": "发", "結": "结", "界": "界", "犧": "牺", "牲": "牲", "偉": "伟",
    "跡": "迹", "象": "象", "則": "则", "剎": "刹", "那": "那", "閃": "闪",
    "現": "现", "軍": "军", "隊": "队", "傷": "伤", "害": "害", "勢": "势",
})


def _norm_rules(s):
    """规则文本归一:小写 + 简繁/译法映射 + 去标点空白,只留中英文字母数字。"""
    s = (s or "").lower().translate(_RULES_CHARMAP)
    s = s.replace("由你操控", "你操控")
    return _re_name.sub(r"[^a-z0-9一-鿿]", "", s)


def rules_index():
    """规则文本索引,懒加载自 cards.jsonl。

    cards[i] = {oid, rank, cmc, name_en, text_all, clauses:[(norm, 原文, lang)]}
    post = {二字 gram: [card_idx]} 倒排表。
    文本来源:oracle 规则(中英)+ 双面/分牌各面规则(中英);不含风味文本。"""
    global _rules_idx
    if _rules_idx is not None:
        return _rules_idx
    cards, post = [], {}
    with open(os.path.join(ROOT, "data", "cards.jsonl"), encoding="utf-8") as f:
        for line in f:
            c = json.loads(line)
            texts = []
            if c.get("oracle_text_zh"):
                texts.append(("zh", c["oracle_text_zh"]))
            if c.get("oracle_text_en"):
                texts.append(("en", c["oracle_text_en"]))
            for face in c.get("faces") or []:
                if face.get("text_zh"):
                    texts.append(("zh", face["text_zh"]))
                if face.get("text_en"):
                    texts.append(("en", face["text_en"]))
            clauses, all_norm = [], []
            for lang, t in texts:
                for cl in re.split(r"[\n。；;!?！？]", t):
                    n = _norm_rules(cl)
                    if len(n) < 3:
                        continue
                    clauses.append((n, cl.strip(" ，,。；;（）()·."), lang))
                    all_norm.append(n)
            if not clauses:
                continue
            i = len(cards)
            cards.append({"oid": c["oracle_id"],
                          "rank": c.get("edhrec_rank") or 9_999_999,
                          "cmc": c.get("cmc") or 0,
                          "name_en": c.get("name_en") or "",
                          "text_all": "".join(all_norm),
                          "clauses": clauses})
            grams = {n[i:i + 2] for n in all_norm for i in range(len(n) - 1)}
            for g in grams:
                post.setdefault(g, []).append(i)
    _rules_idx = {"cards": cards, "post": post}
    print(f"[rules] index built: {len(cards)} cards, {len(post)} bigrams")
    return _rules_idx


def rules_hits(q, limit=500):
    """规则文本模糊检索,返回 [(oid, match, score)] 按相关度降序。

    match = {"text": 命中的原文子句, "lang": "zh" | "en", "exact": bool}
    两层:整段文本包含查询词 -> 精确层(按 EDHREC 排名);
    否则按查询的字二元组覆盖度召回候选,difflib 与子句精排取模糊层。
    同一层内分数高者前;译法差异(之/的、由你操控/你操控、简繁)已归一,不影响命中。"""
    idx = rules_index()
    cards, post = idx["cards"], idx["post"]
    nq = _norm_rules(q)
    if len(nq) < 2:
        return []
    uq = {nq[i:i + 2] for i in range(len(nq) - 1)} or {nq}

    # 第一层:整段规则(归一后)包含查询词
    exact = [i for i, c in enumerate(cards) if nq in c["text_all"]]
    exact.sort(key=lambda i: cards[i]["rank"])
    exact_set = set(exact)

    # 第二层:二元组覆盖召回 + difflib 子句精排
    cnt = {}
    for g in uq:
        for i in post.get(g, ()):
            cnt[i] = cnt.get(i, 0) + 1
    need = max(2, int(0.4 * len(uq)))
    cand = sorted(((n, i) for i, n in cnt.items()
                   if n >= need and i not in exact_set), reverse=True)
    fuzzy = []
    for cover, i in cand[:400]:
        c = cards[i]
        cover /= len(uq)
        best, best_cl = 0.0, None
        for n_cl, orig, lang in c["clauses"]:
            if nq in n_cl:
                r = 1.0
            elif len(n_cl) > len(nq) * 3 + 12:
                continue  # 子句远长于查询,difflib 比率无意义,交给覆盖度
            else:
                r = difflib.SequenceMatcher(None, nq, n_cl).ratio()
            if r > best:
                best, best_cl = r, (orig, lang)
        score = 0.4 * cover + 0.6 * best
        if score >= 0.45 and best_cl:
            fuzzy.append((score, c["rank"], i, best_cl))
    fuzzy.sort(key=lambda x: (-x[0], x[1]))

    out = []
    for i in exact[:400]:
        c = cards[i]
        match = next(((o, l) for n_cl, o, l in c["clauses"] if nq in n_cl), None)
        orig, lang = match if match else (q.strip(), "zh")
        out.append((c["oid"], {"text": orig, "lang": lang, "exact": True}, 1.0))
    for score, _, i, (orig, lang) in fuzzy[:limit]:
        c = cards[i]
        out.append((c["oid"], {"text": orig, "lang": lang, "exact": False},
                    round(score, 4)))
    return out


def _rules_response(q, where, page, page_size, sort):
    """规则文本模糊检索的统一响应(rules 模式与卡名模式兜底共用)。

    返回 None 表示规则层完全无命中(调用方继续走后续兜底)。"""
    hits = rules_hits(q)
    if not hits:
        return None
    match_map, score_map, oids = {}, {}, []
    for oid, match, score in hits:
        oids.append(oid)
        match_map[oid] = match
        score_map[oid] = score
    cond = "oracle_id IN (" + ", ".join(f"'{o}'" for o in oids) + ")"
    if where:
        cond = where + " AND " + cond
    rows = tbl.search().where(cond).limit(len(oids)).to_list()
    # 防御:表内若出现重复 oracle_id(历史并发写入),只在结果里保留一份
    seen, uniq = set(), []
    for r in rows:
        if r["oracle_id"] not in seen:
            seen.add(r["oracle_id"])
            uniq.append(r)
    rows = uniq
    for r in rows:
        r.pop("vector", None)
        r.pop("card", None)
        r.pop("text", None)
        r["rules_match"] = match_map[r["oracle_id"]]
        r["rules_score"] = score_map[r["oracle_id"]]
    if sort == "edhrec":
        rows.sort(key=lambda r: r.get("edhrec_rank") or 9_999_999)
    elif sort == "cmc_asc":
        rows.sort(key=lambda r: r.get("cmc") or 0)
    elif sort == "cmc_desc":
        rows.sort(key=lambda r: r.get("cmc") or 0, reverse=True)
    elif sort == "name":
        rows.sort(key=lambda r: r.get("name_en") or "")
    else:  # rel:精确包含 > 模糊相似,分数相同按 EDHREC 排名
        rows.sort(key=lambda r: (0 if r["rules_match"]["exact"] else 1,
                                 -r["rules_score"],
                                 r.get("edhrec_rank") or 9_999_999))
    return {"total": len(rows), "page": page, "page_size": page_size,
            "items": rows[(page - 1) * page_size: page * page_size],
            "rules": True}


def build_where(colors, cmc_min, cmc_max, type_, rarity, commander, keyword, dfc, ci_mode="",
                color_field="ci", color_mode="within", cmc_sel="",
                cc_colors="", cc_colorless=0, cc_multi=0, cc_exclude=0, cc_partial=0,
                ci_colors="", ci_colorless=0):
    w = []
    if commander:
        w.append("commander_legal = 'legal'")
    ALL_C = "WUBRG"

    # ---- 卡牌颜色(cc):默认精确匹配;不含未选=子集;部分匹配=交集;无=包含无色牌 ----
    sel = [c for c in (cc_colors or "").upper() if c in ALL_C]
    if cc_multi:
        w.append("colors LIKE '% %'")  # 至少两个颜色
    if sel or cc_colorless:
        like = lambda f, c: f"{f} LIKE '%{c}%'"
        if cc_exclude:
            # 牌面色 ⊆ 所选:未选的色都不能出现
            cond = " AND ".join(f"NOT {like('colors', c)}" for c in ALL_C if c not in sel)
            if cc_colorless and cond:
                cond = f"(colors = '' OR {cond})"
        elif cc_partial:
            cond = " OR ".join(like('colors', c) for c in sel)
            if cc_colorless:
                cond = (f"({cond}) OR colors = ''") if cond else "colors = ''"
        else:
            # 精确匹配:colors 为排序空格拼接
            exact = " ".join(sorted(sel))
            cond = f"colors = '{exact}'"
            if cc_colorless:
                cond = f"(colors = '{exact}' OR colors = '')" if exact else "colors = ''"
        if cond:
            w.append(f"({cond})")

    # ---- 指挥官标识色(ci):标识色 ⊆ 所选(组牌约束);无色单独勾选 ----
    cis = [c for c in (ci_colors or "").upper() if c in ALL_C]
    if cis or ci_colorless:
        cond = " AND ".join(f"color_identity NOT LIKE '%{c}%'" for c in ALL_C if c not in cis)
        if ci_colorless and cond:
            cond = f"(color_identity = '' OR {cond})"
        if cond:
            w.append(f"({cond})")
    if cmc_sel.strip():
        vals = sorted({int(x) for x in cmc_sel.split(",") if x.strip().isdigit()})
        if vals:
            exact = [v for v in vals if v < 11]
            conds = []
            if exact:
                conds.append("cmc IN (" + ", ".join(map(str, exact)) + ")")
            if 11 in vals:
                conds.append("cmc >= 11")
            if conds:
                w.append("(" + " OR ".join(conds) + ")")
    if cmc_min is not None:
        w.append(f"cmc >= {float(cmc_min)}")
    if cmc_max is not None:
        w.append(f"cmc <= {float(cmc_max)}")
    if type_:
        # 多选为交集:牌必须同时属于所有选中类型(如 生物+神器 = 神器生物)。
        # 按英文类别行匹配(中文 LIKE 会把"法术"误中"法术师")
        ZH2EN = {"生物": "Creature", "法术": "Sorcery", "瞬间": "Instant",
                 "结界": "Enchantment", "神器": "Artifact", "地": "Land",
                 "鹏洛客": "Planeswalker"}
        for t in type_.split(","):
            t = t.strip().replace("'", "")
            if not t:
                continue
            en = ZH2EN.get(t, t)
            w.append(f"type_line_en LIKE '%{en}%'")
    if rarity:
        rs = [r.strip().replace("'", "") for r in rarity.split(",") if r.strip()]
        if len(rs) == 1:
            w.append(f"rarity = '{rs[0]}'")
        elif rs:
            w.append("rarity IN (" + ", ".join(f"'{r}'" for r in rs) + ")")
    if keyword:
        k = keyword.replace("'", "")
        w.append(f"array_contains(keywords, '{k}')")
    if dfc == "0":
        w.append("is_dfc = false")
    elif dfc == "1":
        w.append("is_dfc = true")
    return " AND ".join(w)


# 主搜索栏"分词直接搜类型":主类型/超类型的中英对照(副类别从 /api/types 数据动态取)
TYPE_ZH2EN = {"生物": "Creature", "法术": "Sorcery", "瞬间": "Instant", "结界": "Enchantment",
              "神器": "Artifact", "地": "Land", "鹏洛客": "Planeswalker",
              "战役": "Battle", "亲缘": "Kindred", "诡局": "Conspiracy", "地城": "Dungeon",
              "异象": "Phenomenon", "时空": "Plane", "邪计": "Scheme", "先锋": "Vanguard",
              "传奇": "Legendary", "基本": "Basic", "雪": "Snow", "持续": "Ongoing", "世界": "World"}


def map_type_tokens(q):
    """搜索词映射为类型 token(中文、英文、大小写均可),返回 token 列表;
    任一无法映射返回 None(回退语义搜索)。支持空格分词与中文连写切分
    ("传奇 人类"、"传奇人类"、"legendary human" 等效)。"""
    raw = q.strip()
    if not raw:
        return None
    subs = {s["t"]: s.get("zh") for s in all_types()["subtypes"]}
    zh2en = dict(TYPE_ZH2EN)
    for en, zh in subs.items():
        if zh:
            zh2en.setdefault(zh, en)

    # 路径一:整串贪心切分(支持中文连写,如"传奇人类"→传奇+人类)
    segs, i = [], 0
    names = sorted(zh2en.keys(), key=len, reverse=True)
    while i < len(raw):
        for n in names:
            if raw.startswith(n, i):
                segs.append(zh2en[n])
                i += len(n)
                break
        else:
            segs = None
            break
    if segs and len(segs) >= 2:
        return segs

    # 路径二:空格/逗号分词,逐词映射(中英文均可)
    toks = [t for t in re.split(r"[\s,，、]+", raw) if t]
    if len(toks) < 2:
        return None
    mapped = []
    for tok in toks:
        if tok in zh2en:
            mapped.append(zh2en[tok])
            continue
        tl = tok.lower()
        hit = next((en for en, zh in subs.items()
                    if en.lower() == tl or (zh and zh == tok)), None)
        if hit is None:
            hit = next((en for en in TYPE_ZH2EN.values() if en.lower() == tl), None)
        if hit is None:
            return None
        mapped.append(hit)
    return mapped


@app.get("/api/search")
def search(
    q: str = "",
    mode: str = "vector",          # vector | fts | none
    cmc_min: float = None,
    cmc_max: float = None,
    type_: str = Query("", alias="type"),
    rarity: str = "",
    commander: int = 0,
    keyword: str = "",
    dfc: str = "",
    # 卡牌颜色:默认精确;cc_exclude=不含未选(子集);cc_partial=部分匹配(交集)
    cc_colors: str = "",          # 牌面色多选,如 "W,U"
    cc_colorless: int = 0,        # 无(把无色牌也算进来)
    cc_multi: int = 0,            # 必须多色
    cc_exclude: int = 0,
    cc_partial: int = 0,
    # 指挥官标识色:标识色 ⊆ 所选
    ci_colors: str = "",
    ci_colorless: int = 0,
    tags: str = "",               # 标签筛选,逗号分隔,多选语义由 tag_mode 决定
    tag_mode: str = "and",        # and=交集(同时命中) | or=并集(命中任一)
    sets: str = "",               # 系列筛选(该牌印过的全部系列并集),逗号分隔编号
    cmc_sel: str = "",            # 总法术力多选,逗号分隔,11 表示 11+
    max_dist: float = 0.55,   # 向量语义相关度阈值(cosine 距离,越小越相关)
    sort: str = "rel",
    page: int = 1,
    page_size: int = 60,
):
    type_direct = None
    if q.strip():
        m = map_type_tokens(q)
        if m:
            # 全部分词都映射为类型:走类型交集精确搜索,语义向量置空
            type_direct = m
            exist = [x.strip() for x in type_.split(",") if x.strip()]
            type_ = ",".join(exist + m)
            q = ""

    where = build_where("", cmc_min, cmc_max, type_, rarity, commander, keyword, dfc, "",
                        cmc_sel=cmc_sel,
                        cc_colors=cc_colors, cc_colorless=cc_colorless,
                        cc_multi=cc_multi, cc_exclude=cc_exclude, cc_partial=cc_partial,
                        ci_colors=ci_colors, ci_colorless=ci_colorless)
    page = max(1, page)
    page_size = min(200, max(1, page_size))

    # ---- 标签过滤:and=同时命中所有选中标签(交集);or=命中任一(并集) ----
    if tags.strip():
        sel = [t.strip() for t in tags.split(",") if t.strip()]
        idx = tag_index()
        if tag_mode == "or":
            oids = set()
            for t in sel:
                oids |= idx.get(t, set())
        else:
            oids = None
            for t in sel:
                s = idx.get(t, set())
                oids = s if oids is None else (oids & s)
                if not oids:
                    break
        if not oids:
            return {"total": 0, "page": page, "page_size": page_size, "items": []}
        id_list = ", ".join(f"'{o}'" for o in oids)
        where = (where + " AND " if where else "") + f"oracle_id IN ({id_list})"

    # ---- 系列过滤:命中任一选中系列即可(按 all_sets,即该牌印过的全部系列) ----
    if sets.strip():
        sel = [s.strip().upper().replace("'", "") for s in sets.split(",") if s.strip()]
        idx = set_index()
        oids = set()
        for s in sel:
            oids |= idx.get(s, set())
        if not oids:
            return {"total": 0, "page": page, "page_size": page_size, "items": []}
        id_list = ", ".join(f"'{o}'" for o in oids)
        where = (where + " AND " if where else "") + f"oracle_id IN ({id_list})"

    # ---- 混合检索:向量 + FTS 两路召回,RRF 融合(仅相关性排序时) ----
    if mode == "vector" and q.strip() and sort == "rel":
        eq, extras = expand_query(q)
        qv = next(iter(model().embed([eq])))
        vq = tbl.search(qv).metric("cosine").distance_range(
            upper_bound=min(1.0, max(0.05, max_dist)))
        if where:
            vq = vq.where(where)
        vrows = vq.limit(150).to_list()

        meta_rows = {r["oracle_id"]: r for r in vrows}
        scores = {}
        for rank, r in enumerate(vrows):
            scores[r["oracle_id"]] = scores.get(r["oracle_id"], 0.0) + 1.0 / (60 + rank + 1)
        try:
            fq = tbl.search(q, query_type="fts")
            if where:
                fq = fq.where(where)
            for rank, r in enumerate(fq.limit(150).to_list()):
                oid = r["oracle_id"]
                scores[oid] = scores.get(oid, 0.0) + 1.0 / (60 + rank + 1)
                if oid not in meta_rows:
                    r.pop("_distance", None)
                    meta_rows[oid] = r
        except Exception:
            pass  # FTS 路失败时退化为纯向量        # 拼音首字母路:纯字母短串(如 ygj -> 阳光戒)按中文名首字母召回
        py_ids = pinyin_hits(q)
        if py_ids:
            fetched = {}
            missing = [o for o in py_ids if o not in meta_rows]
            if missing:
                try:
                    id_list = ", ".join(f"'{o}'" for o in missing)
                    for r in (tbl.search()
                              .where(f"oracle_id IN ({id_list})")
                              .limit(len(missing)).to_list()):
                        r.pop("vector", None)
                        r.pop("card", None)
                        r.pop("text", None)
                        fetched[r["oracle_id"]] = r
                except Exception:
                    fetched = {}
            for rank, oid in enumerate(py_ids):
                row = meta_rows.get(oid) or fetched.get(oid)
                if row is None:
                    continue
                # 首字母命中是给确定性匹配,权重远高于语义路
                scores[oid] = scores.get(oid, 0.0) + 1.0 / (10 + rank + 1)
                meta_rows[oid] = row

        # 标签召回路:黑话展开文本中出现的 Tagger 标签名(支持多词标签如
        # "draw engine",英文按词边界匹配),把该标签下的全部卡直接注入召回
        # (向量召回对"单向/不对称"这类抽象限定词区分力弱,真卡常被挤出
        # top150,只能靠这条路拉回来),按标签内热度(edhrec rank)给 RRF
        # 基础分,交给短语加分排序。
        # 只认纯英文标签:中文标签多为 AI 标注噪声(生物/手牌/清场这类
        # 泛词会污染召回),且带空格等脏数据。
        if extras:
            idx = tag_index()
            eq_l = eq.lower()
            matched = [t for t in idx
                       if len(t) >= 3 and t == t.strip() and t.isascii()
                       and re.search(r"(?<![a-z0-9-])" + re.escape(t.lower())
                                     + r"(?![a-z0-9-])", eq_l) is not None]
            for tag in matched:
                tag_oids = idx[tag]
                missing = [o for o in tag_oids if o not in meta_rows]
                if missing:
                    try:
                        cond = "oracle_id IN (" + ", ".join(f"'{o}'" for o in missing) + ")"
                        if where:
                            cond = where + " AND " + cond
                        for r in (tbl.search().where(cond)
                                  .limit(len(missing)).to_list()):
                            r.pop("vector", None)
                            r.pop("card", None)
                            meta_rows[r["oracle_id"]] = r
                    except Exception:
                        pass
                for rank, oid in enumerate(tag_oids):
                    if oid in meta_rows:
                        # 0.5 主体分:命中的黑话对应某个 Tagger 概念时,
                        # 带该标签的卡应整体压过只靠向量/短语分的泛匹配卡;
                        # 1/(30+rank) 按标签内热度(edhrec)细分先后
                        scores[oid] = (scores.get(oid, 0.0) + 0.5
                                       + 1.0 / (30 + rank + 1))

        # 黑话展开的确定性加分:卡片嵌入文本命中的展开短语越多,排得越前。
        # 解决"轮子"混入群体弃牌卡的问题——两者都含"弃掉手牌",
        # 但只有真 wheel 卡同时命中"抓七张/wheel/重抽"。
        if extras:
            toks = [t for v in extras for t in v.split() if len(t) >= 2]
            if toks:
                for oid, row in meta_rows.items():
                    txt = row.get("text") or ""
                    hits = sum(1 for t in toks if t in txt)
                    if hits:
                        scores[oid] = scores.get(oid, 0.0) + 0.05 * min(hits, 3)

        fused = sorted(scores, key=scores.get, reverse=True)
        if not fused:
            # 语义路全空(查询完全超出向量阈值):规则文本模糊兜底
            rb = _rules_response(q, where, page, page_size, sort)
            if rb is not None:
                return rb
        total = len(fused)
        page_ids = fused[(page - 1) * page_size: page * page_size]
        rows = [meta_rows[oid] for oid in page_ids]
        for r in rows:
            r.pop("vector", None)
            r.pop("card", None)
            r.pop("text", None)
        return {"total": total, "page": page, "page_size": page_size,
                "items": rows, "hybrid": True}

    # 规则文本路:卡牌规则叙述(含双面各面)模糊匹配,先精确包含后模糊相似
    if mode == "rules" and q.strip():
        rb = _rules_response(q, where, page, page_size, sort)
        if rb is not None:
            return rb
        return {"total": 0, "page": page, "page_size": page_size, "items": []}

    # 卡名模式:拼音首字母 + 三层卡名匹配(子串/前缀/模糊),FTS 殿后
    if mode == "fts" and q.strip():
        ordered_ids = pinyin_hits(q)
        have = set(ordered_ids)
        for oid in name_hits(q):
            if oid not in have:
                have.add(oid)
                ordered_ids.append(oid)
        if ordered_ids:
            id_list = ", ".join(f"'{o}'" for o in ordered_ids)
            cond = (where + " AND " if where else "") + f"oracle_id IN ({id_list})"
            nm_rows = {r["oracle_id"]: r
                       for r in tbl.search().where(cond).limit(len(ordered_ids)).to_list()}
            merged = [nm_rows[oid] for oid in ordered_ids if oid in nm_rows]
            if merged:
                for r in merged:
                    r.pop("vector", None)
                    r.pop("card", None)
                    r.pop("text", None)
                return {"total": len(merged), "page": page, "page_size": page_size,
                        "items": merged[(page - 1) * page_size: page * page_size]}
        # 卡名/拼音都没命中(或被筛选条件过滤光):规则文本模糊兜底,
        # 比 FTS 关键词更适合"规则片段"式输入;规则层也无命中时继续走 FTS
        rb = _rules_response(q, where, page, page_size, sort)
        if rb is not None:
            return rb

    if mode == "vector" and q.strip():
        qv = next(iter(model().embed([expand_query(q)[0]])))
        query = tbl.search(qv).metric("cosine").distance_range(
            upper_bound=min(1.0, max(0.05, max_dist)))
    elif mode == "fts" and q.strip():
        query = tbl.search(q, query_type="fts")
    else:
        query = tbl.search().select(LIST_COLS)

    if where:
        query = query.where(where)

    # 排序:相关性优先时,向量搜索保持 cosine 距离;其余情况显式排序
    if sort == "edhrec":
        query = query.order_by([{"column_name": "edhrec_rank"}])
    elif sort == "cmc_asc":
        query = query.order_by([{"column_name": "cmc"}])
    elif sort == "cmc_desc":
        query = query.order_by([{"column_name": "cmc", "descending": True}])
    elif sort == "name":
        query = query.order_by([{"column_name": "name_en"}])
    elif not (mode == "vector" and q.strip()):
        query = query.order_by([{"column_name": "edhrec_rank"}]).select(LIST_COLS)

    total = query.limit(100000).to_arrow().num_rows
    if (mode == "vector" and q.strip() and total == 0
            and sort in ("edhrec", "cmc_asc", "cmc_desc", "name")):
        # 带排序的语义搜索无阈值内结果:规则文本模糊兜底
        rb = _rules_response(q, where, page, page_size, sort)
        if rb is not None:
            return rb
    rows = (query.limit(page_size).offset((page - 1) * page_size)
            .to_list())
    # 防御:表内若出现重复 oracle_id(历史并发写入),只在结果里保留一份
    seen, uniq = set(), []
    for r in rows:
        if r["oracle_id"] not in seen:
            seen.add(r["oracle_id"])
            uniq.append(r)
    rows = uniq
    for r in rows:
        r.pop("vector", None)
        r.pop("card", None)
        r.pop("text", None)
    return {"total": total, "page": page, "page_size": page_size, "items": rows,
            "type_direct": type_direct}


@app.get("/api/card/{oracle_id}")
def card_detail(oracle_id: str):
    rows = (tbl.search().where(f"oracle_id = '{oracle_id}'").limit(1).to_list())
    if not rows:
        raise HTTPException(404, "card not found")
    card = json.loads(rows[0]["card"])
    # 从 image_url 提取 Scryfall ID,供 MTGStand 等外链使用
    m = _re.search(
        r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})",
        card.get("image_url") or "")
    card["sf_id"] = m.group(1) if m else None
    return card


# ---------------- 牌表解析(指挥官牌表 -> 按标签可视化) ----------------
_deck_name_map = None
_deck_face_map = None

# 不是真正的游戏牌,不进入牌表匹配:贴图卡、衍生物、徽记、
# 诡局计划牌/位面牌/先锋卡、Unstable host/augment、非卡牌 front_card
_DECK_SKIP_LAYOUTS = {
    "art_series", "token", "double_faced_token", "emblem",
    "scheme", "planar", "vanguard", "host", "augment", "front_card",
}


def _deck_real_card(c):
    return (c.get("layout") or "") not in _DECK_SKIP_LAYOUTS


def deck_name_map():
    """{norm_name: card_dict},懒加载自 cards.jsonl,供牌表按卡名精确匹配。
    同时收集中文名与英文名(去重时同名不同版本保留先遇到的即可,同 oracle 卡)。
    贴图卡/衍生物等非游戏牌 layout 直接跳过,避免同名劫持真实卡牌。"""
    global _deck_name_map
    if _deck_name_map is None:
        m = {}
        with open(os.path.join(ROOT, "data", "cards.jsonl"), encoding="utf-8") as f:
            for line in f:
                c = json.loads(line)
                if not _deck_real_card(c):
                    continue
                for key in (_norm_name(c.get("name_en")), _norm_name(c.get("name_zh"))):
                    if key and key not in m:
                        m[key] = c
        _deck_name_map = m
    return _deck_name_map


def deck_face_map():
    """{norm_face_name: card_dict},双面/ split 牌各面名称索引,供整牌名("A // B")
    没写全时按面名兜底命中整卡。面名来源:faces 字段;无 faces 的 prepare 等
    layout 直接从整牌名按 " // " 拆分。faces/拆分顺序即正背面,冲突保留先遇到的。
    同样跳过贴图卡等(layout 过滤在 deck_name_map 一处定义)。"""
    global _deck_face_map
    if _deck_face_map is None:
        m = {}
        with open(os.path.join(ROOT, "data", "cards.jsonl"), encoding="utf-8") as f:
            for line in f:
                c = json.loads(line)
                if not _deck_real_card(c):
                    continue
                faces = c.get("faces") or []
                raw_names = []
                for face in faces:
                    raw_names += [face.get("name_en"), face.get("name_zh")]
                if not faces and "//" in (c.get("name_en") or ""):
                    raw_names += re.split(r"\s*//\s*", c["name_en"])
                    raw_names += re.split(r"\s*//\s*", c.get("name_zh") or "")
                for rn in raw_names:
                    key = _norm_name(rn)
                    if key and key not in m:
                        m[key] = c
        _deck_face_map = m
    return _deck_face_map


_DECK_LINE = re.compile(r"^(?:SB:\s*)?(\d+)\s*[x×]?\s+(.+?)\s*$")
_DECK_TRAIL = re.compile(r"\s*(?:\([^)]*\)|\[[^\]]*\]|\{\w+\})?\s*[-#]?\s*(?:\d+)?\s*$")
# 无 # 前缀的分区标题行(如 moxfield 导出的 "Commander" / "Deck")
_DECK_SECTIONS = {
    "commander": "commander", "commanders": "commander", "主将": "commander",
    "指挥官": "commander", "deck": "deck", "main": "deck", "maindeck": "deck",
    "套牌": "deck", "主牌": "deck", "sideboard": "sideboard", "sb": "sideboard",
    "备牌": "sideboard",
}
# 常见俗名/误写 -> 库内官方中文名
_DECK_ALIAS = {"森林": "树林"}


def parse_deck_lines(text):
    """把牌表文本解析为 [{qty, name, section}];支持 1x Name / Name (SET) 123 /
    分区标题(Commander/指挥官/Deck 等,有无 # 均可)与 #、// 注释行。
    若最后一组牌前有空行,则将该组视为未标注的指挥官区。"""
    out = []
    section = "deck"
    lines = (text or "").splitlines()
    last_content = next(
        (i for i in range(len(lines) - 1, -1, -1)
         if lines[i].strip() and not lines[i].strip().startswith("//")),
        None,
    )
    commander_start = None
    if last_content is not None:
        i = last_content - 1
        while i >= 0 and not lines[i].strip():
            i -= 1
        if i < last_content - 1:
            commander_start = i + 1

    for index, raw in enumerate(lines):
        line = raw.strip()
        if not line or line.startswith("//"):
            continue
        if commander_start is not None and index >= commander_start:
            section = "commander"
        if line.startswith("#") and not _DECK_LINE.match(line):
            section = re.sub(r"^#+\s*", "", line).strip().lower()
            continue
        m = _DECK_LINE.match(line)
        qty = 1
        if m:
            qty, line = int(m.group(1)), m.group(2).strip()
        head = line.rstrip(":：").strip().lower()
        if head in _DECK_SECTIONS:
            section = _DECK_SECTIONS[head]
            continue
        # 去掉行尾版本标注: (C21) 354 / [CLB] / *F* 等,迭代去干净
        prev = None
        while prev != line:
            prev = line
            line = _DECK_TRAIL.sub(" ", line).strip()
        if line:
            out.append({"qty": qty, "name": line, "section": section})
    return out


def deck_match(name, pool_map):
    """先精确匹配(规范化中/英文名,含俗名别名表),失败则 difflib 模糊纠错。"""
    s = _norm_name(name)
    if not s:
        return None, False
    if s in _DECK_ALIAS:
        s = _norm_name(_DECK_ALIAS[s])
    if s in pool_map:
        return pool_map[s], False
    # 双面牌:整牌名("A // B")没写全时,按正面/背面名单独命中整卡
    fm = deck_face_map()
    if s in fm:
        return fm[s], False
    if len(s) >= 4:
        close = difflib.get_close_matches(s, list(pool_map.keys()), n=1, cutoff=0.85)
        if close:
            return pool_map[close[0]], True
    return None, False


@app.post("/api/deck")
def deck_parse(body: dict):
    """接收牌表文本,返回每张卡的标签信息(社区 sf_tags 优先,AI 标签兜底)。"""
    entries = parse_deck_lines(body.get("text", ""))
    pool = deck_name_map()
    cards, unmatched = [], []
    seen = {}
    for e in entries:
        card, fuzzy = deck_match(e["name"], pool)
        if card is None:
            unmatched.append(e["name"])
            continue
        oid = card["oracle_id"]
        if oid in seen:
            seen[oid]["qty"] += e["qty"]
            continue
        item = {
            "oracle_id": oid,
            "qty": e["qty"],
            "name_en": card.get("name_en"),
            "name_zh": card.get("name_zh"),
            "image_url": card.get("image_url"),
            "art_crop": card.get("art_crop"),
            "mana_cost": card.get("mana_cost"),
            "produced_mana": card.get("produced_mana") or [],
            "colors": card.get("colors") or [],
            "color_identity": card.get("color_identity") or [],
            "cmc": card.get("cmc"),
            "type_line_en": card.get("type_line_en"),
            "type_line_zh": card.get("type_line_zh"),
            "rarity": card.get("rarity"),
            "edhrec_rank": card.get("edhrec_rank"),
            "sf_tags": card.get("sf_tags") or [],
            "ai_tags": card.get("ai_tags") or [],
            "is_commander": e["section"] in ("commander", "commanders", "指挥官", "主将"),
            "fuzzy": fuzzy,
            "input_name": e["name"],
        }
        seen[oid] = item
        cards.append(item)
    cards.sort(key=lambda c: (not c["is_commander"],
                              c["edhrec_rank"] or 9_999_999))
    return {"cards": cards, "unmatched": unmatched,
            "total_qty": sum(c["qty"] for c in cards)}


# ---------------- 类似单卡(按共同标签数排序) ----------------
_card_attr_map = None


def card_attr_map():
    """{oracle_id: {tags, rank, ci, type}},懒加载自 cards.jsonl。
    tags = sf_tags(社区标签) ∪ ai_tags(AI 标签),与 /api/search 的 tag 索引同口径;
    ci = 指挥官标识色(空格拼接),type = 英文类型行,供弹窗的颜色/类型筛选。"""
    global _card_attr_map
    if _card_attr_map is None:
        m = {}
        with open(os.path.join(ROOT, "data", "cards.jsonl"), encoding="utf-8") as f:
            for line in f:
                c = json.loads(line)
                m[c["oracle_id"]] = {
                    "tags": set(c.get("sf_tags") or []) | set(c.get("ai_tags") or []),
                    "rank": c.get("edhrec_rank") or 9_999_999,
                    "ci": " ".join(c.get("color_identity") or []),
                    "type": c.get("type_line_en") or "",
                }
        _card_attr_map = m
    return _card_attr_map


@app.get("/api/similar/{oracle_id}")
def similar_cards(oracle_id: str, page: int = 1, page_size: int = 60,
                  ci: str = "", ci_colorless: int = 0,
                  type_: str = Query("", alias="type")):
    """类似单卡:与该卡有共同标签的卡,按共同标签数降序(相同则 EDHREC 排名靠前优先)。

    相似度 = 共同标签数 / 该卡标签数(即召回率:覆盖了这张卡多少标签)。
    每个结果带 shared(共同标签数)、similarity(0-1)、shared_tags(共同标签列表)。
    可选筛选(在排序后分页前应用):
      ci            指挥官颜色多选(逗号分隔),标识色 ⊆ 所选;按指挥官规则,
                    只要选了颜色,无色牌始终放行(可进任何套牌)
      ci_colorless  仅未选颜色时有意义:只查无色牌
      type          卡牌类型多选(逗号分隔,中英文均可),多选为交集(如 生物+神器)。"""
    attr = card_attr_map()
    cur = attr.get(oracle_id)
    if cur is None:
        raise HTTPException(404, "card not found")
    tags = cur["tags"]
    if not tags:
        return {"total": 0, "page": 1, "page_size": page_size,
                "items": [], "num_tags": 0}
    idx = tag_index()
    counts = {}
    for t in tags:
        for oid in idx.get(t, ()):  # 该标签下的全部卡,逐个累加共同标签数
            counts[oid] = counts.get(oid, 0) + 1
    counts.pop(oracle_id, None)  # 排除卡本身

    # ---- 颜色/类型筛选 ----
    ci_sel = {c for c in ci.upper() if c in "WUBRG"}
    type_sel = [TYPE_ZH2EN.get(t.strip(), t.strip())
                for t in type_.split(",") if t.strip()]

    def keep(oid):
        a = attr.get(oid)
        if a is None:
            return False
        if ci_sel:
            # 指挥官规则:无色牌(ci 为空)可进任何套牌,选色时始终放行;
            # 有色牌要求标识色 ⊆ 所选
            cis = set(a["ci"].split())
            if cis and not cis <= ci_sel:
                return False
        elif ci_colorless:
            # 未选颜色但勾了无色:只查无色牌
            if a["ci"].split():
                return False
        if type_sel:
            tl = a["type"].lower()
            if not all(t.lower() in tl for t in type_sel):
                return False
        return True

    ranked = sorted(((oid, n) for oid, n in counts.items() if keep(oid)),
                    key=lambda kv: (-kv[1], attr[kv[0]]["rank"]))
    total = len(ranked)
    page = max(1, page)
    page_size = min(200, max(1, page_size))
    chunk = ranked[(page - 1) * page_size: page * page_size]
    items = []
    if chunk:
        id_list = ", ".join(f"'{o}'" for o, _ in chunk)
        rows = {r["oracle_id"]: r for r in
                tbl.search().where(f"oracle_id IN ({id_list})")
                .limit(len(chunk)).to_list()}
        for oid, n in chunk:
            r = rows.get(oid)
            if not r:
                continue
            r.pop("vector", None)
            r.pop("card", None)
            r.pop("text", None)
            r["shared"] = n
            r["similarity"] = round(n / len(tags), 4)
            r["shared_tags"] = sorted(tags & attr[oid]["tags"])
            items.append(r)
    return {"total": total, "page": page, "page_size": page_size,
            "items": items, "num_tags": len(tags)}


# ---------------- EDHREC 主将使用率 ----------------
import functools
import re as _re
import time as _time

EDHREC_UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                           "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"}
CACHE_DIR = os.path.join(ROOT, "data", "raw", "edhrec_cache")
os.makedirs(CACHE_DIR, exist_ok=True)
CACHE_TTL = 7 * 86400  # 7 天

_name_img_map = None


def name_image_map():
    """英文名 -> 卡图 URL(含双面卡正面名索引),懒加载一次。
    直接读 cards.jsonl 建映射,避免依赖 LanceDB 查询语义。"""
    global _name_img_map
    if _name_img_map is None:
        m = {}
        path = os.path.join(ROOT, "data", "cards.jsonl")
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    c = json.loads(line)
                except Exception:
                    continue
                n, img = c.get("name_en"), c.get("image_url")
                if n and img:
                    m.setdefault(n, img)
                    m.setdefault(n.split("//")[0].strip(), img)
        _name_img_map = m
    return _name_img_map


def edhrec_slug(name: str) -> str:
    name = name.split("//")[0]          # 双面卡取正面
    name = name.replace("Æ", "Ae").replace("æ", "ae")
    name = name.lower()
    name = name.replace("&", " and ")
    name = name.replace("'", "").replace("’", "")
    name = _re.sub(r"[^a-z0-9]+", "-", name).strip("-")
    return name


def fetch_edhrec(slug: str):
    """抓取 EDHREC 单卡页并解析;结果落盘缓存"""
    cache = os.path.join(CACHE_DIR, slug + ".json")
    if os.path.exists(cache) and _time.time() - os.path.getmtime(cache) < CACHE_TTL:
        result = json.load(open(cache))
        # 旧缓存/异常缓存补卡图字段(包括被写成了 null 的)
        if result.get("commanders") and any(not c.get("image_url") for c in result["commanders"]):
            imgs = name_image_map()
            for c in result["commanders"]:
                if not c.get("image_url"):
                    n = c.get("name") or ""
                    c["image_url"] = imgs.get(n) or imgs.get(n.split("//")[0].strip())
            json.dump(result, open(cache, "w"), ensure_ascii=False)
        return result
    url = f"https://edhrec.com/cards/{slug}"
    req = urllib.request.Request(url, headers=EDHREC_UA)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            html = r.read().decode("utf-8", "ignore")
    except Exception:
        return None
    m = _re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>',
                   html, _re.S)
    if not m:
        return None
    try:
        d = json.loads(m.group(1))
        jd = d["props"]["pageProps"]["data"]["container"]["json_dict"]
        card = jd.get("card") or {}
        commanders = []
        for lst in jd.get("cardlists") or []:
            if isinstance(lst, dict) and lst.get("tag") == "topcommanders":
                for cv in (lst.get("cardviews") or []):
                    nd, pd = cv.get("num_decks") or 0, cv.get("potential_decks") or 0
                    commanders.append({
                        "name": cv.get("name"),
                        "slug": cv.get("slug"),
                        "num_decks": nd,
                        "potential_decks": pd,
                        "pct": round(nd / pd, 4) if pd else None,
                    })
        result = {
            "name": card.get("name"),
            "num_decks": card.get("num_decks"),
            "potential_decks": card.get("potential_decks"),
            "commanders": commanders,
        }
        imgs = name_image_map()
        for c in commanders:
            c["image_url"] = imgs.get(c.get("name") or "")
        json.dump(result, open(cache, "w"), ensure_ascii=False)
        return result
    except Exception:
        return None


@app.get("/api/edhrec/{oracle_id}")
def edhrec_top_commanders(oracle_id: str):
    rows = (tbl.search().where(f"oracle_id = '{oracle_id}'")
            .limit(1).to_list())
    if not rows:
        raise HTTPException(404, "card not found")
    name = rows[0].get("name_en") or ""
    slug = edhrec_slug(name)
    data = fetch_edhrec(slug)
    if not data:
        raise HTTPException(404, "EDHREC 暂无此卡数据")
    return data


# ---------------- MTGStocks 价格历史外链 ----------------
MS_CACHE_DIR = os.path.join(ROOT, "data", "raw", "mtgstocks_cache")
os.makedirs(MS_CACHE_DIR, exist_ok=True)
MS_UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                       "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"}


def fetch_mtgstocks_url(name: str):
    """按卡名调 MTGStocks autocomplete,返回 (prints页URL, print_id);优先精确同名。"""
    import urllib.parse
    q = urllib.parse.quote(name)
    try:
        req = urllib.request.Request(
            f"https://api.mtgstocks.com/search/autocomplete/{q}", headers=MS_UA)
        with urllib.request.urlopen(req, timeout=10) as r:
            data = json.loads(r.read().decode("utf-8"))
    except Exception:
        return None, None
    if not isinstance(data, list) or not data:
        return None, None
    low = name.lower()
    pick = next((p for p in data if (p.get("name") or "").lower() == low),
                data[0])
    slug = pick.get("slug") or ""
    pid = int(slug.split("-")[0]) if slug.split("-")[0].isdigit() else None
    url = f"https://www.mtgstocks.com/prints/{slug}" if slug else None
    return url, pid


def fetch_mtgstocks_prices(pid: int):
    """取 TCGplayer 价格历史,按月降采样(每月最后一个点),返回 {series, updated}。"""
    try:
        req = urllib.request.Request(
            f"https://api.mtgstocks.com/prints/{pid}/prices/tcgplayer",
            headers=MS_UA)
        with urllib.request.urlopen(req, timeout=15) as r:
            data = json.loads(r.read().decode("utf-8"))
    except Exception:
        return None
    series = {}
    for key in ("avg", "market"):
        pts = data.get(key) or []
        # 按月分桶,保留每月最后一点;全量 ~5200 点降到 ~170 点
        buckets = {}
        for ts, p in pts:
            if p is None:
                continue
            buckets[_time.strftime("%Y-%m", _time.gmtime(ts / 1000))] = [ts, p]
        series[key] = list(buckets.values())
    return {"series": series, "updated": int(_time.time())}


MS_PRICE_TTL = 6 * 3600  # 价格 6 小时内走缓存,避免频繁打外部 API


@app.get("/api/mtgstocks/{oracle_id}")
def mtgstocks_link(oracle_id: str):
    rows = (tbl.search().where(f"oracle_id = '{oracle_id}'")
            .limit(1).to_list())
    if not rows:
        raise HTTPException(404, "card not found")
    cache = os.path.join(MS_CACHE_DIR, f"{oracle_id}.json")
    now = _time.time()
    if os.path.exists(cache):
        try:
            cached = json.load(open(cache, encoding="utf-8"))
        except Exception:
            cached = None
        if cached:
            # url 是永久缓存;价格在 TTL 内直接复用
            if (cached.get("prices") and
                    now - cached["prices"].get("updated", 0) < MS_PRICE_TTL):
                return cached
            if cached.get("print_id"):
                prices = fetch_mtgstocks_prices(cached["print_id"])
                if prices:
                    cached["prices"] = prices
                    json.dump(cached, open(cache, "w", encoding="utf-8"),
                              ensure_ascii=False)
                return cached
    name = (rows[0].get("name_en") or "").split("//")[0].strip()
    url, pid = fetch_mtgstocks_url(name) if name else (None, None)
    result = {"url": url, "print_id": pid}
    if pid:
        prices = fetch_mtgstocks_prices(pid)
        if prices:
            result["prices"] = prices
    try:
        json.dump(result, open(cache, "w", encoding="utf-8"),
                  ensure_ascii=False)
    except Exception:
        pass
    return result


# ---------------- 版本卡图(悬浮预览用) ----------------
PRINT_IMG_CACHE = os.path.join(ROOT, "data", "raw", "print_img_cache")
os.makedirs(PRINT_IMG_CACHE, exist_ok=True)
SF_UA = {"User-Agent": "mtg-edh-ai-card-browser/1.0", "Accept": "*/*"}


def fetch_print_image(oracle_id: str, set_code: str):
    """按 oracle_id + set_code 查 Scryfall 该版本的卡图,优先中文(mtgch)。"""
    import urllib.parse
    q = urllib.parse.quote(f"oracleid:{oracle_id} set:{set_code}")
    try:
        req = urllib.request.Request(
            f"https://api.scryfall.com/cards/search?q={q}&unique=prints",
            headers=SF_UA)
        with urllib.request.urlopen(req, timeout=10) as r:
            data = json.loads(r.read().decode("utf-8"))
    except Exception:
        return None
    cards = (data.get("data") or []) if isinstance(data, dict) else []
    if not cards:
        return None
    c = cards[0]
    # 双面卡取正面图
    img = (c.get("image_uris") or {}).get("normal")
    if not img and c.get("card_faces"):
        img = (c["card_faces"][0].get("image_uris") or {}).get("normal")
    if not img:
        return None
    # 换 mtgch 中文图床(webp,若该版本有中文图),否则保留 Scryfall 原图
    zhs = img.split("?")[0].replace("https://cards.scryfall.io/normal/",
                                     "https://images.mtgch.com/zhs/normal/")
    if zhs.endswith(".jpg"):
        zhs = zhs[:-4] + ".webp"
    try:
        req2 = urllib.request.Request(zhs, method="HEAD", headers=SF_UA)
        with urllib.request.urlopen(req2, timeout=6) as r2:
            if r2.status == 200:
                return zhs
    except Exception:
        pass
    return img


@app.get("/api/print_image/{oracle_id}/{set_code}")
def print_image(oracle_id: str, set_code: str):
    set_code = set_code.upper()
    cache = os.path.join(PRINT_IMG_CACHE, f"{oracle_id}_{set_code}.json")
    if os.path.exists(cache):
        try:
            return json.load(open(cache, encoding="utf-8"))
        except Exception:
            pass
    img = fetch_print_image(oracle_id, set_code)
    result = {"image": img}
    try:
        json.dump(result, open(cache, "w", encoding="utf-8"),
                  ensure_ascii=False)
    except Exception:
        pass
    return result


@app.get("/api/meta")
def meta():
    import pyarrow.compute as pc
    t = tbl.search().limit(100000).to_arrow()
    t = t.select(["commander_legal", "color_identity", "cmc", "rarity"])
    legal = pc.equal(t["commander_legal"], "legal")
    n_legal = pc.sum(legal).as_py()
    ci = t["color_identity"].to_pylist()
    dist = {}
    for s in ci:
        key = "".join(sorted((s or "").split())) or "C"
        dist[key] = dist.get(key, 0) + 1
    top = dict(sorted(dist.items(), key=lambda kv: -kv[1])[:12])
    tag_index()  # 确保词频已加载
    # 筛选条只展示 Scryfall Tagger 社区标签(人工策划、准确),按频率取前 100;
    # 排除纯文本模式的元标签(对组牌无意义)
    TAG_META_NOISE = {"alliteration", "intervening if clause", "unique type line",
                      "namesake spell", "virtual vanilla"}
    top_tags = sorted(
        ({"tag": t, "n": n, "zh": tagdict().get(t)} for t, n in _sf_tag_counts.items()
         if n >= 20 and t not in TAG_META_NOISE),
        key=lambda x: -x["n"])[:100]
    return {"total": tbl.count_rows(), "commander_legal": n_legal,
            "color_identity_top": top, "sets": set_name_map(),
            "top_tags": top_tags, "tagdict": tagdict()}


@app.get("/api/types")
def all_types():
    """完整类型清单:15 种主类型 + 超类型 + 副类别(带卡数与中英对照)。
    中英对照通过同一张卡的 en/zh 类型行按位置对齐,多数投票得出。"""
    global _all_types
    if _all_types is None:
        t = (tbl.search().limit(100000).to_arrow()
             .select(["type_line_en", "type_line_zh"]))
        counts = {}
        votes = {}   # en -> {zh: n}
        for en, zh in zip(t["type_line_en"].to_pylist(),
                          t["type_line_zh"].to_pylist()):
            if not en or "—" not in en:
                continue
            subs = [s.strip() for s in en.split("—", 1)[1].split()
                    if s.strip().isalpha()]
            for s in subs:
                counts[s] = counts.get(s, 0) + 1
            if zh and "～" in zh:
                # 中文行格式:传奇生物～人类／浪客(超类型连写,副类别以 ／ 分隔)
                zsubs = [s.strip() for s in zh.split("～", 1)[1].split("／") if s.strip()]
                if len(zsubs) == len(subs):
                    for e, z in zip(subs, zsubs):
                        v = votes.setdefault(e, {})
                        v[z] = v.get(z, 0) + 1
        zh_map = {e: max(v.items(), key=lambda kv: kv[1])[0]
                  for e, v in votes.items() if v}
        subs = [{"t": s, "n": n, "zh": zh_map.get(s)}
                for s, n in counts.items() if n >= 8]
        subs.sort(key=lambda x: -x["n"])
        _all_types = {"subtypes": subs[:500]}
    return _all_types


_all_types = None


@app.get("/api/tags")
def tags(q: str = "", limit: int = 60):
    """全库标签模糊搜索:只搜英文 Tagger 规范标签(人工策划、准确),
    支持前缀/包含/词首/中文翻译四种命中,按命中强度与卡数排序。"""
    idx = tag_index()
    td = tagdict()
    pool = [t for t in idx if t.isascii() and t == t.strip() and len(t) >= 3]
    ql = q.strip().lower()
    if not ql:
        return {"items": []}

    def score(t):
        zh = (td.get(t) or "").lower()
        if t.startswith(ql):
            return 3
        if ql in t or ql in zh:
            return 2
        if any(w.startswith(ql) for w in t.split("-")):
            return 1
        return 0

    hits = [(score(t), len(idx[t]), t) for t in pool]
    hits = [h for h in hits if h[0] > 0]
    hits.sort(key=lambda x: (-x[0], -x[1]))
    return {"items": [{"tag": t, "n": n, "zh": td.get(t)}
                      for _, n, t in hits[:min(200, max(1, limit))]]}


# ---------------- 标签语义嵌入 ----------------
import numpy as _np

TAG_EMB_FILE = os.path.join(ROOT, "data", "tag_embeddings.npz")
_tag_emb = None          # {tags: ndarray, zh: ndarray, counts: ndarray, vecs: ndarray}


def _load_tag_emb():
    """懒加载:首次 /api/tags/semantic 调用时读 .npz,文件缺失时自动重建。"""
    global _tag_emb
    if _tag_emb is not None:
        return _tag_emb
    if not os.path.exists(TAG_EMB_FILE):
        # 缺失产物:拉一次 build_tag_embeddings.py,确保离线构建过至少一次
        import subprocess
        print(f"[tag-emb] {TAG_EMB_FILE} missing, running build_tag_embeddings.py ...")
        subprocess.check_call(["python3",
                               os.path.join(ROOT, "scripts", "build_tag_embeddings.py")])
    z = _np.load(TAG_EMB_FILE)
    _tag_emb = {
        "tags": z["tags"],
        "zh": z["zh"],
        "counts": z["counts"],
        "vecs": z["vecs"].astype(_np.float32),  # 已 L2 归一
    }
    print(f"[tag-emb] loaded {len(_tag_emb['tags'])} tag embeddings from {TAG_EMB_FILE}")
    return _tag_emb


@app.get("/api/tags/semantic")
def tags_semantic(q: str = "", limit: int = 10, min_sim: float = 0.0,
                  drop_below: float = 0.10):
    """语义搜索标签:query 经黑话展开后嵌入,与 2803 个 SF 标签描述向量做 cosine。

    过滤策略(两段):
      min_sim  — 硬下限,过滤方向完全无关的标签(默认 0,基本不卡)
      drop_below — 相对截断,score 低于 top1 * drop_below 的标签也丢掉
                   (避免"产费"cosine 普遍 0.2-0.3 时把噪声拉进 top)

    重排(加法,不放大幅度):
      final = cosine + 0.04 * log10(count + 1)
      用加法而非乘法是因为乘法会把高频标签强行推到前面
      (mana sink 在"保护我的指挥官"语境下 cosine 0.535 × 频率项就压过
      gives protection 0.542,这是错的),加法温和得多。

    返回 [{tag, zh, n, score}],score 为重排后的 final 值。
    """
    q = (q or "").strip()
    if not q:
        return {"items": [], "expanded": ""}

    eq, _extras = expand_query(q)
    emb = _load_tag_emb()
    qv = _np.asarray(list(model().embed([eq]))[0], dtype=_np.float32)
    qv /= (_np.linalg.norm(qv) + 1e-9)

    sims = emb["vecs"] @ qv  # (N,)
    min_sim = max(0.0, min(1.0, min_sim))
    cand_idx = _np.where(sims >= min_sim)[0]
    if cand_idx.size == 0:
        return {"items": [], "expanded": eq}
    # 频率加法加权
    w = 0.04 * _np.log10(emb["counts"][cand_idx].astype(_np.float32) + 1.0)
    final = sims[cand_idx] + w

    # 黑话展开里直接出现 Tagger 标签名时给确定性加分(同卡搜索的标签召回路):
    # "ETB" 展开为英文描述后只靠 cosine 软匹配,真标签(creaturefall)会被
    # gives first strike 这类高频泛标签压过;展开文本含标签名即该概念的
    # 确定性证据,平直 +0.2 压过频率项(最大约 0.15),具体先后仍由 cosine 区分。
    eq_l = eq.lower()
    bonus = _np.zeros(len(emb["tags"]), dtype=_np.float32)
    for i, t in enumerate(emb["tags"]):
        tl = t.lower()
        if len(tl) >= 3 and t.isascii() and re.search(
                r"(?<![a-z0-9-])" + re.escape(tl) + r"(?![a-z0-9-])", eq_l):
            bonus[i] = 0.2
    final = final + bonus[cand_idx]

    order = _np.argsort(-final)
    top_final = float(final[order[0]]) if order.size else 0.0
    cutoff = top_final * max(0.0, min(1.0, drop_below))
    kept = [j for j in order if float(final[j]) >= cutoff][:max(1, min(50, limit))]

    items = []
    for j in kept:
        i = int(cand_idx[j])
        items.append({
            "tag": emb["tags"][i],
            "zh": emb["zh"][i] if emb["zh"][i] else "",
            "n": int(emb["counts"][i]),
            "score": float(final[j]),
        })
    return {"items": items, "expanded": eq}


_sets_map = None


def set_name_map():
    """{set_code: name} 懒加载,供前端版本链接提示。"""
    global _sets_map
    if _sets_map is None:
        try:
            sets = json.load(open(os.path.join(ROOT, "data", "raw", "sets.json")))
            _sets_map = {s["code"].upper(): s.get("name") or s["code"]
                         for s in sets}
        except Exception:
            _sets_map = {}
    return _sets_map


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8103)
    ap.add_argument("--host", default="127.0.0.1")
    args = ap.parse_args()
    uvicorn.run(app, host=args.host, port=args.port)
