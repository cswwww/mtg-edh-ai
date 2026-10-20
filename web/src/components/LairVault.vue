<script setup>
import { ref, reactive, computed, onMounted, onUnmounted, nextTick, watch } from 'vue'

/* ---------------- 数据加载 ---------------- */
const D = ref(null)
const loadError = ref('')

function loadData() {
  return new Promise((resolve, reject) => {
    if (window.__SL__) return resolve(window.__SL__)
    const s = document.createElement('script')
    s.src = '/sl-data.js'
    s.onload = () => (window.__SL__ ? resolve(window.__SL__) : reject(new Error('数据格式错误')))
    s.onerror = () => reject(new Error('数据文件加载失败'))
    document.head.appendChild(s)
  })
}

const CARDS = computed(() => {
  const m = new Map()
  if (D.value) D.value.cards.forEach((c) => m.set(c.id, c))
  return m
})

const APPEARS = computed(() => {
  const m = new Map()
  if (!D.value) return m
  D.value.releases.forEach((r) => {
    r.drops.forEach((d) => {
      d.cards.forEach((e) => push(e.id, r, d, false))
      d.bonus.forEach((e) => push(e.id, r, d, true))
    })
  })
  function push(id, r, d, bonus) {
    if (!id) return
    if (!m.has(id)) m.set(id, [])
    m.get(id).push({ r, d, bonus })
  }
  return m
})

const years = computed(() =>
  D.value
    ? [...new Set(D.value.releases.map((r) => r.year).filter(Boolean))].sort((a, b) => b - a)
    : []
)

/* ---------------- 状态 ---------------- */
const state = reactive({
  view: 'releases',   // releases | cards
  q: '',
  year: 'all',
  kind: 'all',
  sort: 'date-desc',
  cardLimit: 160,
})

const scroller = ref(null)
const scrollMemo = { releases: 0, cards: 0 }
const restorePending = ref(false)
const topPending = ref(false)
const detailIdx = ref(null)      // 当前详情的发售索引,null = 列表
const lastVisited = ref(-1)
const showToTop = ref(false)
const qInput = ref(null)

/* ---------------- 过滤 ---------------- */
function matchQuery(r, q) {
  if (!q) return true
  const needle = q.toLowerCase()
  if ((r.t + ' ' + r.full + ' ' + (r.desc || '')).toLowerCase().includes(needle)) return true
  for (const d of r.drops) {
    if ((d.name + ' ' + (d.desc || '')).toLowerCase().includes(needle)) return true
    for (const e of d.cards.concat(d.bonus)) {
      if (e.miss) {
        if ((e.n || '').toLowerCase().includes(needle)) return true
        continue
      }
      const c = CARDS.value.get(e.id)
      if (!c) continue
      if ((c.n + ' ' + (c.zh || '') + ' ' + (c.pn || '') + ' ' + c.a + ' ' +
        c.set + c.cn + ' ' + (e.dn || '')).toLowerCase().includes(needle)) return true
    }
  }
  return false
}

const filteredReleases = computed(() => {
  if (!D.value) return []
  let list = D.value.releases.filter((r) => {
    if (state.year !== 'all' && String(r.year) !== state.year) return false
    if (state.kind !== 'all' && r.kind !== state.kind) return false
    return matchQuery(r, state.q)
  })
  const s = state.sort
  list = list.slice().sort((a, b) => {
    if (s === 'date-asc') return (a.date || '9999') < (b.date || '9999') ? -1 : 1
    if (s === 'name') return a.t.localeCompare(b.t, 'en')
    if (s === 'cards') return b.ncards - a.ncards
    if (s === 'price') return (a.pmin || 1e9) - (b.pmin || 1e9)
    return (a.date || '0000') > (b.date || '0000') ? -1 : 1
  })
  return list
})

const filteredCards = computed(() => {
  if (!D.value) return []
  const q = state.q.toLowerCase().trim()
  let pool = D.value.cards
  if (q) {
    pool = pool.filter((c) => {
      if ((c.n + ' ' + (c.zh || '') + ' ' + (c.pn || '') + ' ' + c.a + ' ' +
        c.set + c.cn).toLowerCase().includes(q)) return true
      const ap = APPEARS.value.get(c.id) || []
      return ap.some((x) => (x.r.t + ' ' + x.d.name).toLowerCase().includes(q))
    })
  }
  if (state.year !== 'all' || state.kind !== 'all') {
    pool = pool.filter((c) => {
      const ap = APPEARS.value.get(c.id) || []
      return ap.some((x) =>
        (state.year === 'all' || String(x.r.year) === state.year) &&
        (state.kind === 'all' || x.r.kind === state.kind))
    })
  }
  return pool
})

