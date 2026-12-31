#!/usr/bin/env python3
"""向量库修复:让表内容按 oracle_id 与 cards.jsonl 严格对齐。

背景:并发跑过两次 build_vector_db.py(手动 + 定时重建竞态),add 交错导致
424 个 oracle 各出现两行、另 424 个 oracle 缺失(集中在中英文排序末尾)。

修复方式:
1. 删除表中重复 oracle 的全部行
2. 按 cards.jsonl 重新嵌入"重复 + 缺失"的 oracle,补插回表
3. 重建 FTS 索引并校验:行数 = 记录数,无重复、无缺失

用法: python3 scripts/repair_vector_db.py
(建议停掉 web 服务再跑,修完重启;嵌入 424 张约 1 分钟)
"""
import json
import os
from collections import Counter

import lancedb
from fastembed import TextEmbedding

from build_vector_db import DB_DIR, IN, MODEL_NAME, TABLE, embed_text, make_row


def main():
    records = {}
    for line in open(IN, encoding="utf-8"):
        c = json.loads(line)
        records[c["oracle_id"]] = c
    db = lancedb.connect(DB_DIR)
    tbl = db.open_table(TABLE)

    oids = (tbl.search().limit(1_000_000).to_arrow()
            .select(["oracle_id"])["oracle_id"].to_pylist())
    cnt = Counter(oids)
    dups = [o for o, n in cnt.items() if n > 1]
    missing = [o for o in records if o not in cnt]
    print(f"records={len(records)} rows={len(oids)} "
          f"dups={len(dups)} missing={len(missing)}")
    if not dups and not missing:
        print("无需修复")
        return

    # 1. 删除重复行的全部副本
    for o in dups:
        tbl.delete(f"oracle_id = '{o}'")
    print(f"deleted {len(dups)} duplicated oids")

    # 2. 重嵌并补插(重复的按 cards.jsonl 重嵌,缺失的直接补)
    fix = dups + missing
    texts = [embed_text(records[o]) for o in fix]
    model = TextEmbedding(MODEL_NAME)
    vecs = list(model.embed(texts))
    tbl.add([make_row(records[o], v, t) for o, v, t in zip(fix, vecs, texts)])
    print(f"re-embedded and inserted {len(fix)} cards")

    # 3. 重建 FTS 索引
    for fld in ("name_en", "name_zh", "text"):
        tbl.create_fts_index(fld, replace=True)
    print("fts index rebuilt")

    # 4. 校验
    oids2 = (tbl.search().limit(1_000_000).to_arrow()
             .select(["oracle_id"])["oracle_id"].to_pylist())
    cnt2 = Counter(oids2)
    dups2 = [o for o, n in cnt2.items() if n > 1]
    missing2 = [o for o in records if o not in cnt2]
    print(f"verify: rows={len(oids2)} dups={len(dups2)} missing={len(missing2)}")
    if dups2 or missing2 or len(oids2) != len(records):
        raise SystemExit("校验未通过!")
    print("OK: 表与 cards.jsonl 完全对齐")


if __name__ == "__main__":
    main()
