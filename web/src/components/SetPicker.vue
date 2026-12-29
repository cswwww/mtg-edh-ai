<script setup>
import { ref, computed, watch } from 'vue'
import { state, search, setsList, loadSets } from '../store'

const open = computed({
  get: () => state.setPickerOpen,
  set: (v) => { state.setPickerOpen = v },
})

const query = ref('')
// 展开的年份集合;初始化后默认只展开最新年份,搜索时自动全展开
const expandedYears = ref(new Set())

// 打开弹窗时加载系列清单(只拉一次)
watch(open, (v) => { if (v) loadSets() }, { immediate: true })

function yearOf(s) { return (s.released_at || '').slice(0, 4) || '未知' }

// 搜索:中文名、英文名、系列编号(大小写不敏感),编号/名称子串均可
const filtered = computed(() => {
  const ql = query.value.trim().toLowerCase()
  if (!ql) return setsList.value
  return setsList.value.filter((s) =>
    s.code.toLowerCase().includes(ql)
    || s.name_en.toLowerCase().includes(ql)
    || (s.name_zh || '').toLowerCase().includes(ql))
})

// 按发售年份分组,组内保持发售时间倒序
const groups = computed(() => {
  const map = new Map()
  for (const s of filtered.value) {
    const y = yearOf(s)
    if (!map.has(y)) map.set(y, [])
    map.get(y).push(s)
  }
  return [...map.entries()].sort((a, b) => b[0].localeCompare(a[0]))
})

// 清单加载后:默认展开最新年份
watch(setsList, (v) => {
  if (v.length && !expandedYears.value.size && !query.value.trim()) {
    expandedYears.value = new Set([yearOf(v[0])])
  }
}, { immediate: true })

// 输入搜索词自动全展开;清空回到"只展开最新年份"
watch(query, (v) => {
  if (v.trim()) {
    expandedYears.value = new Set(groups.value.map(g => g[0]))
  } else if (groups.value.length) {
    expandedYears.value = new Set([groups.value[0][0]])
  }
})

function toggleYear(y) {
  const cur = new Set(expandedYears.value)
  if (cur.has(y)) cur.delete(y)
  else cur.add(y)
  expandedYears.value = cur
}

function expandAll() { expandedYears.value = new Set(groups.value.map(g => g[0])) }
function collapseAll() { expandedYears.value = new Set() }

const selected = computed(() =>
  state.sets.map((code) =>
    setsList.value.find((s) => s.code === code) || { code, name_zh: '', name_en: '' }))

function selectedInYear(list) {
  return list.filter((s) => state.sets.includes(s.code)).length
}

function toggle(code) {
  const i = state.sets.indexOf(code)
  if (i >= 0) state.sets.splice(i, 1)
  else state.sets.push(code)
  search()
}

function clearAll() {
  state.sets = []
  search()
}

function label(s) { return s.name_zh || s.name_en || s.code }
function hideIcon(e) { e.target.style.display = 'none' }
</script>

