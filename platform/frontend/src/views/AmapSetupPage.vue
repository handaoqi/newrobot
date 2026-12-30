<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { ArrowLeft, CheckCircle2, CircleAlert, ExternalLink, KeyRound, Save } from '@lucide/vue'
import { request } from '../services/api.js'

const config = ref(null)
const security = ref(null)
const error = ref('')
const saved = ref(false)
const saving = ref(false)
const draft = reactive({ enabled: false, key: '', security_code: '' })
const canEdit = computed(() => security.value?.can_edit === true)
const origin = window.location.origin
const host = window.location.hostname
const jsReady = computed(() => Boolean(config.value?.amap?.key?.trim()))
const enabled = computed(() => config.value?.amap?.enabled === true)
onMounted(async () => {
  const results = await Promise.allSettled([
    fetch('/scene-map-config.json', { cache: 'no-store' }).then(response => {
      if (!response.ok) throw new Error('地图配置读取失败')
      return response.json()
    }),
    request('/map-services/amap/'),
  ])
  if (results[0].status === 'fulfilled') config.value = results[0].value
  if (results[1].status === 'fulfilled') {
    security.value = results[1].value
    draft.key = results[1].value.key || config.value?.amap?.key || ''
    draft.enabled = results[1].value.enabled === true
  }
  for (const result of results) if (result.status === 'rejected') error.value = result.reason.message
})

async function save() {
  if (saving.value || !canEdit.value) return
  error.value = ''; saved.value = false; saving.value = true
  try {
    const value = await request('/map-services/amap/', { method: 'PUT', body: JSON.stringify(draft) })
    security.value = value
    config.value = { ...(config.value || {}), amap: { enabled: value.enabled, key: value.key } }
    draft.security_code = ''
    saved.value = true
  } catch (failure) { error.value = failure.message }
  finally { saving.value = false }
}
</script>

<template>
  <section class="amap-setup" data-testid="amap-setup">
    <header class="setup-header"><div><h1><KeyRound :size="22" />高德地图接入</h1><p>JavaScript API 2.0</p></div><RouterLink to="/dashboard/robots" class="setup-back"><ArrowLeft :size="17" />机器人</RouterLink></header>
    <div class="setup-status">
      <span><component :is="jsReady ? CheckCircle2 : CircleAlert" :size="16" />JS Key：{{ config ? (jsReady ? '已配置' : '未配置') : '读取中' }}</span>
      <span><component :is="security?.security_code_configured ? CheckCircle2 : CircleAlert" :size="16" />服务端安全码：{{ security ? (security.security_code_configured ? '已配置' : '未配置') : '读取中' }}</span>
      <span>高德引擎：{{ enabled ? '已启用' : '未启用' }}</span>
    </div>
    <p v-if="error" role="alert" class="setup-error">{{ error }}</p>
    <form class="amap-configuration" data-testid="amap-configuration" @submit.prevent="save">
      <div class="configuration-title"><h2>平台配置</h2><label class="amap-enabled"><input v-model="draft.enabled" type="checkbox" role="switch" :disabled="!canEdit || saving" />启用高德</label></div>
      <div class="amap-credential-fields">
        <label>Web端 JS Key<input v-model.trim="draft.key" aria-label="高德 JS Key" type="text" autocomplete="off" spellcheck="false" maxlength="32" :disabled="!canEdit || saving" /></label>
        <label>安全密钥<input v-model.trim="draft.security_code" aria-label="高德安全密钥" type="password" autocomplete="new-password" maxlength="32" :placeholder="security?.security_code_configured ? '已配置，留空保留现有值' : '尚未配置'" :disabled="!canEdit || saving" /></label>
      </div>
      <div class="configuration-actions"><button type="submit" :disabled="!canEdit || saving" title="保存高德配置"><Save :size="16" />{{ saving ? '保存中' : '保存配置' }}</button><span v-if="security && !canEdit">当前账号只读</span><span v-if="saved" role="status">配置已保存</span><a v-if="saved" href="/dashboard/robots">查看地图<ExternalLink :size="14" /></a></div>
    </form>
    <ol class="setup-steps">
      <li><h2>注册开发者账号</h2><p>登录高德开放平台，完成开发者注册与控制台要求的实名认证。</p><a href="https://lbs.amap.com/" target="_blank" rel="noopener noreferrer">高德开放平台<ExternalLink :size="14" /></a></li>
      <li><h2>创建应用和 JS Key</h2><p>在“应用管理 → 我的应用”创建应用，添加 Key。服务平台选择“Web端（JS API）”，保存 JS Key 和对应的安全密钥。</p><a href="https://console.amap.com/dev/key/app" target="_blank" rel="noopener noreferrer">应用与 Key 管理<ExternalLink :size="14" /></a></li>
      <li><h2>配置访问域名</h2><p>按控制台提供的白名单格式，填写平台实际访问的域名或 IP；开发和正式环境分别设置。确认地图、逆地理编码和周边搜索的权限、服务额度及适用条款。</p><dl><dt>当前平台</dt><dd>{{ origin }}</dd><dt>当前主机</dt><dd>{{ host }}</dd></dl></li>
      <li><h2>接入平台</h2><p>登录平台后填写上方配置并保存，在地图的“地图引擎”中选择高德。安全密钥仅保存在服务端，不会回传到页面。</p>
        <details><summary>高级部署配置</summary><div class="setup-table-wrap"><table><thead><tr><th>配置项</th><th>位置</th></tr></thead><tbody>
          <tr><td>Web端 JS Key</td><td><code>scene-map-config.json → amap.key</code></td></tr>
          <tr><td>启用高德</td><td><code>amap.enabled = true</code></td></tr>
          <tr><td>安全代理</td><td><code>amap.serviceHost = /api/amap-service</code></td></tr>
          <tr><td>安全密钥</td><td>服务端私密文件，由 <code>AMAP_SECURITY_JS_CODE_FILE</code> 指定；不写入公开地图配置。</td></tr>
        </tbody></table></div></details>
      </li>
    </ol>
    <footer><a href="https://lbs.amap.com/api/javascript-api-v2/guide/abc/prepare" target="_blank" rel="noopener noreferrer">官方准备与安全配置文档<ExternalLink :size="14" /></a><a href="https://lbs.amap.com/api/javascript-api-v2/guide/services/geocoder" target="_blank" rel="noopener noreferrer">逆地理编码文档<ExternalLink :size="14" /></a></footer>
  </section>
