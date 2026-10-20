# 新增发售的规格说明

`python3 tools/slvault.py add-release <规格.json>` 按本文件描述的格式新增一场发售。

## 最小示例

```json
{
  "title": "My New Drop Series",
  "date": "2026-12-01",
  "drops": [
    { "name": "Drop One", "cards": [{ "id": "SLD-1000" }] }
  ]
}
```

## 字段说明

### 顶层

| 字段 | 必填 | 说明 |
|---|---|---|
| `title` | ✅ | 显示名（`t`）。列表页和详情页标题都用它 |
| `drops` | ✅ | drop 数组，至少一个 |
| `full` | | 完整名（`full`），详情页副标题。缺省同 `title` |
| `kind` | | `drop_series`（默认）/ `commander_deck` / `special`。**必须是这三个之一**，否则 `verify` 报错 |
| `date` | | `YYYY-MM-DD`。留空或省略 → 显示"发售日待定"，`year` 自动为 0，归入"未定档"筛选 |
| `img` | | 封面图 URL。留空则列表页显示 `NO COVER` 斜纹占位 |
| `set` | | 系列代码，默认 `SLD` |
| `desc` | | 详情页介绍段落 |
| `size` | | 规模描述，如 `"6 drops (28 cards)"`。缺省自动算 |
| `wiki` | | mtg.wiki 页面链接，详情页右上角"原始页面"按钮指向它 |
| `tags` | | 字符串数组，如 `["Marvel"]`。会以紫色 chip 显示 |
| `pmin` | | 最低售价（数字，USD）。列表页显示 "$29.99 起" |

`year` 和 `ncards` / `nbonus` **不用写**，工具会自动算——这三个写错会导致 `verify` 报错。

### 每个 drop

| 字段 | 必填 | 说明 |
|---|---|---|
| `name` | ✅ | drop 名，详情页区块标题 |
| `cards` | | 卡牌条目数组。**必须先存在于 `cards[]` 里**，否则工具拒绝写入 |
| `bonus` | | 随包赠卡数组，结构同 `cards`。详情页渲染为金色"赠卡"区块 |
| `desc` | | drop 说明文字 |
| `prices` | | 价格数组，每项 `{"k":"非闪","v":"$29.99"}`。`k` 是标签，`v` 是显示值 |
| `pmin` | | 该 drop 最低价 |
| `hidden` | | `true` → 金色"隐藏/超稀有赠卡"角标，整块用金色调背景 |
| `pseudo` | | `true` → 金色"赠卡池"角标 |
| `tags` | | 字符串数组 |

### 卡牌条目

推荐用 `id` 引用 `cards[]` 里的卡：

```json
{ "id": "SLD-1858", "note": "标注文字", "dn": "卡面显示的另一名字", "tok": false }
```

| 字段 | 说明 |
|---|---|
| `id` | 对应 `cards[].id` |
| `note` | 卡图下方小字备注（画师行下面） |
| `dn` | drop 名下的显示名，有别于卡本身的名字时用（如改名皮肤卡） |
| `na` | 画师名。为空时 `app.js` 回落到 `cards[].a` |
| `tok` | `true` → 卡牌左上角显示蓝色 `TOKEN` 角标 |

未收录的卡用 `miss`：

```json
{ "miss": true, "n": "未公开卡名", "note": "随机/未公开" }
```

渲染成灰色占位块（显示名称而非卡图）。**这是收录未公布卡片的正确方式**——不要为它伪造 `id`。

## 完整示例

见 `examples/release-spec.example.json`，里面是一场真实发售的完整结构，可直接复制改。

## 正确流程

```bash
# 1. 先把新卡补进 cards[]（会从 Scryfall 拉图/画师/规则/价格）
python3 tools/slvault.py add-card SLD 1234

# 2. 再挂到发售上
python3 tools/slvault.py add-release specs/my-new-drop.json

# 3. 校验
python3 tools/slvault.py verify
```

也可以分两步走：先 `add-card --attach "drop名"` 把卡挂进已有 drop，再用 `add-release` 加新发售。

## 两个坑

1. **索引会移位**。`add-release` 默认追加到末尾（`releases[128]`），旧链接 `#/r/0`~`#/r/127` 不受影响。用 `--at-top` 插到最前则会导致所有旧索引偏移，慎用。

2. **中文译名不会自动来**。`add-card` 只从 Scryfall 拉数据，而 Scryfall 没有简中卡名（除非该卡本身有中文版印次）。新增卡的 `zh` / `zh_t` / `zh_o` 会留空，站点会回落显示英文名。要补中文，去 [mtgch](https://mtgch.com) 查简中译名，或跑 `refresh` —— 若该卡在 Scryfall 有 `zhs` 印次，`map_card` 会带上对应字段。

   注意 `refresh` **不会**覆盖已有的 `zh*` 字段，它们被列为"本地维护字段"。