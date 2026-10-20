# 数据更新手册

这个站点的数据全在 **`web/public/sl-data.js`** 一个文件里。所谓"更新"就是用工具改写这个文件，vite 会在 dev / build 时自动伺服。

好消息是：**需要更新的数据几乎全部来自 Scryfall 免费公开 API，工具已经封装好了。**

---

## 目录

- [先搞清三件事](#先搞清三件事)
- [日常更新：刷价格](#日常更新刷价格)
- [新发售上线了](#新发售上线了)
- [完整命令参考](#完整命令参考)
- [数据来源分工](#数据来源分工)
- [排错](#排错)

---

## 先搞清三件事

### 1. 三种更新场景

| 场景 | 用什么命令 | 耗时 |
|---|---|---|
| 二级市场**价格**变了 | `refresh --only-price` | 约 30 秒 |
| 卡牌规则文字/画师/图片被 Scryfall 修正 | `refresh` | 约 40 秒 |
| 出了**新的一场发售** | `add-card` + `add-release` | 手动填规格 |

### 2. 三个数据来源

数据包里每个字段都有出处：

| 来源 | 提供字段 | 工具能自动更新？ |
|---|---|---|
| **Scryfall** | 英文名、法式异能、类型行、规则文字、画师、编号、稀有度、图片、USD/EUR 价格 | ✅ 是 |
| **mtgch** | 简中译名 `zh`、中文类型行 `zh_t`、中文规则文字 `zh_o` | ❌ 否，需手动填 |
| **mtg.wiki** | 发售日期、drop 结构、封面图、各 drop 定价、产品介绍 | ❌ 否，需手动填 |

**`refresh` 永远不会覆盖 `zh` / `zh_t` / `zh_o`** —— 这三个字段被显式列为"本地维护字段"。所以刷价格不会把你的中文翻译冲掉。

### 3. 有一条命令必须先跑

```bash
python3 tools/slvault.py verify
```

它会检查所有 drop 引用的卡牌 id 是否真实存在、`ncards` 计数是否对得上。**任何写入之后都跑一下**，出问题第一时间能发现。

---

## 日常更新：刷价格

卡牌价格天天变，这是最常见的操作。

```bash
# 先看看会改什么，不实际写入
python3 tools/slvault.py refresh --only-price --dry-run

# 确认无误后正式写入
python3 tools/slvault.py refresh --only-price
```

输出示例：

```
待刷新 2435 张卡（仅价格）（批量模式）…
  拉取 SLD … 拉取 SLD … 2361 张命中
  拉取 SLU … 拉取 SLU … 15 张命中
       SLD-722 pricef '4.11' -> '4.17'
      SLD-7039 pricef '5.46' -> '5.35'
      SLD-2546 price  '9.99' -> '10.12'

共 2435 张：1005 张有变化，0 张 Scryfall 无印次
[备份] sl-data.js.bak
[写入] sl-data.js  3.63 MB  ✓ 已回读校验
```

写完直接刷新浏览器即可。工具会自动留一份 `sl-data.js.bak`。

### 想连规则文字、画师、图片一起刷

```bash
python3 tools/slvault.py refresh          # 全字段刷新
python3 tools/slvault.py refresh --card SLD-887   # 只刷某一张
```

> **网络不稳怎么办**：默认是"批量模式"（按 set 一次拉完整页，最快）。
> 如果批量端点连不上，加 `--single` 退回逐张请求，慢但更稳：
> ```bash
> python3 tools/slvault.py refresh --only-price --single
> ```

---

## 新发售上线了

分两步：**先把卡补进来，再把发售搭起来**。

### 第一步：看看出了什么新卡

```bash
python3 tools/slvault.py scan-new --set SLD
```

```
Scryfall 印次 2843 张，本地 2361 张
本地缺失 482 张：
  SLD-2202  Abby, Merciless Soldier          2026-11-23
  ...
```

> **注意**：这里显示的大多是**尚未发售**的未来卡（日期在未来）。
> 别一股脑全加进来 —— 等它们真正发售、且确认属于某场发售时再收录。

### 第二步：把需要的卡补进数据包

```bash
# 单张
python3 tools/slvault.py add-card SLD 2202

# 也可以直接挂到已有的某个 drop 上（drop 名或数字索引都行）
python3 tools/slvault.py add-card SLD 2202 --attach "Summer Superdrop 2025"
```

`add-card` 会从 Scryfall 拉取卡图、画师、规则文字、编号、稀有度和价格。
**中文译名它是拉不到的** —— Scryfall 没有简中卡名，新卡的 `zh` 会留空，站点会回落显示英文。要补中文去 [mtgch](https://mtgch.com) 查。

### 第三步：搭起新发售

复制 `specs/minimal-example.json`，改成你要的样子：

```json
{
  "title": "Marvel: Doomsdrop",
  "kind": "drop_series",
  "date": "2026-11-23",
  "img": "https://files.mtg.wiki/Doomsdrop.jpg",
  "pmin": 29.99,
  "tags": ["Marvel"],
  "wiki": "https://mtg.wiki/page/...",
  "drops": [
    {
      "name": "Drop One",
      "cards": [{ "id": "SLD-2202", "note": "备注" }],
      "bonus": [{ "miss": true, "n": "未公开卡", "note": "随机/未公开" }]
    }
  ]
}
```

然后：

```bash
python3 tools/slvault.py add-release specs/my-new-drop.json
python3 tools/slvault.py verify
```

字段格式详见 **`docs/release-spec.md`**，完整真实样本见 `examples/release-spec.example.json`。

**要点**：
- `kind` 只能是 `drop_series` / `commander_deck` / `special` 三个值，写错会被拒绝
- `year`、`ncards`、`nbonus` **不要写**，工具自动算（写错会不一致）
- 未公布/未收录的卡用 `{"miss": true, "n": "卡名"}`，不要伪造 id
- 默认追加到列表末尾，**不会影响已有的 `#/r/N` 链接**

---

## 完整命令参考

```bash
python3 tools/slvault.py <命令> [选项]
```

| 命令 | 作用 |
|---|---|
| `stats` | 看当前数据包概况 |
| `verify` | 完整性校验（引用悬空、计数不符、meta 过期） |
| `refresh` | 从 Scryfall 刷新卡牌 |
| `scan-new` | 列出本地缺失的印次（只报告，不写入） |
| `add-card` | 从 Scryfall 补进一张卡 |
| `add-release` | 按 JSON 规格新增一场发售 |
| `backup` | 手动备份（`--stamp` 带时间戳） |

常用选项：

```bash
--dry-run          # 只看会改什么，不写入
--only-price       # 只刷价格（最快）
--single           # 逐张请求而非批量（网络不稳时用）
--limit N          # 只处理前 N 张（调试）
--card SLD-887     # 只处理某一张
--at-top           # 新发售插到列表最前（会打乱旧索引，慎用）
--pause 0.3        # 调慢请求间隔（默认 0.12 秒，别低于 0.1）
```

---

## 排错

**`卡牌 id 不在数据包中，先跑 add-card`**
规格里有卡还没补进 `cards[]`。先 `add-card SLD 1234` 再 `add-release`。

**`sl-data.js 解析失败`**
写入过程被打断，或手工改坏。恢复：
```bash
cp tools/backup/sl-data.js.bak public/sl-data.js
```
每次写入都会自动备份（在 tools/backup/）。工具也会在写完后回读校验，发现问题自动回滚。

**`kind 非法`**
`LairVault.vue` 里类型筛选下拉框写死了三个值，只能用 `drop_series` / `commander_deck` / `special`。

**中文名显示成英文**
Scryfall 没有简中卡名。新增卡的 `zh` 字段留空就是原因。去 mtgch 查译名，填进数据包里对应的卡。已收录的卡不会被 `refresh` 覆盖。

**批量拉取失败（TLS / 超时）**
加 `--single` 退回逐张模式，或调大 `--pause`。

**想改样式或布局**
页面已迁移进 mtg-edh-ai 的 Vue 应用（`src/components/LairVault.vue`，Tailwind 主题），改样式请改该组件。

---

## 一条重要的提醒

`sl-data.js` 是 3.8 MB 的单文件，浏览器每次都要完整加载它。本地双击打开无感，但**如果要挂到线上，这是首屏最大的瓶颈**。

真到那天再优化也来得及 —— 拆分或改懒加载都不影响数据结构。