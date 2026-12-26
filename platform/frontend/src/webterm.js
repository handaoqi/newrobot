import { createApp } from 'vue'
import { createRouter, createWebHistory } from 'vue-router'
import './style.css'
import App from './App.vue'
import WebTerminalPage from './views/WebTerminalPage.vue'

const router = createRouter({
  history: createWebHistory(),
  routes: [{ path: '/webterm/:robotId', name: 'webterm', component: WebTerminalPage }],
})

createApp(App).use(router).mount('#app')
