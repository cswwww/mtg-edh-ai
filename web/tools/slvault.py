#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
SL Vault 数据维护工具
=====================

维护 sl-data.js（window.__SL__ 数据包）。原始站点的抓取脚本未公开，
本工具覆盖日常需要的全部更新场景。

子命令
------
  stats        查看当前数据包概况
  verify       完整性校验（引用是否悬空、计数是否一致）
  refresh      从 Scryfall 刷新已有卡牌（价格/图/规则文字/画师…），保留中文译名
  scan-new     对比 Scryfall，找出本地缺失的印次（只报告，不写入）
  add-card     手工新增一张卡牌
  add-release  按 JSON 规格新增一场发售
  backup       手动备份当前数据包

常用组合
--------
  python3 tools/slvault.py refresh                  # 刷价格（最常用）
  python3 tools/slvault.py refresh --only-price    # 只刷价格，最快
  python3 tools/slvault.py refresh --card SLD-887  # 只刷某张
  python3 tools/slvault.py refresh --dry-run       # 先看会改什么
  python3 tools/slvault.py scan-new --set SLD       # 看出了什么新卡
  python3 tools/slvault.py add-release specs/xxx.json

设计约束
--------
  * 仅用标准库，无需 pip install
  * 所有写入原子化（临时文件 + os.replace），并自动留一份 .bak
  * 默认 --dry-run 友好：refresh 的 dry-run 是显式开关，写操作不覆盖
  * 尊重 Scryfall 礼仪：串行请求 + 默认 120ms 间隔 + 429/5xx 指数退避
