<script setup>
import { onMounted, ref } from 'vue'
import api from '@/js/http/api.js'
import AppPanel from '@/design/AppPanel.vue'
import AppButton from '@/design/AppButton.vue'
import AppSpinner from '@/design/AppSpinner.vue'

const config = ref(null)
const error = ref('')
const loading = ref(false)
const providers = { dashscope: '阿里云百炼', openai: '兼容 API 服务', runpod: 'RunPod', gpt_sovits: 'GPT-SoVITS', cloud: '云端语音', character: '角色专属服务' }
function statusText(service, voice = false) {
  if (service.status === 'configured') return '已配置 · 尚未检测连通性'
  if (service.status === 'disabled') return service.reason === 'not_deployed' ? '尚未接通角色语音 · 可正常文字聊天' : '语音输出已关闭'
  if (service.status === 'missing_key') return voice ? '语音服务缺少密钥' : '缺少此服务的密钥'
  return '配置不完整，请检查后端设置'
}
async function load() {
  loading.value = true
  error.value = ''
  try { config.value = (await api.get('/api/settings/status/')).data }
  catch (err) { error.value = err.response?.data?.detail || '读取配置失败，请重新登录或稍后重试' }
  finally { loading.value = false }
}
onMounted(load)
</script>

<template>
  <main class="max-w-3xl mx-auto w-full px-4 sm:px-6 py-8">
    <header class="mb-6">
      <h1 class="text-2xl font-black">运行设置</h1>
      <p class="text-sm text-text-dim mt-1">查看每位角色正在使用的文字与语音配置。刷新只检查本机设置，不调用付费服务。</p>
    </header>

    <AppPanel>
      <div class="flex items-center justify-between mb-4">
        <h2 class="font-bold">四角色服务</h2>
        <AppButton size="sm" variant="ghost" :loading="loading" @click="load">刷新状态</AppButton>
      </div>
      <p v-if="error" role="alert" class="text-sm text-error">{{ error }}</p>
      <div v-if="loading && !config" class="py-6 flex justify-center">
        <AppSpinner label="读取配置" />
      </div>
      <template v-if="config">
        <p class="text-sm text-text-dim mb-4">“已配置”表示地址与必要密钥已填写；服务是否在线、余额是否充足，以实际聊天结果为准。</p>
        <div class="grid gap-4 sm:grid-cols-2">
          <article v-for="character in config.characters" :key="character.slug" class="min-w-0 rounded-box bg-surface-2 p-4">
            <div class="flex flex-wrap items-center gap-2 mb-3">
              <h3 class="font-bold">{{ character.name }}</h3>
              <span class="text-xs text-text-dim">{{ character.uses_default ? '使用默认服务' : '独立角色模型' }}</span>
            </div>
            <p class="text-sm font-medium">文字 · {{ providers[character.text.provider] || '模型服务' }}</p>
            <p class="text-sm mt-1" :class="character.text.configured ? 'text-text-dim' : 'text-warning'">{{ statusText(character.text) }}</p>
            <p v-if="character.text.model" class="text-xs text-text-dim break-all mt-2">{{ character.text.model }}</p>
            <p v-if="character.text.host" class="text-xs text-text-dim break-all">{{ character.text.host }}</p>
            <div class="border-t border-base-content/10 mt-3 pt-3">
              <p class="text-sm font-medium">语音</p>
              <p class="text-sm text-text-dim mt-1">{{ statusText(character.voice, true) }}</p>
            </div>
          </article>
        </div>
        <dl class="grid grid-cols-2 gap-2 mt-5 text-sm">
          <dt class="text-text-dim">你的角色会话</dt><dd>{{ config.friend_count }}</dd>
          <dt class="text-text-dim">已保存的对话轮数</dt><dd>{{ config.message_count }}</dd>
        </dl>
        <details class="mt-5 border-t border-base-content/10 pt-4">
          <summary class="cursor-pointer text-sm font-medium">其他自建角色的默认服务</summary>
          <p class="text-xs text-text-dim mt-2">启用独立角色模型后，这里的默认密钥状态不会影响上方四位角色。</p>
          <dl class="grid grid-cols-1 sm:grid-cols-2 gap-x-4 gap-y-2 mt-3 text-sm">
            <dt class="text-text-dim">聊天模型</dt><dd class="break-all">{{ config.default_service.text.model }}</dd>
            <dt class="text-text-dim">文字配置</dt><dd>{{ statusText(config.default_service.text) }}</dd>
            <dt class="text-text-dim">语音配置</dt><dd>{{ statusText(config.default_service.voice, true) }}</dd>
          </dl>
        </details>
      </template>
    </AppPanel>

    <AppPanel class="mt-5">
      <h2 class="font-bold mb-3">使用与隐私</h2>
      <ul class="list-disc pl-5 space-y-2 text-sm">
        <li>在首页选择角色即可开始对话。语音尚未接通时，可以继续使用完整的文字聊天与记忆功能。</li>
        <li>关闭百炼网页不会关闭已部署的文字服务。实际聊天会按所用服务的规则计费。</li>
        <li>本项目启动器读取后端的 .env 与角色路由配置；修改后需关闭旧窗口并重新启动。密钥只保存在后端，不会显示在此页面。</li>
        <li>角色原声权重还需要部署语音服务，才能朗读新的中文回复。已有参考录音不等于语音服务已上线。</li>
      </ul>
      <p class="text-sm text-text-dim mt-4">对话及选中的角色资料、记忆会发送到配置的文字服务；开启语音后，回复文字也会发送到语音服务。账号、记录和记忆保存在本机。你可以在聊天窗口的「记忆与记录」里查看、编辑、导出或清空。</p>
    </AppPanel>
  </main>
</template>