const countsText = computed(() => {
  if (!D.value) return ''
  if (state.view === 'cards') {
    const list = filteredCards.value
    return `共 ${list.length} 张卡牌 · 显示 ${Math.min(list.length, state.cardLimit)}`
  }
  const list = filteredReleases.value
  const totalCards = list.reduce((s, r) => s + r.ncards, 0)
  return `${list.length} 个发售 · ${totalCards} 张卡`
})

/* ---------------- 详情导航 ---------------- */
const currentRelease = computed(() =>
  detailIdx.value != null && D.value ? D.value.releases[detailIdx.value] : null
)
const detailPos = computed(() =>
  currentRelease.value ? filteredReleases.value.findIndex((x) => x._i === detailIdx.value) : -1
)
const prevRelease = computed(() => {
  const p = detailPos.value
  return p > 0 ? filteredReleases.value[p - 1] : null
})
const nextRelease = computed(() => {
  const p = detailPos.value
  return p >= 0 && p < filteredReleases.value.length - 1 ? filteredReleases.value[p + 1] : null
})

function goDetail(idx) {
  if (detailIdx.value == null) {
    scrollMemo[state.view] = scroller.value ? scroller.value.scrollTop : 0
    restorePending.value = true
  }
  detailIdx.value = idx
  lastVisited.value = idx
  topPending.value = false
  nextTick(() => { if (scroller.value) scroller.value.scrollTop = 0 })
}
function backToList() {
  detailIdx.value = null
  nextTick(() => {
    if (scroller.value) scroller.value.scrollTop = scrollMemo.releases
  })
}
watch(() => state.view, () => {
  detailIdx.value = null
  topPending.value = true
  nextTick(() => { if (scroller.value) scroller.value.scrollTop = 0 })
})

function onFilterChange() {
  topPending.value = true
  detailIdx.value = null
  nextTick(() => { if (scroller.value && topPending.value) { scroller.value.scrollTop = 0; topPending.value = false } })
}

/* ---------------- 搜索 ---------------- */
let qTimer = null
function onQInput() {
  clearTimeout(qTimer)
  qTimer = setTimeout(() => {
    state.q = (qInput.value?.value || '').trim()
    state.cardLimit = 160
    onFilterChange()
  }, 180)
}
function clearQ() {
  if (qInput.value) qInput.value.value = ''
  state.q = ''
  state.cardLimit = 160
  onFilterChange()
  qInput.value?.focus()
}

/* ---------------- 卡牌弹窗 ---------------- */
const cardModalId = ref(null)
const imgModalSrc = ref('')
const cardLang = ref('zh')

const modalCard = computed(() =>
  cardModalId.value != null ? CARDS.value.get(cardModalId.value) : null
)
const modalAppears = computed(() =>
  cardModalId.value != null ? (APPEARS.value.get(cardModalId.value) || []) : []
)

function openCard(id) {
  const c = CARDS.value.get(id)
  if (!c) return
  cardLang.value = c.zh_o ? 'zh' : 'en'
  cardModalId.value = id
}
function closeCard() { cardModalId.value = null }
function openImg(src) { imgModalSrc.value = src }
function closeImg() { imgModalSrc.value = '' }

const MANA_COLORS = {
  W: { bg: '#ece5ce', fg: '#191715' },
  U: { bg: '#5ba4cf', fg: '#191715' },
  B: { bg: '#8c7cae', fg: '#f4ecd8' },
  R: { bg: '#d95f4e', fg: '#f4ecd8' },
  G: { bg: '#6ebf71', fg: '#191715' },
  C: { bg: '#cfd6e4', fg: '#191715' },
}
function manaList(cost) {
  if (!cost) return []
  return cost.replace(/[{}]/g, ' ').trim().split(/\s+/).filter(Boolean)
}
function manaStyle(sym) {
  const m = MANA_COLORS[sym]
  return m ? { background: m.bg, color: m.fg } : { background: '#3a332a', color: '#f4ecd8' }
}

const RARITY = { common: '普通', uncommon: '非普通', rare: '稀有', mythic: '秘稀', special: '特殊', bonus: '赠卡' }

function priceLine(c) {
  const parts = []
  if (c.price) parts.push(`非闪 $${c.price}`)
  if (c.pricef) parts.push(`闪 $${c.pricef}`)
  if (c.pricee) parts.push(`蚀刻 $${c.pricee}`)
  return parts.length ? parts.join(' · ') : '—'
}

