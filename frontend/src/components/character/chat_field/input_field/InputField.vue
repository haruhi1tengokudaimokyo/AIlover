<script setup lang="js">

import SendIcon from "@/components/character/icons/SendIcon.vue";
import MicIcon from "@/components/character/icons/MicIcon.vue";
import {computed, defineAsyncComponent, nextTick, onUnmounted, ref, useTemplateRef, watch} from "vue";
import streamApi from "@/js/http/streamApi.js";
import api from '@/js/http/api.js';
import { OrderedAudioPlayer } from '@/js/utils/orderedAudio.js';
import { draftKey, MAX_MESSAGE_LENGTH, readDraft, saveDraft, shouldSendOnEnter } from '@/js/utils/composer.js';
import { useUserStore } from '@/stores/user.js';
const Microphone = defineAsyncComponent(() => import('./Microphone.vue'));
import DebugPanel from '../DebugPanel.vue';
const inputRef = useTemplateRef('input-ref')
const props = defineProps(['friendId', 'voiceAvailable'])
const user = useUserStore()
const draftStorage = { getItem: key => sessionStorage.getItem(key), setItem: (key, text) => sessionStorage.setItem(key, text), removeItem: key => sessionStorage.removeItem(key) }
const storedDraftKey = draftKey(user.id, props.friendId)
const message = ref(readDraft(draftStorage, storedDraftKey))
const emit = defineEmits(['pushBackMessage','addToLastMessage', 'finishMessage', 'retryMessage', 'state'])
const showMic = ref(false)
const sending = ref(false)
const status = ref('')
const failedContent = ref('')
let failedGeneration = null
let composing = false
const debugEnabled = import.meta.env.DEV && import.meta.env.VITE_ROLEPLAY_DEBUG === 'true'
const debugTrace = ref(null)
const debugGeneration = ref(null)
const voiceEnabled = ref(readDraft({ getItem: key => localStorage.getItem(key) }, 'ailover.voice') !== 'false')
const serverVoiceAvailable = ref(null)
const canUseVoice = computed(() => props.voiceAvailable !== false && serverVoiceAvailable.value !== false)
const wantsAudio = computed(() => voiceEnabled.value && canUseVoice.value)
watch(message, text => { saveDraft(draftStorage, storedDraftKey, text); nextTick(resizeInput) }, { flush: 'sync' })
watch(inputRef, resizeInput)
function resizeInput() {
  const el = inputRef.value
  if (!el) return
  el.style.height = 'auto'
  el.style.height = `${Math.min(el.scrollHeight, 140)}px`
}
function handleKeydown(event) {
  if (shouldSendOnEnter(event, composing)) { event.preventDefault(); handleSend() }
}
let controller = null
let processId = 0
let generationId = null
let activeMessageInserted = false
let pendingStop = Promise.resolve()
const playbackState = ref('idle')
let player = null
function getPlayer() {
  if (!player) player = new OrderedAudioPlayer({
    onError: text => { status.value = text; playbackState.value = 'idle'; emit('state', sending.value ? 'thinking' : 'idle') },
    onState: state => {
      playbackState.value = state
      emit('state', state === 'speaking' ? 'speaking' : sending.value ? 'thinking' : 'idle')
    },
  })
  return player
}

onUnmounted(() => {
    close();
});

function focus(){
  inputRef.value?.focus()
}

function close() {
  handleStop()
  showMic.value = false
}