"""

import argparse
import datetime
import json
import os
import re
import shutil
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# 数据文件由本工具维护，经 public/ 被 vite 伺服（dev 与 build 均输出到站点根路径 /sl-data.js）
DATA_FILE = os.path.join(ROOT, "public", "sl-data.js")
# 备份放 tools/backup/，避免 .bak 被 vite 一起发布
BACKUP_DIR = os.path.join(ROOT, "tools", "backup")
UA = "SLVaultLocalUpdater/1.0 (personal dataset maintenance)"
PREFIX = "window.__SL__ = "

# release.kind 的合法取值（app.js 的筛选下拉框就是这三个）
KINDS = ("drop_series", "commander_deck", "special")
# app.js 里 chip.gold 依赖的两个布尔位
RARITY_LABEL = {
    "common": "普通", "uncommon": "非普通", "rare": "稀有",
    "mythic": "秘稀", "special": "特殊", "bonus": "赠卡",
}


# --------------------------------------------------------------------------
# 读写 sl-data.js
# --------------------------------------------------------------------------

def load():
    """
    解析 sl-data.js，返回 (data, trailing)。

    两个必须避开的坑（都踩过）：
      1. 不能用 s.index('{') 找对象开头 —— 卡牌规则文字含 mana cost（{5}{W}{W}），
         第一个 '{' 在数据中间，按它切会截掉开头一大段。
      2. 不能用 rindex(';') 找结尾 —— 规则文字里也有 ';'（分隔异能），
         它出现在数据中间，会把文件截短到几百 KB。
    正确做法：按前缀长度切掉开头，再把结尾的 ';' 和空白剥掉。
    """
    if not os.path.exists(DATA_FILE):
        sys.exit(f"[错误] 找不到数据文件：{DATA_FILE}")
    with open(DATA_FILE, encoding="utf-8") as f:
        raw = f.read()
    if not raw.startswith(PREFIX):
        sys.exit("[错误] 数据文件格式不对，开头应为 `window.__SL__ = `")
    body = raw[len(PREFIX):].strip()
    trailing = raw[len(PREFIX) + len(body):]      # 保留原有的 ";\n" 之类尾巴
    if body.endswith(";"):
        body, trailing = body[:-1], ";" + trailing
    try:
        data = json.loads(body)
    except json.JSONDecodeError as e:
        sys.exit(f"[错误] sl-data.js 解析失败：{e}\n"
                 f"       若上一步写入被中断，可用备份恢复：\n"
                 f"       cp tools/backup/sl-data.js.bak public/sl-data.js")
    return data, trailing


def save(data, trailing, make_backup=True):
    """原子写入：先落临时文件，再 replace；写前自动备份，写后回读校验，失败自动回滚。"""
    bak = None
    if make_backup:
        os.makedirs(BACKUP_DIR, exist_ok=True)
        bak = os.path.join(BACKUP_DIR, "sl-data.js.bak")
        shutil.copy2(DATA_FILE, bak)
        print(f"[备份] {os.path.relpath(bak, ROOT)}")
    out = PREFIX + json.dumps(data, ensure_ascii=False, separators=(",", ":")) + trailing

    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(DATA_FILE), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(out)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, DATA_FILE)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise

    # 回读校验：确认落盘内容仍能解析且卡数未变，否则立刻回滚
    try:
        with open(DATA_FILE, encoding="utf-8") as f:
            body = f.read()[len(PREFIX):].strip().rstrip(";").strip()
        check = json.loads(body)
        if len(check.get("cards", [])) != len(data["cards"]):
            raise ValueError(f"卡数不一致：写入 {len(data['cards'])}，回读 {len(check.get('cards', []))}")
    except Exception as e:
        print(f"[回滚] 写入校验失败（{e}），已从备份恢复")
        if bak:
            shutil.copy2(bak, DATA_FILE)
        raise SystemExit(1)

    print(f"[写入] {os.path.relpath(DATA_FILE, ROOT)}  "
          f"{os.path.getsize(DATA_FILE) / 1024 / 1024:.2f} MB  ✓ 已回读校验")


def touch_meta(data):
    """重算 meta 计数与生成时间。app.js 用 meta.releases/cards 拼标题。"""
    releases = data["releases"]
    drops = sum(len(r["drops"]) for r in releases)
    entries = sum(
        len(d["cards"]) + len(d["bonus"])
        for r in releases for d in r["drops"]
    )
    data["meta"] = {
        "generated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "releases": len(releases),
        "drops": drops,
        "cards": len(data["cards"]),
        "entries": entries,
    }
    return data["meta"]


# --------------------------------------------------------------------------
# Scryfall
# --------------------------------------------------------------------------

def http_json(url, retries=4):
    """带 UA、退避、超时的 JSON 请求。"""
    delay = 1.0
    for attempt in range(retries):
        # Scryfall 强制要求 User-Agent 与 Accept 同时存在，否则一律 400
        req = urllib.request.Request(
            url, headers={"User-Agent": UA, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=45) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            # 404 是"确实不存在"，不重试
            if e.code == 404:
                return None
            if e.code in (429, 500, 502, 503, 504) and attempt < retries - 1:
                time.sleep(delay)
                delay *= 2
                continue
            sys.exit(f"[网络错误] {url} -> HTTP {e.code}")
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            if attempt < retries - 1:
                time.sleep(delay)
                delay *= 2
                continue
            sys.exit(f"[网络错误] {url} 重试 {retries} 次仍失败")
    return None


def scryfall_card(set_code, number):
    """按 set + 编号取单张印次。用短格式端点，比 uuid 端点省事。"""
    return http_json(f"https://api.scryfall.com/cards/{set_code.lower()}/{number}")


def scryfall_set_all(set_code, pause=0.12, progress=True):
    """拉取一个 set 的全部印次（分页）。"""
    out, page = [], 1
    while True:
        url = (f"https://api.scryfall.com/cards/search"
               f"?q=set:{set_code.lower()}&unique=prints&page={page}")
        d = http_json(url)
        if not d or d.get("object") != "list":
            break
        out.extend(d.get("data", []))
        if progress:
            print(f"\r  拉取 {set_code} 第 {page} 页，累计 {len(out)} 张…", end="", flush=True)
        if not d.get("has_more"):
            break
        page += 1
        time.sleep(pause)          # Scryfall 礼仪：串行 + 间隔
    if progress:
        print(f"\r  {set_code} 拉取完成，共 {len(out)} 张印次" + " " * 20)
    return out


def scryfall_set_bulk(set_code, pause=0.12):
    """
    批量模式：一次分页请求拿到整个 set（每页 175 张）。
    比逐张单查快两个数量级——全量刷新从约 5 分钟降到十几秒。
    """
    remote = scryfall_set_all(set_code, pause=pause, progress=False)
    return {(c["set"].upper() + "-" + c["collector_number"]): c for c in remote}


def map_card(c, old=None):
    """Scryfall 印次 -> 站点 card 结构。old 存在时保留中文译名等本地字段。"""
    old = old or {}
    prices = c.get("prices") or {}
    uris = c.get("image_uris") or {}
    faces = c.get("faces") or []

    card = {
        "id": f"{c['set'].upper()}-{c['collector_number']}",
        "n": c.get("name", ""),
        "pn": c.get("printed_name") or "",
        "m": c.get("mana_cost", "") or "",
        "cmc": float(c.get("cmc") or 0),
        "t": c.get("type_line", "") or "",
        "o": c.get("oracle_text") or "",
        "a": c.get("artist") or "",
        "r": c.get("rarity") or "",
        "set": c["set"].upper(),
        "cn": c["collector_number"],
        "pt": "",
        "loy": "",
        "fin": c.get("finishes") or [],
        "img": {k: uris.get(k) for k in
                ("small", "normal", "large", "art_crop", "png", "border_crop")
                if uris.get(k)},
        "faces": [
            {
                "n": f.get("name", ""),
                "m": f.get("mana_cost", "") or "",
                "t": f.get("type_line", "") or "",
                "o": f.get("oracle_text") or "",
                "a": f.get("artist") or "",
                "pt": f.get("power", "") or "",
                "loy": f.get("loyalty", "") or "",
            }
            for f in faces
        ],
        "price": prices.get("usd"),
        "pricef": prices.get("usd_foil"),
        "pricee": prices.get("usd_etched"),
        "eur": prices.get("eur"),
        "lang": c.get("lang") or "en",
        # 与原站点格式保持一致：/card/{set}/{number}
        "sf": f"https://scryfall.com/card/{c['set'].lower()}/{c['collector_number']}",
        "edh": old.get("edh"),
    }

    # 单脸卡：把 power/toughness / loyalty 提到顶层（app.js 直接读 c.pt / c.loy）
    if not faces:
        card["pt"] = c.get("power") or ""
        card["loy"] = c.get("loyalty") or ""
    else:
        f0 = faces[0]
        card["pt"] = f0.get("power") or ""
        card["loy"] = f0.get("loyalty") or ""

    # ---- 保留本地/外部来源字段，Scryfall 没有这些 ----
    for k in ("zh", "zh_t", "zh_o"):
        card[k] = old.get(k, "")
    # 卡面双语的印刷名（旧版会从别处补）
    if not card["pn"]:
        card["pn"] = old.get("pn", "")
    if old.get("pn") and old["pn"] != card["n"] and not card["pn"]:
        card["pn"] = old["pn"]
    return card


# --------------------------------------------------------------------------
# 子命令
# --------------------------------------------------------------------------

def cmd_stats(args):
    data, _ = load()
    m = data["meta"]
    print(f"生成时间   {m.get('generated_at')}")
    print(f"发售       {len(data['releases'])} 场")
    print(f"drop       {sum(len(r['drops']) for r in data['releases'])} 个")
    print(f"卡牌       {len(data['cards'])} 张")
    print(f"引用条目   {sum(len(d['cards']) + len(d['bonus']) for r in data['releases'] for d in r['drops'])} 条")
    from collections import Counter
    print("\n按 set 代码：")
    for k, v in Counter(c["set"] for c in data["cards"]).most_common():
        print(f"  {k:8} {v:>5}")
    print("\n按 kind：")
    for k, v in Counter(r["kind"] for r in data["releases"]).most_common():
        print(f"  {k:16} {v:>4}")
    priced = sum(1 for c in data["cards"] if c.get("pricef") or c.get("price"))
    zh = sum(1 for c in data["cards"] if c.get("zh"))
    total = len(data["cards"])
    print(f"\n有价格 {priced}/{total}  有中文名 {zh}/{total}")


def cmd_verify(args):
    data, _ = load()
    errs, warns = [], []
    card_ids = {c["id"] for c in data["cards"]}

    dup = [c["id"] for c in data["cards"]
           if sum(1 for x in data["cards"] if x["id"] == c["id"]) > 1]
    if dup:
        errs.append(f"cards 里有重复 id：{sorted(set(dup))[:5]}")

    for ri, r in enumerate(data["releases"]):
        if r.get("kind") not in KINDS:
            errs.append(f"releases[{ri}] {r.get('t')} 的 kind 非法：{r.get('kind')}")
        for d in r["drops"]:
            for e in d["cards"] + d["bonus"]:
                if e.get("miss"):
                    continue
                if not e.get("id"):
                    errs.append(f"releases[{ri}]/{d['name']} 有条目既无 id 也无 miss")
                elif e["id"] not in card_ids:
                    errs.append(f"releases[{ri}]/{d['name']} 引用了不存在的卡：{e['id']}")
        # 计数是否与实际一致（app.js 直接用这两个数字渲染）
        nc = sum(len(d["cards"]) for d in r["drops"])
        nb = sum(len(d["bonus"]) for d in r["drops"])
        if r.get("ncards") != nc:
            errs.append(f"releases[{ri}] {r['t']} ncards={r.get('ncards')} 但实际 {nc}")
        if r.get("nbonus") != nb:
            errs.append(f"releases[{ri}] {r['t']} nbonus={r.get('nbonus')} 但实际 {nb}")

    for c in data["cards"]:
        if not c.get("img"):
            warns.append(f"{c['id']} 没有图片")
        if not c.get("n"):
            errs.append(f"{c['id']} 没有英文名")

    m = data["meta"]
    real = (len(data["releases"]),
            sum(len(r["drops"]) for r in data["releases"]),
            len(data["cards"]))
    if (m.get("releases"), m.get("drops"), m.get("cards")) != real:
        warns.append(f"meta 计数过期：meta={m.get('releases')}/{m.get('drops')}/{m.get('cards')} "
                     f"实际={real[0]}/{real[1]}/{real[2]}（用 touch_meta 修正）")

    for w in warns[:20]:
        print(f"[警告] {w}")
    if len(warns) > 20:
        print(f"[警告] …另有 {len(warns) - 20} 条")
    for e in errs[:30]:
        print(f"[错误] {e}")
    if len(errs) > 30:
        print(f"[错误] …另有 {len(errs) - 30} 条")

    print(f"\n校验完成：{len(errs)} 个错误，{len(warns)} 个警告")
    if errs:
        sys.exit(1)


def cmd_refresh(args):
    """
    刷新已有卡牌。默认走批量模式（按 set 一次拉完再对照），十几秒搞定全站。
    --single 退回逐张请求：适合网络不稳时重试，或只想核对单张卡。
    """
    data, trailing = load()
    cards = data["cards"]

    if args.card:
        idx = [i for i, c in enumerate(cards) if c["id"].lower() == args.card.lower()]
        if not idx:
            sys.exit(f"[错误] 本地没有这张卡：{args.card}")
        if args.limit:
            idx = idx[: args.limit]
    else:
        idx = list(range(len(cards)))
        if args.limit:
            idx = idx[: args.limit]

    print(f"待刷新 {len(idx)} 张卡"
          + ("（仅价格）" if args.only_price else "")
          + ("（逐张模式，较慢）" if args.single else "（批量模式）") + "…\n")

    # 先把需要的印次批量抓下来，key 为 "SET-编号"
    if not args.single:
        remote = {}
        wanted = {cards[i]["set"] for i in idx}
        for s in sorted(wanted):
            print(f"  拉取 {s} …", end="", flush=True)
            remote.update(scryfall_set_bulk(s, pause=args.pause))
            print(f" 拉取 {s} … {sum(1 for i in idx if cards[i]['set'] == s)} 张命中")
    else:
        remote = None

    changed, missing, failed = 0, 0, 0
    PRICE_KEYS = ("price", "pricef", "pricee", "eur")
    # 这些字段由本地/其它来源维护，refresh 不覆盖
    LOCAL_FIELDS = ("zh", "zh_t", "zh_o", "edh")

    for n, i in enumerate(idx, 1):
        old = cards[i]

        if remote is not None:
            sc = remote.get(old["id"])
        else:
            sc = scryfall_card(old["set"], old["cn"])
            if n % 50 == 0:
                time.sleep(args.pause)

        if sc is None:
            missing += 1
            if missing <= 8:
                print(f"  [跳过] Scryfall 无此印次：{old['id']}")
            continue

        if args.only_price:
            new = dict(old)
            p = sc.get("prices") or {}
            new["price"], new["pricef"] = p.get("usd"), p.get("usd_foil")
            new["pricee"], new["eur"] = p.get("usd_etched"), p.get("eur")
            cmp_keys = set(PRICE_KEYS)
        else:
            new = map_card(sc, old)
            cmp_keys = set(old) | set(new)

        diffs = [k for k in cmp_keys
                 if old.get(k) != new.get(k) and k not in LOCAL_FIELDS]
        if diffs:
            changed += 1
            if changed <= args.show:
                for k in sorted(diffs):
                    o, v = old.get(k), new.get(k)
                    if isinstance(o, (dict, list)):
                        continue
                    print(f"  {old['id']:>12} {k:<6} {str(o)[:38]!r} -> {str(v)[:38]!r}")
        if not args.dry_run:
            cards[i] = new

    print(f"\n共 {len(idx)} 张：{changed} 张有变化，{missing} 张 Scryfall 无印次")
    if args.dry_run:
        print("\n[试运行] 未写入任何改动。去掉 --dry-run 即可实际更新。")
        return
    if changed:
        touch_meta(data)
        save(data, trailing)
    else:
        print("[结果] 数据已是最新，未写入。")


def cmd_scan_new(args):
    data, _ = load()
    sets = args.set or sorted({c["set"] for c in data["cards"]})
    have = {c["id"] for c in data["cards"]}

    for s in sets:
        print(f"\n=== {s} ===")
        remote = scryfall_set_all(s, pause=args.pause)
        print(f"Scryfall 印次 {len(remote)} 张，本地 {sum(1 for c in data['cards'] if c['set'] == s)} 张")
        fresh = []
        for c in remote:
            cid = f"{c['set'].upper()}-{c['collector_number']}"
            if cid not in have:
                fresh.append(c)
        print(f"本地缺失 {len(fresh)} 张：")
        for c in sorted(fresh, key=lambda x: str(x["collector_number"])):
            date = c.get("released_at", "")[:10]
            print(f"  {c['set'].upper()}-{c['collector_number']:<8} "
                  f"{(c.get('name') or '')[:34]:<36} {date}")
        if args.json:
            out = [map_card(c) for c in fresh]
            path = f"{s}-new-{len(fresh)}.json"
            with open(os.path.join(ROOT, path), "w", encoding="utf-8") as f:
                json.dump(out, f, ensure_ascii=False, indent=1)
            print(f"  已导出可导入结构：{path}")

    print("\n说明：这些多半是尚未发售的新品（日期在未来）。"
          "\n要收录进站点，还得用 add-release 把它们挂到某场发售的 drop 里。")


CARD_DEFAULTS = {
    "id": "", "n": "", "pn": "", "zh": "", "m": "", "cmc": 0.0, "t": "",
    "zh_t": "", "o": "", "zh_o": "", "a": "", "r": "", "set": "", "cn": "",
    "pt": "", "loy": "", "fin": [], "img": {}, "faces": [], "price": None,
    "pricef": None, "pricee": None, "eur": None, "lang": "en", "sf": "", "edh": None,
}


def cmd_add_card(args):
    """从 Scryfall 拉一张卡补进数据包（未收录的新印次）。"""
    data, trailing = load()
    sc = scryfall_card(args.set, args.number)
    if sc is None:
        sys.exit(f"[错误] Scryfall 没有 {args.set}-{args.number}")
    cid = f"{sc['set'].upper()}-{sc['collector_number']}"
    if any(c["id"] == cid for c in data["cards"]):
        sys.exit(f"[错误] {cid} 已在数据包中，直接用 refresh 更新即可")

    card = map_card(sc)
    data["cards"].append(card)
    print(f"[新增] {cid}  {card['n']}  （{card['a']}）")
    print(f"       中文名/类型/规则尚未填充，站点会回落显示英文。")

    if args.attach:
        m = re.match(r"^(\d+)$", args.attach)
        if m:
            drop = data["releases"][int(m.group(1))]["drops"][0]
            where = f"releases[{args.attach}].drops[0] {drop['name']}"
        else:
            found = None
            for ri, r in enumerate(data["releases"]):
                for di, d in enumerate(r["drops"]):
                    if d["name"].lower() == args.attach.lower():
                        found = (ri, di, d)
            if not found:
                sys.exit(f"[错误] 找不到 drop：{args.attach}")
            where = f"releases[{found[0]}].drops[{found[1]}] {found[2]['name']}"
            drop = found[2]
        drop["cards"].append({"id": cid, "na": card["a"], "note": "", "dn": "", "tok": False})
        print(f"[挂载] 已加入 {where}")

    touch_meta(data)
    save(data, trailing)


def cmd_add_release(args):
    """按 JSON 规格新增一场发售。规格见 docs/release-spec.md。"""
    data, trailing = load()
    with open(args.spec, encoding="utf-8") as f:
        spec = json.load(f)

    for k in ("title", "drops"):
        if k not in spec:
            sys.exit(f"[错误] 规格缺少必填字段：{k}")

    kind = spec.get("kind", "drop_series")
    if kind not in KINDS:
        sys.exit(f"[错误] kind 非法：{kind!r}\n"
                 f"       只能是：{'、'.join(KINDS)}"
                 f"\n       （app.js 的类型筛选下拉框写死了这三个值，写别的会渲染不出来）")

    date = spec.get("date", "")
    if date and not re.match(r"^\d{4}-\d{2}-\d{2}$", date):
        sys.exit(f"[错误] date 格式应为 YYYY-MM-DD，收到：{date!r}")
    if date:
        try:
            datetime.date.fromisoformat(date)
        except ValueError:
            sys.exit(f"[错误] date 不是有效日期：{date!r}")

    if not isinstance(spec["drops"], list) or not spec["drops"]:
        sys.exit("[错误] drops 必须是非空数组")
    for i, dr in enumerate(spec["drops"]):
        if not dr.get("name"):
            sys.exit(f"[错误] drops[{i}] 缺少 name")
        for key in ("cards", "bonus"):
            if key in dr and not isinstance(dr[key], list):
                sys.exit(f"[错误] drops[{i}].{key} 必须是数组")

    # 卡牌 id 必须已存在于 cards，否则前端点开是空白
    ids = {c["id"] for c in data["cards"]}
    unknown = []
    for d in spec["drops"]:
        for e in d.get("cards", []) + d.get("bonus", []):
            cid = e.get("id")
            if cid and cid not in ids:
                unknown.append(f"{d['name']} -> {cid}")
    if unknown:
        sys.exit("[错误] 以下卡牌 id 不在数据包中，先跑 add-card：\n  "
                 + "\n  ".join(unknown[:15]))

    # 允许规格显式给出 ncards/nbonus，但必须与实际一致，否则以实际为准
    year = int(date[:4]) if date else 0
    drops = []
    for d in spec["drops"]:
        cards = d.get("cards", []) or []
        bonus = d.get("bonus", []) or []
        drops.append({
            "name": d["name"],
            "desc": d.get("desc", ""),
            "hidden": bool(d.get("hidden", False)),
            "pseudo": bool(d.get("pseudo", False)),
            "prices": d.get("prices", []),
            "pmin": d.get("pmin"),
            "cards": cards,
            "bonus": bonus,
            "tags": d.get("tags", []),
        })

    rel = {
        "t": spec["title"],
        "full": spec.get("full", spec["title"]),
        "kind": kind,
        "date": date,
        "year": year,
        "img": spec.get("img", ""),
        "set": spec.get("set", "SLD"),
        "desc": spec.get("desc", ""),
        "size": spec.get("size", f"{len(drops)} drops"),
        "wiki": spec.get("wiki", ""),
        "tags": spec.get("tags", []),
        "pmin": spec.get("pmin"),
        "drops": drops,
        "ncards": sum(len(d["cards"]) for d in drops),
        "nbonus": sum(len(d["bonus"]) for d in drops),
    }

    if args.at_top:
        data["releases"].insert(0, rel)
        pos = 0
        print("[警告] --at-top 会导致所有旧索引偏移，已有 #/r/N 链接会指向别场")
    else:
        pos = len(data["releases"])
        data["releases"].append(rel)
    print(f"[新增] {rel['t']}（{rel['ncards']} 张 / {rel['nbonus']} 赠卡，{rel['date'] or '待定'}）"
          f" -> releases[{pos}]")
    if not args.at_top:
        print(f"       追加在末尾，旧索引 #/r/0 ~ #/r/{pos - 1} 不受影响")

    touch_meta(data)
    save(data, trailing)
    print(f"\n[下一步] 运行 verify 校验，再刷新页面确认。")


def cmd_backup(args):
    os.makedirs(BACKUP_DIR, exist_ok=True)
    name = f"sl-data.{datetime.datetime.now():%Y%m%d-%H%M%S}.bak" if args.stamp else "sl-data.js.bak"
    dst = os.path.join(BACKUP_DIR, name)
    shutil.copy2(DATA_FILE, dst)
    print(f"[备份] {os.path.relpath(dst, ROOT)}")


# --------------------------------------------------------------------------

def main():
    p = argparse.ArgumentParser(
        description="SL Vault 数据维护工具",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__.split("设计约束")[-1],
    )
    p.add_argument("--pause", type=float, default=0.12,
                   help="每次请求间隔秒数，默认 0.12（别低于 0.1）")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("stats", help="查看数据包概况").set_defaults(fn=cmd_stats)
    sub.add_parser("verify", help="完整性校验").set_defaults(fn=cmd_verify)

    sp = sub.add_parser("refresh", help="从 Scryfall 刷新已有卡牌")
    sp.add_argument("--card", help="只刷这张，如 SLD-887")
    sp.add_argument("--only-price", action="store_true", help="只刷价格，最快")
    sp.add_argument("--single", action="store_true",
                    help="逐张请求（默认批量，快得多；网络不稳时可强制）")
    sp.add_argument("--limit", type=int, help="只处理前 N 张（调试用）")
    sp.add_argument("--show", type=int, default=15, help="打印前 N 条差异明细")
    sp.add_argument("--dry-run", action="store_true", help="只看会改什么，不写入")
    sp.set_defaults(fn=cmd_refresh)

    sp = sub.add_parser("scan-new", help="找出本地缺失的印次（只报告）")
    sp.add_argument("--set", action="append", help="限定 set 代码，可重复")
    sp.add_argument("--json", action="store_true", help="同时导出可导入结构")
    sp.set_defaults(fn=cmd_scan_new)

    sp = sub.add_parser("add-card", help="从 Scryfall 补进一张卡")
    sp.add_argument("set", help="set 代码，如 SLD")
    sp.add_argument("number", help="collector_number，如 887")
    sp.add_argument("--attach", help="挂到某个 drop：数字索引或 drop 名")
    sp.set_defaults(fn=cmd_add_card)

    sp = sub.add_parser("add-release", help="按 JSON 规格新增一场发售")
    sp.add_argument("spec", help="规格文件路径，见 docs/release-spec.md")
    sp.add_argument("--at-top", action="store_true", help="插到列表最前")
    sp.set_defaults(fn=cmd_add_release)

    sp = sub.add_parser("backup", help="手动备份")
    sp.add_argument("--stamp", action="store_true", help="文件名带时间戳")
    sp.set_defaults(fn=cmd_backup)

    args = p.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()