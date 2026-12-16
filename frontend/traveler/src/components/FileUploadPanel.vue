<script setup lang="ts">
// 文件分片上传面板：浏览器按 2MB 切片，支持断点续传、sha256 秒传与 Range 下载。
// ══════════════════════════════════════════════════════════════════
// 【答辩讲解 · 文件分片与断点续传（前端界面）】
// 这个面板按顺序做四件事：
//   1. 选文件后先算整个文件的 sha256；
//   2. 调初始化接口，可能直接秒传，也可能返回已传/缺失的分片清单；
//   3. 只上传缺失的分片（每片 2MB）；
//   4. 全部传完调合并接口，最后拿到下载地址。
// 后端在 backend/app/api/files.py，这里只负责界面和流程编排。
// ══════════════════════════════════════════════════════════════════
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'

import { api } from '../api/client'
import type { UploadMeta } from '../api/types'

const emit = defineEmits<{ close: [] }>()

const CHUNK_SIZE = 2 * 1024 * 1024
const file = ref<File | null>(null)
const sha256 = ref('')
const meta = ref<UploadMeta | null>(null)
const busy = ref(false)
const hashing = ref(false)
const progress = ref(0)
const message = ref('')
const error = ref('')
const downloadPath = ref('')

const sizeText = computed(() => {
  const size = file.value?.size || 0
  if (size < 1024) return `${size} B`
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`
  return `${(size / 1024 / 1024).toFixed(2)} MB`
})

async function digest(selected: File): Promise<string> {
  if (!globalThis.crypto?.subtle) return ''
  try {
    const buffer = await selected.arrayBuffer()
    const hash = await crypto.subtle.digest('SHA-256', buffer)
    return Array.from(new Uint8Array(hash))
      .map((byte) => byte.toString(16).padStart(2, '0'))
      .join('')
  } catch {
    return ''
  }
}

async function onSelect(event: Event) {
  const input = event.target as HTMLInputElement
  const selected = input.files?.[0] || null
  file.value = selected
  meta.value = null
  sha256.value = ''
  progress.value = 0
  message.value = ''
  error.value = ''
  downloadPath.value = ''
  if (!selected) return
  hashing.value = true
  sha256.value = await digest(selected)
  hashing.value = false
}

// 讲稿：第4页 第1~4点（前端按这四步调用：初始化 → 传分片 → 完成）
async function upload() {
  const selected = file.value
  if (!selected || busy.value) return
  busy.value = true
  error.value = ''
  message.value = ''
  try {
    const init = await api.initUpload({
      filename: selected.name,
      total_size: selected.size,
      chunk_size: CHUNK_SIZE,
      content_type: selected.type || undefined,
      sha256: sha256.value || undefined,
    })
    meta.value = init
    if (init.completed) {
      progress.value = 100
      downloadPath.value = init.download_path || ''
      message.value = init.instant ? '秒传成功，服务端已有相同文件' : '文件已上传完成'
      return
    }
    const missing = init.missing_chunks
    let done = 0
    for (const index of missing) {
      const start = index * init.chunk_size
      const chunk = selected.slice(start, Math.min(start + init.chunk_size, selected.size))
      await api.uploadChunk(init.file_id, index, chunk)
      done += 1
      progress.value = Math.round((done / Math.max(missing.length, 1)) * 100)
    }
    const finished = await api.completeUpload(init.file_id, sha256.value || undefined)
    meta.value = finished
    downloadPath.value = finished.download_path || ''
    progress.value = 100
    message.value = '上传完成，可下载校验'
  } catch (err) {
    error.value = err instanceof Error ? err.message : '上传失败'
    message.value = '重新点击上传会从缺失分片继续'
  } finally {
    busy.value = false
  }
}

async function download() {
  if (!meta.value || busy.value) return
  busy.value = true
  error.value = ''
  try {
    const blob = await api.downloadFile(meta.value.file_id)
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = meta.value.filename
    link.click()
    URL.revokeObjectURL(url)
    message.value = '已开始下载'
  } catch (err) {
    error.value = err instanceof Error ? err.message : '下载失败'
  } finally {
    busy.value = false
  }
}

function onKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape') emit('close')
}

onMounted(() => window.addEventListener('keydown', onKeydown))
onBeforeUnmount(() => window.removeEventListener('keydown', onKeydown))
</script>

<template>
  <div class="fu-mask" @click.self="emit('close')">
    <section class="fu-panel" role="dialog" aria-modal="true" aria-labelledby="fu-title">
      <header class="fu-head">
        <div>
          <h2 id="fu-title">文件上传</h2>
          <p class="fu-sub">分片上传 + 断点续传 + sha256 秒传，下载支持 Range。</p>
        </div>
        <button type="button" class="fu-close" @click="emit('close')">关闭</button>
      </header>

      <div class="fu-body">
        <label class="fu-picker">
          <input type="file" :disabled="busy" @change="onSelect" />
          <span>选择文件（默认按 2MB 分片）</span>
        </label>

        <div v-if="file" class="fu-file">
          <strong>{{ file.name }}</strong>
          <span class="fu-muted">{{ sizeText }}</span>
          <span v-if="hashing" class="fu-muted">计算 sha256…</span>
          <span v-else-if="sha256" class="fu-hash">sha256 {{ sha256.slice(0, 12) }}…</span>
        </div>

        <div v-if="hashing || busy || progress > 0" class="fu-progress">
          <div class="fu-bar" :style="{ width: `${progress}%` }"></div>
          <span>{{ progress }}%</span>
        </div>

        <p v-if="meta" class="fu-meta">
          分片 {{ meta.uploaded_chunks.length }} / {{ meta.total_chunks }}
          <template v-if="meta.missing_chunks.length">，缺失 {{ meta.missing_chunks.length }} 片</template>
          <template v-else>，已齐全</template>
        </p>

        <p v-if="message" class="fu-message">{{ message }}</p>
        <p v-if="error" class="fu-error">{{ error }}</p>

        <div class="fu-actions">
          <button
            type="button"
            class="fu-btn primary"
            :disabled="!file || busy || hashing || (meta?.status === 2)"
            @click="upload"
          >
            {{ busy ? '上传中…' : meta && meta.status !== 2 && meta.uploaded_chunks.length > 0 ? '继续上传' : '开始上传' }}
          </button>
          <button
            v-if="downloadPath || (meta && meta.status === 2)"
            type="button"
            class="fu-btn"
            :disabled="busy"
            @click="download"
          >
            下载文件
          </button>
        </div>

        <p class="fu-tip">
          上传失败后重新选择同一文件，会按 sha256 找回未完成记录，只补缺失分片。
        </p>
      </div>
    </section>
  </div>
</template>

<style scoped>
.fu-mask {
  position: fixed;
  inset: 0;
  z-index: 40;
  display: grid;
  place-items: center;
  padding: 24px;
  background: rgba(15, 23, 42, 0.38);
  backdrop-filter: blur(2px);
}

.fu-panel {
  width: min(560px, 100%);
  background: var(--panel);
  border: 1px solid var(--line);
  border-radius: 18px;
  box-shadow: 0 28px 60px -32px rgba(15, 23, 42, 0.45);
}

.fu-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 20px 22px 14px;
  border-bottom: 1px solid var(--line);
}

.fu-head h2 {
  margin: 0;
  font-size: 16px;
  color: var(--ink);
}

.fu-sub {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--muted);
}

.fu-close {
  flex: none;
  font: inherit;
  font-size: 12.5px;
  color: var(--muted);
  background: none;
  border: 1px solid var(--line-strong);
  border-radius: 8px;
  padding: 4px 10px;
  cursor: pointer;
}

.fu-body {
  padding: 16px 22px 20px;
}

.fu-picker {
  display: flex;
  align-items: center;
  justify-content: center;
  min-height: 86px;
  border: 1px dashed var(--line-strong);
  border-radius: 12px;
  background: var(--panel-alt);
  font-size: 12.5px;
  color: var(--muted);
  cursor: pointer;
}

.fu-picker input {
  position: absolute;
  width: 1px;
  height: 1px;
  opacity: 0;
}

.fu-file {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 8px;
  margin-top: 12px;
  font-size: 12.5px;
}

.fu-muted {
  color: var(--muted);
}

.fu-hash {
  font-size: 11.5px;
  color: var(--accent-strong);
}

.fu-progress {
  position: relative;
  height: 22px;
  margin-top: 12px;
  border-radius: 999px;
  background: var(--accent-soft);
  overflow: hidden;
}

.fu-bar {
  height: 100%;
  background: var(--accent);
  transition: width 0.2s ease;
}

.fu-progress span {
  position: absolute;
  inset: 0;
  display: grid;
  place-items: center;
  font-size: 11px;
  color: var(--ink);
}

.fu-meta,
.fu-message,
.fu-error,
.fu-tip {
  margin: 10px 0 0;
  font-size: 12px;
}

.fu-meta,
.fu-tip {
  color: var(--muted);
}

.fu-message {
  color: var(--accent-strong);
}

.fu-error {
  color: #b42318;
}

.fu-actions {
  display: flex;
  gap: 8px;
  margin-top: 14px;
}

.fu-btn {
  font: inherit;
  font-size: 12.5px;
  padding: 8px 16px;
  border-radius: 9px;
  border: 1px solid var(--line-strong);
  background: transparent;
  color: var(--text);
  cursor: pointer;
}

.fu-btn.primary {
  background: var(--accent);
  border-color: var(--accent);
  color: #fff;
}

.fu-btn:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
</style>