async function handleSend(event, audio_msg, retryGeneration = null) {
  let content
  if (audio_msg) {
    content = audio_msg.trim()
  } else{
    content = message.value.trim()
  }
  if (!content) return
  if (content.length > MAX_MESSAGE_LENGTH) {
    status.value = '消息不能超过2000字';
    return;
  }
  if (sending.value) return
  if (generationId) handleStop()

  status.value = ''
  debugTrace.value = null
  debugGeneration.value = null
  failedContent.value = ''
  failedGeneration = null
  sending.value = true
  activeMessageInserted = false
  const curId = ++processId
  const thisGeneration = crypto.randomUUID()
  generationId = thisGeneration
  let hadError = false
  try {
    await pendingStop
    if (curId !== processId) return
    // A retry, quick topic, or microphone transcript must not erase an edited draft.
    if (!audio_msg && message.value.trim() === content) message.value = ''
    controller = new AbortController()
    emit('state', 'thinking')
    if (wantsAudio.value) getPlayer().start(thisGeneration)
    if (retryGeneration) emit('retryMessage', retryGeneration)
    emit('pushBackMessage', {role:'user' , content: content, id: crypto.randomUUID(), generationId: thisGeneration})
    emit('pushBackMessage', {role:'ai' , content: '', status: 'pending', id: crypto.randomUUID(), generationId: thisGeneration})
    activeMessageInserted = true
    await streamApi('/api/friend/message/chat/', {
      signal: controller.signal,
      body: {
        friend_id: props.friendId,
        message:content,
        audio: wantsAudio.value,
        generation_id: thisGeneration,
      },
      onmessage(data,isDone) {
        if (curId !== processId) return
        if (data.generation_id && data.generation_id !== thisGeneration) return
        if (data.event === 'start' && data.audio_enabled === false) {
          player?.stop()
          if (wantsAudio.value) serverVoiceAvailable.value = false
        }
        if (debugEnabled && data.generation_id) debugGeneration.value = data.generation_id
        if (debugEnabled && data.trace) debugTrace.value = data.trace
        if (debugEnabled && data.metrics) debugTrace.value = { ...debugTrace.value, voice: data.metrics }
        if (data.error || data.warning) status.value = data.error || data.warning
        if (data.error) {
          hadError = true
          failedContent.value = content
          failedGeneration = thisGeneration
          emit('finishMessage', 'failed')
          player?.stop()
          emit('state', 'error')
        }
        if (isDone) {
          player?.finish(thisGeneration)
          if (!hadError) emit('finishMessage', 'done')
        }
        if (data.content) {
          emit('addToLastMessage', data.content)
        }
        if (data.audio) {
          player?.accept(thisGeneration, data.audio_seq, data.audio)
        }
      },
      onerror(err) {
      },
    })

  } catch(err) {
    if (curId === processId && err.name !== 'AbortError') {
      status.value = err.message?.includes('API_KEY') ? '还没有接通对话服务，请到设置查看连接状态。' : err.message || '发送失败，请重试'
      player?.stop()
      failedContent.value = content
      failedGeneration = thisGeneration
      emit('finishMessage', 'failed')
      emit('state', 'error')
    }
  } finally {
    if (curId === processId) {
      sending.value = false
      activeMessageInserted = false
      controller = null
      if (hadError || failedContent.value) emit('state', 'error')
      else if (playbackState.value !== 'speaking') emit('state', 'idle')
    }
  }
}

function handleStop() {
  const wasActive = sending.value || playbackState.value === 'speaking' || showMic.value
  if (sending.value && activeMessageInserted) emit('finishMessage', 'stopped')
  activeMessageInserted = false
  const previousGeneration = generationId
  generationId = null
  ++processId
  controller?.abort()
  controller = null
  sending.value = false
  const stopped = player?.stop()
  if (wasActive) emit('state', 'interrupted')
  if (debugEnabled) debugTrace.value = { ...debugTrace.value, playback_stop: stopped }
  if (previousGeneration) {
    const stopVersion = processId
    const cancellation = (async () => {
      let data
      for (let attempt = 0; attempt < 4; ++attempt) {
        ;({ data } = await api.post('/api/friend/message/chat/cancel/', {
          friend_id: props.friendId, generation_id: previousGeneration,
        }, { timeout: 5000 }))
        if (data.cleanup_complete) break
        await new Promise(resolve => setTimeout(resolve, 100))
      }
      if (debugEnabled && stopVersion === processId) debugTrace.value = { ...debugTrace.value, cancellation: data.metrics }
    })().catch(() => { /* Abort still closes SSE; an active server lease rejects overlap. */ })
    pendingStop = Promise.all([pendingStop, cancellation]).then(() => {})
  }
}