<template>
  <div v-if="open" class="fixed inset-0 z-50 flex items-center justify-center p-4">
    <div class="absolute inset-0 cursor-pointer bg-black/60" @click="open = false"></div>
    <div class="relative flex max-h-[85vh] w-[34rem] max-w-full flex-col rounded-sm border border-line bg-panel shadow-2xl">
      <div class="flex items-start justify-between border-b border-line p-4">
        <div>
          <h2 class="font-display text-sm font-bold tracking-widest text-parch">系列筛选</h2>
          <p class="mt-1.5 text-xs text-faint">
            点击系列即选即生效;卡牌印过任一选中系列即命中。按发售年份分组,图标来自 Scryfall。
          </p>
        </div>
        <button class="px-2 text-lg text-mute hover:text-gold" @click="open = false">✕</button>
      </div>

      <!-- 搜索框:中文 / 英文 / 系列编号 -->
      <div class="border-b border-line p-3">
        <input
          v-model="query"
          class="w-full rounded-sm border border-line bg-panel2 px-3 py-2 text-sm text-parch outline-none focus:border-golddim"
          placeholder="搜索系列:中文(拉尼卡)、英文(Ravnica)、编号(MH3)…"
        />
      </div>

      <!-- 已选 -->
      <div v-if="selected.length" class="flex flex-wrap items-center gap-1.5 border-b border-line bg-panel2/50 px-3 py-2">
        <span class="text-[10px] tracking-[0.2em] text-faint">已选</span>
        <button
          v-for="s in selected"
          :key="s.code"
          class="rounded-sm border border-golddim bg-golddim/40 px-2 py-0.5 text-[11px] font-bold text-gold"
          :title="s.code"
          @click="toggle(s.code)"
        >{{ label(s) }} ✕</button>
        <button class="ml-auto px-2 text-[11px] text-faint hover:text-gold" @click="clearAll">清空 ×{{ selected.length }}</button>
      </div>

      <!-- 系列列表:按年份分组,可折叠 -->
      <div class="flex-1 overflow-y-auto p-2">
        <p v-if="!setsList.length" class="p-2 text-xs text-faint">系列清单加载中…</p>
        <p v-else-if="!filtered.length" class="p-2 text-xs text-faint">没有匹配「{{ query }}」的系列</p>
        <template v-else>
          <div v-for="[year, list] in groups" :key="year" class="mb-1">
            <button
              class="flex w-full items-center gap-2 rounded-sm px-1.5 py-1 text-left transition-colors hover:bg-panel2"
              @click="toggleYear(year)"
            >
              <span class="w-3 text-[9px] text-faint">{{ expandedYears.has(year) ? '▼' : '▶' }}</span>
              <span class="font-num text-xs font-bold text-parch">{{ year }}</span>
              <span class="text-[10px] text-faint">{{ list.length }} 个系列</span>
              <span v-if="selectedInYear(list)" class="text-[10px] font-bold text-gold">已选 {{ selectedInYear(list) }}</span>
            </button>
            <div v-if="expandedYears.has(year)" class="grid grid-cols-1 gap-1">
              <button
                v-for="s in list"
                :key="s.code"
                class="flex w-full items-center gap-2.5 rounded-sm border px-2.5 py-1.5 text-left transition-colors"
                :class="state.sets.includes(s.code)
                  ? 'border-golddim bg-golddim/40'
                  : 'border-line bg-panel2 hover:border-golddim'"
                :title="`${s.name_zh ? s.name_zh + ' · ' : ''}${s.name_en} · ${s.code} · ${s.n} 张`"
                @click="toggle(s.code)"
              >
                <img
                  :src="s.icon"
                  :alt="s.code"
                  loading="lazy"
                  class="h-5 w-5 shrink-0 object-contain"
                  style="filter: invert(0.82)"
                  @error="hideIcon"
                />
                <span class="min-w-0 flex-1">
                  <span class="block truncate text-xs font-medium" :class="state.sets.includes(s.code) ? 'text-gold' : 'text-parch'">
                    {{ s.name_zh || s.name_en }}
                  </span>
                  <span class="block truncate text-[10px] text-faint">{{ s.name_en }} · {{ s.code }}</span>
                </span>
                <span class="shrink-0 font-num text-[10px] text-faint">{{ s.n }} 张</span>
              </button>
            </div>
          </div>
        </template>
      </div>

      <div class="flex items-center justify-between border-t border-line px-4 py-2.5">
        <div class="flex items-center gap-2 text-xs text-faint">
          <template v-if="query.trim()">匹配 {{ filtered.length }} 个系列</template>
          <template v-else>共 {{ setsList.length }} 个系列</template>
          <button class="hover:text-gold" @click="expandAll">全部展开</button>
          <span>·</span>
          <button class="hover:text-gold" @click="collapseAll">全部收起</button>
        </div>
        <button
          class="rounded-sm bg-gold px-4 py-1.5 text-xs font-bold text-ink transition-opacity hover:opacity-85"
          @click="open = false"
        >完成</button>
      </div>
    </div>
  </div>
</template>