/* ---------------- 工具 ---------------- */
function fmtDate(d) {
  if (!d) return ''
  const [y, m, dd] = d.split('-')
  if (!m) return y
  return `${y} 年 ${+m} 月${dd ? ' ' + +dd + ' 日' : ''}`
}
function fmtUsd(v) {
  const n = Number(v)
  if (!n) return ''
  return '$' + n.toFixed(2)
}
function cardImg(c, size) {
  if (!c || !c.img) return ''
  return c.img[size] || c.img.normal || c.img.small || ''
}
function shownName(c) { return c.zh || c.n }
function altName(c) { return c.zh ? c.n : (c.pn || '') }

function exportReleaseCsv(r) {
  const rows = [['发售', '发售日期', 'Drop', '卡名（中文）', '卡名（英文）', '画师', '编号', '类型', '赠卡', '备注', 'Scryfall价(USD)']]
  r.drops.forEach((d) => {
    const add = (e, bonus) => {
      const c = e.id ? CARDS.value.get(e.id) : null
      rows.push([
        r.t, r.date, d.name,
        c ? c.zh : (e.n || ''),
        c ? c.n : (e.n || ''),
        c ? c.a : (e.na || ''),
        c ? `${c.set} ${c.cn}` : '',
        c ? (c.zh_t || c.t) : '',
        bonus ? '是' : '',
        e.note || '',
        c ? (c.price || '') : '',
      ])
    }
    d.cards.forEach((e) => add(e, false))
    d.bonus.forEach((e) => add(e, true))
  })
  const csv = rows.map((row) => row.map((v) => `"${String(v == null ? '' : v).replace(/"/g, '""')}"`).join(',')).join('\r\n')
  const blob = new Blob(['﻿' + csv], { type: 'text/csv;charset=utf-8' })
  const a = document.createElement('a')
  a.href = URL.createObjectURL(blob)
  a.download = `SecretLair_${r.t.replace(/[\\/:*?"<>|]/g, '_')}.csv`
  a.click()
  URL.revokeObjectURL(a.href)
}

/* ---------------- 滚动 / 快捷键 ---------------- */
let scrollTicking = false
function onScroll() {
  if (scrollTicking) return
  scrollTicking = true
  requestAnimationFrame(() => {
    showToTop.value = (scroller.value?.scrollTop || 0) > 400
    scrollTicking = false
  })
}
function goTop() { scroller.value?.scrollTo({ top: 0, behavior: 'smooth' }) }

function onKey(e) {
  if (e.key === '/' && document.activeElement !== qInput.value) {
    e.preventDefault()
    qInput.value?.focus()
  }
  if (e.key === 'Escape') { closeCard(); closeImg() }
  if (e.key === 'Home' && document.activeElement !== qInput.value && !/INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName)) {
    e.preventDefault()
    goTop()
  }
  if (e.altKey && detailIdx.value != null && (e.key === 'ArrowLeft' || e.key === 'ArrowRight')) {
    const t = e.key === 'ArrowLeft' ? prevRelease.value : nextRelease.value
    if (t) { e.preventDefault(); goDetail(t._i) }
  }
}

onMounted(async () => {
  try {
    D.value = await loadData()
    D.value.releases.forEach((r, ri) => { r._i = ri })
    document.title = `Secret Lair 资料库 · ${D.value.meta.releases} 场发售 / ${D.value.meta.cards} 张卡`
  } catch (e) {
    loadError.value = e.message
  }
  window.addEventListener('keydown', onKey)
})
onUnmounted(() => {
  window.removeEventListener('keydown', onKey)
  clearTimeout(qTimer)
})
</script>