function toggleVoice() {
  if (!canUseVoice.value) return
  voiceEnabled.value = !voiceEnabled.value
  saveDraft({ setItem: (key, text) => localStorage.setItem(key, text) }, 'ailover.voice', String(voiceEnabled.value))
  if (!voiceEnabled.value) player?.stop()
}

// 快捷话题：直接把话题文本作为用户消息发送
function sendQuick(text) {
  if (!text || !text.trim() || sending.value) return
  handleSend(null, text)
}

function retryFailed() { handleSend(null, failedContent.value, failedGeneration) }

function restoreFailed() {
  if (message.value.trim()) return
  message.value = failedContent.value
  nextTick(focus)
}

defineExpose({
  focus,
  close,
  sendQuick,
})
</script>

<template>
  <DebugPanel v-if="debugEnabled && debugTrace" :friendId="friendId" :generationId="debugGeneration" :trace="debugTrace" />
  <div class="composer-toolbar">
    <button type="button" class="btn btn-xs" :disabled="!canUseVoice" :aria-pressed="wantsAudio" @click="toggleVoice">{{ wantsAudio ? '语音开启' : '纯文字' }}</button>
    <span v-if="!canUseVoice" class="voice-unavailable">角色语音未接通</span>
    <button v-if="sending || playbackState === 'speaking'" type="button" class="btn btn-xs" @click="handleStop">停止回复</button>
    <span v-if="sending" class="loading loading-spinner loading-xs text-white" aria-label="正在回复"></span>
  </div>
  <p v-if="status" role="status" class="composer-notice">{{ status }} <template v-if="failedContent && !sending"><button type="button" class="underline ml-1" @click="retryFailed">重试这条消息</button><button v-if="!message.trim()" type="button" class="underline ml-2" @click="restoreFailed">放回输入框</button></template></p>
  <form v-if="!showMic" @submit.prevent="handleSend" class="composer-form">
    <textarea
        ref="input-ref"
        v-model="message"
        class="composer-input"
        rows="1"
        :maxlength="MAX_MESSAGE_LENGTH"
        :placeholder="sending ? '可以先写下一句，等回复结束再发送…' : '把今天的故事，说给我听……'" aria-label="聊天消息" aria-describedby="composer-hint"
        @keydown="handleKeydown" @compositionstart="composing = true" @compositionend="composing = false"
    ></textarea>
    <button type="button" @click="handleSend" aria-label="发送消息" :disabled="sending || !message.trim()" class="absolute right-2 w-8 h-8 flex justify-center items-center cursor-pointer">
      <SendIcon />
    </button>
    <button type="button" aria-label="使用麦克风" @click="showMic = true" class="absolute right-10 w-8 h-8 flex justify-center items-center cursor-pointer">
      <MicIcon/>
    </button>
  </form>
  <div v-if="!showMic" id="composer-hint" class="composer-hint"><span>Enter 发送 · Shift + Enter 换行</span><span v-if="message.length > 1600">{{ message.length }} / {{ MAX_MESSAGE_LENGTH }}</span></div>
  <Microphone v-else @close="showMic=false" @send="handleSend" @stop="handleStop" @state="emit('state', $event)" @error="status = $event; emit('state', 'error')" />
</template>

<style scoped>
.composer-toolbar{display:flex;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:10px;font-size:12px}.composer-form{position:relative;min-height:48px;display:flex;align-items:flex-end}.composer-form button{bottom:8px}.composer-input{width:100%;min-height:48px;max-height:140px;padding:12px 84px 12px 12px;line-height:22px;font-size:14px;resize:none;overflow-y:auto;background:var(--color-surface-2);color:inherit;border:1px solid #a89fb830;border-radius:8px;outline:none}.composer-input:focus{border-color:var(--color-accent)}.composer-hint{display:flex;justify-content:space-between;gap:8px;margin-top:6px;font-size:9px;color:var(--color-text-dim)}.voice-unavailable{font-size:10px;color:var(--color-text-dim)}.composer-notice{font-size:12px;padding:10px;background:var(--color-surface-2);border-radius:8px;margin-bottom:8px}.composer-form button:disabled{opacity:.4;cursor:default}@media(pointer:coarse){.composer-input{font-size:16px}.composer-hint>span:first-child{visibility:hidden}}
</style>