</template>

<style scoped>
.amap-setup { max-width: 960px; margin: 0 auto; color: var(--text, #243a3a); }
.setup-header { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; padding: 12px 0 18px; border-bottom: 1px solid var(--line, #dce1e5); }
h1 { display: flex; align-items: center; gap: 9px; margin: 0; font-size: 22px; }h2 { margin: 0 0 8px; font-size: 16px; }p { margin: 8px 0; font-size: 13px; line-height: 1.8; }
a { display: inline-flex; align-items: center; gap: 6px; color: #137e72; font-size: 13px; text-decoration: none; }a:hover { text-decoration: underline; }.setup-back { flex-shrink: 0; padding: 6px 0; }
.setup-status { display: flex; flex-wrap: wrap; gap: 12px 24px; padding: 16px 0; font-size: 12px; border-bottom: 1px solid var(--line, #dce1e5); }.setup-status span { display: inline-flex; align-items: center; gap: 6px; }
.amap-configuration { padding: 20px 0; border-bottom: 1px solid var(--line, #dce1e5); }.configuration-title { display: flex; align-items: center; justify-content: space-between; gap: 12px; }.configuration-title h2 { margin: 0; }.amap-enabled { display: flex; align-items: center; gap: 7px; font-size: 12px; }.amap-enabled input { width: 16px; height: 16px; margin: 0; accent-color: #168878; }
.amap-credential-fields { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px; margin-top: 16px; }.amap-credential-fields label { font-size: 12px; min-width: 0; }.amap-credential-fields input { display: block; width: 100%; height: 38px; box-sizing: border-box; margin-top: 6px; padding: 7px 9px; border: 1px solid #cbd8d2; border-radius: 4px; background: var(--panel, #fff); color: inherit; font-size: 13px; }
.configuration-actions { display: flex; align-items: center; flex-wrap: wrap; gap: 14px; margin-top: 16px; font-size: 12px; }.configuration-actions button { display: inline-flex; align-items: center; justify-content: center; gap: 7px; min-height: 34px; padding: 6px 12px; border: 1px solid #168878; border-radius: 4px; background: #168878; color: #fff; cursor: pointer; }.configuration-actions button:disabled { opacity: .45; cursor: default; }.configuration-actions [role=status] { color: #137e72; }summary { font-size: 12px; cursor: pointer; }
.setup-steps { margin: 0; padding-left: 24px; }.setup-steps li { padding: 22px 0; border-bottom: 1px solid var(--line, #dce1e5); }.setup-steps li::marker { color: #168878; font-weight: 600; }
dl { display: grid; grid-template-columns: 80px minmax(0, 1fr); gap: 8px 12px; margin: 12px 0 0; font-size: 12px; }dd { margin: 0; overflow-wrap: anywhere; }.setup-table-wrap { overflow-x: auto; }table { width: 100%; border-collapse: collapse; margin-top: 12px; font-size: 12px; }th,td { padding: 10px; text-align: left; border-bottom: 1px solid var(--line, #dce1e5); vertical-align: top; }th { background: #eef5f2; color: #35554e; }th:first-child { width: 100px; }code { overflow-wrap: anywhere; }
footer { display: flex; flex-wrap: wrap; gap: 16px 24px; padding: 22px 0; }.setup-error { color: #b42318; }
@media (max-width: 480px) { h1 { font-size: 19px; }.setup-status { flex-direction: column; gap: 10px; }.setup-steps { padding-left: 19px; }th,td { padding: 8px 4px; }th:first-child { width: 72px; }.amap-credential-fields { grid-template-columns: minmax(0, 1fr); gap: 12px; } }
</style>