<template>
  <div class="flex min-h-0 flex-1 flex-col">
    <!-- 工具行:搜索 + 视图切换 + 筛选 -->
    <div class="flex flex-wrap items-center gap-2 border-b border-line bg-panel px-4 py-2">
      <div class="relative min-w-0 flex-1 basis-64">
        <svg viewBox="0 0 24 24" width="15" height="15" class="pointer-events-none absolute left-2 top-1/2 -translate-y-1/2 text-faint">
          <path d="M10 4a6 6 0 104.47 10.03l4.25 4.25 1.41-1.41-4.25-4.25A6 6 0 0010 4zm0 2a4 4 0 110 8 4 4 0 010-8z" fill="currentColor"/>
        </svg>
        <input
          ref="qInput"
          type="search"
          class="w-full rounded-sm border border-line bg-panel2 py-1.5 pl-7 pr-6 text-xs text-parch outline-none placeholder:text-faint focus:border-golddim"
          placeholder="搜索卡名（中/英）、drop、画师、编号… 按 / 聚焦"
          autocomplete="off"
          spellcheck="false"
          @input="onQInput"
        />
        <button
          v-if="state.q"
          class="absolute right-1.5 top-1/2 -translate-y-1/2 text-faint transition-colors hover:text-gold"
          title="清空"
          @click="clearQ"
        >×</button>
      </div>

      <div class="flex shrink-0 gap-1">
        <button
          class="rounded-sm px-3 py-1.5 text-[11px] tracking-widest transition-colors"
          :class="state.view === 'releases' ? 'bg-gold font-bold text-ink' : 'bg-panel2 text-mute hover:text-parch'"
          @click="state.view = 'releases'"
        >按发售</button>
        <button
          class="rounded-sm px-3 py-1.5 text-[11px] tracking-widest transition-colors"
          :class="state.view === 'cards' ? 'bg-gold font-bold text-ink' : 'bg-panel2 text-mute hover:text-parch'"
          @click="state.view = 'cards'"
        >按卡牌</button>
      </div>

      <div class="flex shrink-0 items-center gap-2 text-[11px]">
        <label class="text-faint">年份</label>
        <select v-model="state.year" class="rounded-sm border border-line bg-panel2 px-1.5 py-1.5 text-mute outline-none focus:border-golddim" @change="onFilterChange">
          <option value="all">全部年份</option>
          <option v-for="y in years" :key="y" :value="String(y)">{{ y }}</option>
          <option value="0">未定档</option>
        </select>
        <label class="text-faint">类型</label>
        <select v-model="state.kind" class="rounded-sm border border-line bg-panel2 px-1.5 py-1.5 text-mute outline-none focus:border-golddim" @change="onFilterChange">
          <option value="all">全部</option>
          <option value="drop_series">Drop Series / Superdrop</option>
          <option value="commander_deck">Commander Deck</option>
          <option value="special">特殊产品</option>
        </select>
        <label class="text-faint">排序</label>
        <select v-model="state.sort" class="rounded-sm border border-line bg-panel2 px-1.5 py-1.5 text-mute outline-none focus:border-golddim" @change="onFilterChange">
          <option value="date-desc">发售时间 · 新→旧</option>
          <option value="date-asc">发售时间 · 旧→新</option>
          <option value="name">名称 A→Z</option>
          <option value="cards">卡牌数量</option>
          <option value="price">最低售价</option>
        </select>
      </div>

      <span class="ml-auto shrink-0 font-num text-[11px] text-faint">{{ countsText }}</span>
    </div>

    <!-- 内容区 -->
    <div ref="scroller" class="min-h-0 flex-1 overflow-y-auto" @scroll="onScroll">
      <div class="mx-auto max-w-6xl p-4">
        <div v-if="loadError" class="py-20 text-center text-sm text-mute">{{ loadError }}<br><span class="text-xs text-faint">请确认 public/sl-data.js 存在</span></div>
        <p v-else-if="!D" class="py-20 text-center text-xs text-faint">数据加载中…</p>

        <!-- 发售详情 -->
        <template v-else-if="currentRelease">
          <div class="mb-4 flex flex-wrap items-center gap-2">
            <button class="rounded-sm border border-line bg-panel2 px-3 py-1.5 text-[11px] text-mute transition-colors hover:text-parch" @click="backToList">‹ 返回列表（回到刚才的位置）</button>
            <button class="rounded-sm border border-line bg-panel2 px-3 py-1.5 text-[11px] text-mute transition-colors hover:text-parch" @click="exportReleaseCsv(currentRelease)">导出本批次 CSV</button>
            <a class="rounded-sm border border-line bg-panel2 px-3 py-1.5 text-[11px] text-mute transition-colors hover:text-parch" :href="currentRelease.wiki" target="_blank" rel="noopener">mtg.wiki 原始页面 ↗</a>
            <span v-if="detailPos >= 0 && filteredReleases.length > 1" class="ml-auto flex items-center gap-1.5">
              <button class="rounded-sm border border-line bg-panel2 px-2.5 py-1.5 text-[11px] text-mute transition-colors hover:text-parch disabled:opacity-40" :disabled="!prevRelease" :title="prevRelease?.t" @click="prevRelease && goDetail(prevRelease._i)">‹ 上一场</button>
              <span class="font-num text-[11px] text-faint">{{ detailPos + 1 }} / {{ filteredReleases.length }}</span>
              <button class="rounded-sm border border-line bg-panel2 px-2.5 py-1.5 text-[11px] text-mute transition-colors hover:text-parch disabled:opacity-40" :disabled="!nextRelease" :title="nextRelease?.t" @click="nextRelease && goDetail(nextRelease._i)">下一场 ›</button>
            </span>
          </div>

          <div class="mb-6 flex flex-wrap gap-5">
            <div class="w-52 shrink-0 overflow-hidden rounded-sm border border-line bg-panel2">
              <img v-if="currentRelease.img" :src="currentRelease.img" :alt="currentRelease.t" class="w-full">
            </div>
            <div class="min-w-0 flex-1">
              <h2 class="font-display text-2xl font-bold tracking-wide text-parch">{{ currentRelease.t }}</h2>
              <p class="mt-1 text-xs text-faint">{{ currentRelease.full }}</p>
              <div class="mt-3 flex flex-wrap gap-x-5 gap-y-1 text-xs text-mute">
                <span>发售 <b class="text-parch">{{ currentRelease.date ? fmtDate(currentRelease.date) : '待定' }}</b></span>
                <span>规模 <b class="text-parch">{{ currentRelease.size || currentRelease.drops.length + ' drops' }}</b></span>
                <span>内容 <b class="text-parch">{{ currentRelease.ncards }} 张卡</b><template v-if="currentRelease.nbonus"> + <b class="text-parch">{{ currentRelease.nbonus }} 张赠卡</b></template></span>
                <span v-if="currentRelease.pmin">售价 <b class="text-gold">{{ fmtUsd(currentRelease.pmin) }} 起</b></span>
                <span>系列代码 <b class="font-num text-parch">{{ currentRelease.set }}</b></span>
              </div>
              <div v-if="currentRelease.tags.length" class="mt-3 flex flex-wrap gap-1.5">
                <span v-for="(t, i) in currentRelease.tags" :key="i" class="rounded-sm border border-golddim bg-golddim/30 px-2 py-0.5 text-[10px] text-gold">{{ t.trim() }}</span>
              </div>
              <p v-if="currentRelease.desc" class="mt-3 max-w-2xl text-xs leading-relaxed text-mute">{{ currentRelease.desc }}</p>
            </div>
          </div>

          <section v-for="(d, di) in currentRelease.drops" :key="di" class="mb-5 rounded-sm border border-line bg-panel">
            <div class="flex flex-wrap items-center justify-between gap-2 border-b border-line px-4 py-2.5">
              <div class="font-display text-sm font-bold tracking-wide text-parch">{{ d.name }}</div>
              <div class="flex flex-wrap items-center gap-1.5">
                <span v-if="d.hidden" class="rounded-sm border border-golddim bg-golddim/30 px-2 py-0.5 text-[10px] text-gold">隐藏 / 超稀有赠卡</span>
                <span v-else-if="d.pseudo" class="rounded-sm border border-golddim bg-golddim/30 px-2 py-0.5 text-[10px] text-gold">赠卡池</span>
                <span v-if="!d.prices.length && !d.cards.length" class="rounded-sm border border-line px-2 py-0.5 text-[10px] text-faint">资料待补</span>
                <span class="rounded-sm border border-line px-2 py-0.5 text-[10px] text-mute">{{ d.cards.length }} 张<template v-if="d.bonus.length"> + {{ d.bonus.length }} 赠卡</template></span>
              </div>
            </div>
            <div class="px-4 py-3">
              <div v-if="d.prices.length" class="mb-3 flex flex-wrap gap-1.5">
                <span v-for="(p, pi) in d.prices" :key="pi" class="rounded-sm border border-line bg-panel2 px-2 py-0.5 font-num text-[10px] text-mute"><span class="text-faint">{{ p.k }}</span> {{ p.v }}</span>
              </div>
              <p v-if="d.desc" class="mb-3 text-xs leading-relaxed text-mute">{{ d.desc }}</p>

              <div v-if="d.cards.length" class="grid grid-cols-2 gap-3 sm:grid-cols-4 md:grid-cols-6 lg:grid-cols-8">
                <div v-for="(e, ei) in d.cards" :key="ei" class="group cursor-pointer" @click="!e.miss && e.id && openCard(e.id)">
                  <template v-if="e.miss">
                    <div class="flex aspect-[63/88] items-center justify-center rounded-sm border border-dashed border-line bg-panel2 p-1 text-center text-[10px] text-faint">{{ e.n || '未知卡牌' }}</div>
                    <div class="mt-1 text-[11px] text-parch">{{ e.n || '未知' }}</div>
                    <div class="text-[10px] text-faint">{{ e.note || '随机 / 未公开' }}</div>
                  </template>
                  <template v-else>
                    <div class="relative">
                      <img v-if="cardImg(CARDS.get(e.id), 'small')" :src="cardImg(CARDS.get(e.id), 'small')" :alt="shownName(CARDS.get(e.id))" loading="lazy" class="cardimg aspect-[63/88] w-full rounded-sm object-cover" @load="$event.target.classList.add('loaded')">
                      <div v-else class="flex aspect-[63/88] items-center justify-center rounded-sm bg-panel2 p-1 text-center text-[10px] text-faint">{{ shownName(CARDS.get(e.id)) }}</div>
                      <span v-if="e.tok" class="absolute left-1 top-1 rounded-sm bg-ink/80 px-1 py-px font-num text-[9px] text-gold">TOKEN</span>
                    </div>
                    <div class="hl-title mt-1 truncate text-[11px] text-parch">{{ shownName(CARDS.get(e.id)) }}</div>
                    <div class="truncate text-[10px] text-faint">{{ altName(CARDS.get(e.id)) }}</div>
                    <div class="truncate text-[10px] text-faint">{{ CARDS.get(e.id)?.a || e.na || '' }}</div>
                    <div v-if="CARDS.get(e.id)?.pricef || CARDS.get(e.id)?.price" class="font-num text-[10px] text-gold">{{ fmtUsd(CARDS.get(e.id).pricef || CARDS.get(e.id).price) }}</div>
                  </template>
                </div>
              </div>

              <template v-if="d.bonus.length">
                <p class="mb-2 mt-4 text-xs text-mute"><b class="text-gold">随包赠卡</b> —— 每个 drop 内附的额外卡，可能随机、也可能是超稀有隐藏款。</p>
                <div class="grid grid-cols-2 gap-3 sm:grid-cols-4 md:grid-cols-6 lg:grid-cols-8">
                  <div v-for="(e, ei) in d.bonus" :key="ei" class="group cursor-pointer" @click="!e.miss && e.id && openCard(e.id)">
                    <div class="relative">
                      <img v-if="!e.miss && cardImg(CARDS.get(e.id), 'small')" :src="cardImg(CARDS.get(e.id), 'small')" :alt="shownName(CARDS.get(e.id))" loading="lazy" class="cardimg aspect-[63/88] w-full rounded-sm object-cover" @load="$event.target.classList.add('loaded')">
                      <div v-else class="flex aspect-[63/88] items-center justify-center rounded-sm border border-dashed border-golddim bg-panel2 p-1 text-center text-[10px] text-faint">{{ e.miss ? (e.n || '未知卡牌') : shownName(CARDS.get(e.id)) }}</div>
                      <span class="absolute left-1 top-1 rounded-sm bg-golddim/80 px-1 py-px text-[9px] font-bold text-ink">赠卡</span>
                    </div>
                    <div class="hl-title mt-1 truncate text-[11px] text-parch">{{ e.miss ? (e.n || '未知') : shownName(CARDS.get(e.id)) }}</div>
                    <div class="truncate text-[10px] text-faint">{{ e.miss ? (e.note || '随机 / 未公开') : altName(CARDS.get(e.id)) }}</div>
                    <div v-if="!e.miss && (CARDS.get(e.id)?.pricef || CARDS.get(e.id)?.price)" class="font-num text-[10px] text-gold">{{ fmtUsd(CARDS.get(e.id).pricef || CARDS.get(e.id).price) }}</div>
                  </div>
                </div>
              </template>
            </div>
          </section>
        </template>

        <!-- 发售列表 -->
        <template v-else-if="state.view === 'releases'">
          <p v-if="!filteredReleases.length" class="py-20 text-center text-sm text-mute">没有符合条件的 Secret Lair<br><span class="text-xs text-faint">试试清空筛选或换个关键词</span></p>
          <div v-else class="grid grid-cols-2 gap-3 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5">
            <article
              v-for="r in filteredReleases"
              :key="r._i"
              class="group relative cursor-pointer overflow-hidden rounded-sm border transition-colors"
              :class="r._i === lastVisited ? 'border-golddim bg-golddim/20' : 'border-line bg-panel hover:border-golddim'"
              @click="goDetail(r._i)"
            >
              <div v-if="r._i === lastVisited" class="absolute right-0 top-0 z-10 rounded-bl-sm bg-gold px-1.5 py-0.5 text-[9px] font-bold text-ink">刚看过</div>
              <div class="flex aspect-[16/9] items-center justify-center overflow-hidden bg-panel2">
                <img v-if="r.img" :src="r.img" :alt="r.t" loading="lazy" class="h-full w-full object-cover transition-opacity group-hover:opacity-90" @error="$event.target.style.display = 'none'">
                <span v-if="!r.img" class="font-num text-[10px] tracking-widest text-faint">NO COVER</span>
              </div>
              <div class="p-2.5">
                <div class="hl-title truncate text-xs font-bold text-parch">{{ r.t }}</div>
                <div class="mt-0.5 truncate text-[10px] text-faint">
                  {{ r.date ? fmtDate(r.date) : '发售日待定' }}
                  <span v-if="r.kind === 'commander_deck'" class="text-gold"> · 指挥官套牌</span>
                </div>
                <div class="mt-1.5 flex flex-wrap gap-1">
                  <span class="rounded-sm border border-line px-1.5 py-px text-[9px] text-mute">{{ r.drops.length }} drop</span>
                  <span class="rounded-sm border border-line px-1.5 py-px text-[9px] text-mute">{{ r.ncards }} 张</span>
                  <span v-if="r.nbonus" class="rounded-sm border border-golddim px-1.5 py-px text-[9px] text-gold">{{ r.nbonus }} 赠卡</span>
                  <span v-if="r.pmin" class="rounded-sm border border-line px-1.5 py-px font-num text-[9px] text-mute">{{ fmtUsd(r.pmin) }} 起</span>
                  <span v-for="(t, ti) in r.tags.slice(0, 2)" :key="ti" class="rounded-sm border border-golddim px-1.5 py-px text-[9px] text-gold">{{ t.trim() }}</span>
                </div>
              </div>
            </article>
          </div>
        </template>

        <!-- 卡牌列表 -->
        <template v-else>
          <p v-if="!filteredCards.length" class="py-20 text-center text-sm text-mute">没有符合条件的卡牌</p>
          <template v-else>
            <div class="grid grid-cols-2 gap-3 sm:grid-cols-4 md:grid-cols-6 lg:grid-cols-8">
              <div v-for="c in filteredCards.slice(0, state.cardLimit)" :key="c.id" class="group cursor-pointer" @click="openCard(c.id)">
                <img v-if="cardImg(c, 'small')" :src="cardImg(c, 'small')" :alt="shownName(c)" loading="lazy" class="cardimg aspect-[63/88] w-full rounded-sm object-cover" @load="$event.target.classList.add('loaded')">
                <div v-else class="flex aspect-[63/88] items-center justify-center rounded-sm bg-panel2 p-1 text-center text-[10px] text-faint">{{ shownName(c) }}</div>
                <div class="hl-title mt-1 truncate text-[11px] text-parch">{{ shownName(c) }}</div>
                <div class="truncate text-[10px] text-faint">{{ c.zh ? c.n : '' }}</div>
                <div class="truncate text-[10px] text-faint">{{ c.a }}</div>
              </div>
            </div>
            <div v-if="filteredCards.length > state.cardLimit" class="mt-4 text-center">
              <button class="rounded-sm bg-gold px-4 py-1.5 text-xs font-bold text-ink transition-opacity hover:opacity-85" @click="state.cardLimit += 240">加载更多（还有 {{ filteredCards.length - state.cardLimit }} 张）</button>
            </div>
          </template>
        </template>

        <footer class="mt-8 border-t border-line pt-3 text-[10px] leading-relaxed text-faint">
          <p>数据来源：<a class="text-mute hover:text-gold" href="https://mtg.wiki/page/Secret_Lair" target="_blank" rel="noopener">mtg.wiki</a>（产品结构 / 内容 / 赠卡 / 售价）·
            <a class="text-mute hover:text-gold" href="https://scryfall.com" target="_blank" rel="noopener">Scryfall</a>（卡图 / 画师 / 规则文字 / 二级市场价）·
            <a class="text-mute hover:text-gold" href="https://mtgch.com" target="_blank" rel="noopener">mtgch</a>（官方简中译名与裁决文本）</p>
          <p>卡图为 Scryfall 远程加载，需联网；价格单位 USD。生成时间 <span v-if="D">{{ D.meta.generated_at }}</span>。</p>
        </footer>
      </div>
    </div>

    <!-- 回到顶部 -->
    <button
      v-if="showToTop"
      class="fixed bottom-5 right-5 z-40 flex items-center gap-1 rounded-sm border border-golddim bg-panel px-2.5 py-1.5 text-[11px] text-gold shadow-lg transition-colors hover:bg-panel2"
      title="回到顶部（Home 键）"
      @click="goTop"
    >
      <svg viewBox="0 0 24 24" width="14" height="14"><path d="M12 5l7 7h-4v7H9v-7H5z" fill="currentColor"/></svg>
      顶部
    </button>

    <!-- 卡牌详情弹窗 -->
    <div v-if="cardModalId != null" class="fixed inset-0 z-50 flex items-center justify-center p-4">
      <div class="absolute inset-0 cursor-pointer bg-black/60" @click="closeCard"></div>
      <div class="relative max-h-[85vh] w-[52rem] max-w-full overflow-y-auto rounded-sm border border-line bg-panel shadow-2xl">
        <button class="sticky left-full top-2 mr-2 px-2 text-lg text-mute hover:text-gold" @click="closeCard">✕</button>
        <div v-if="modalCard" class="flex flex-wrap gap-5 px-5 pb-5">
          <img
            class="w-64 max-w-full shrink-0 cursor-zoom-in rounded-sm"
            :src="cardImg(modalCard, 'normal')"
            :alt="modalCard.n"
            @click="openImg(cardImg(modalCard, 'normal'))"
          >
          <div class="min-w-0 flex-1">
            <div class="font-display text-xl font-bold tracking-wide text-parch">{{ modalCard.zh || modalCard.n }}</div>
            <div v-if="modalCard.zh" class="mt-0.5 text-xs text-faint">{{ modalCard.n }}<template v-if="modalCard.pn"> · {{ modalCard.pn }}</template></div>
            <div v-if="modalCard.m" class="mt-2 flex gap-1">
              <span v-for="(s, si) in manaList(modalCard.m)" :key="si" class="mana-sym" :style="manaStyle(s)">{{ s }}</span>
            </div>
            <div class="mt-2 text-xs text-mute">
              {{ cardLang === 'zh' ? (modalCard.zh_t || modalCard.t) : modalCard.t }}
              <span v-if="modalCard.pt" class="text-faint"> {{ modalCard.pt }}</span>
              <span v-if="modalCard.loy" class="text-faint"> 忠诚 {{ modalCard.loy }}</span>
            </div>
            <div class="mt-3 flex gap-1">
              <button
                class="rounded-sm px-2.5 py-1 text-[10px] tracking-widest transition-colors"
                :class="cardLang === 'zh' ? 'bg-gold font-bold text-ink' : 'bg-panel2 text-mute hover:text-parch'"
                @click="cardLang = 'zh'"
              >中文</button>
              <button
                class="rounded-sm px-2.5 py-1 text-[10px] tracking-widest transition-colors"
                :class="cardLang === 'en' ? 'bg-gold font-bold text-ink' : 'bg-panel2 text-mute hover:text-parch'"
                @click="cardLang = 'en'"
              >English</button>
            </div>
            <p class="mt-3 max-w-xl whitespace-pre-line text-xs leading-relaxed text-parch">{{ (cardLang === 'zh' ? (modalCard.zh_o || modalCard.o) : modalCard.o) || '（此卡无规则文字）' }}</p>
            <dl class="mt-4 space-y-1.5 text-xs">
              <div class="flex gap-3"><dt class="w-16 shrink-0 text-faint">画师</dt><dd class="text-mute">{{ modalCard.a || '—' }}</dd></div>
              <div class="flex gap-3"><dt class="w-16 shrink-0 text-faint">编号</dt><dd class="font-num text-mute">{{ modalCard.set }} #{{ modalCard.cn }}<template v-if="modalCard.r"> · {{ RARITY[modalCard.r] || modalCard.r }}</template></dd></div>
              <div class="flex gap-3"><dt class="w-16 shrink-0 text-faint">二级市场</dt><dd class="font-num text-gold">{{ priceLine(modalCard) }}</dd></div>
              <div class="flex gap-3"><dt class="w-16 shrink-0 text-faint">Scryfall</dt><dd><a class="text-mute hover:text-gold" :href="modalCard.sf" target="_blank" rel="noopener">查看该印次 ↗</a></dd></div>
            </dl>
            <div v-if="modalAppears.length" class="mt-4">
              <h4 class="mb-1.5 text-xs font-bold tracking-widest text-mute">出现在 {{ modalAppears.length }} 个 drop</h4>
              <div
                v-for="(x, xi) in modalAppears"
                :key="xi"
                class="cursor-pointer rounded-sm px-2 py-1 text-xs text-mute transition-colors hover:bg-panel2 hover:text-gold"
                @click="closeCard(); goDetail(x.r._i)"
              >{{ x.bonus ? '◆ ' : '' }}{{ x.r.t }} — {{ x.d.name }}</div>
            </div>
          </div>
        </div>
      </div>
    </div>

    <!-- 图片放大 -->
    <div v-if="imgModalSrc" class="fixed inset-0 z-[60] flex cursor-zoom-out items-center justify-center bg-black/85 p-4" @click="closeImg">
      <img :src="imgModalSrc" alt="" class="max-h-full max-w-full rounded-sm">
    </div>
  </div>
</template>
