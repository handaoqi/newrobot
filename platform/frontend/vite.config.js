import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

function containerModulesPlugin() {
  return {
    name: 'container-modules-config',
    generateBundle(_options, bundle) {
      // public/modules.json is the server build's catalog. A container image
      // gets the smaller catalog shipped beside its offline package instead.
      delete bundle['modules.json']
      this.emitFile({
        type: 'asset',
        fileName: 'modules.json',
        source: fs.readFileSync(path.resolve(process.cwd(), 'modules.json'), 'utf8'),
      })
    },
  }
}

function realsenseLayoutPlugin() {
  const source = new URL('../../docs/yuwang/realsense_5views_layout.json', import.meta.url)
  const fileName = 'layouts/realsense-5views.json'
  return {
    name: 'realsense-layout',
    configureServer(server) {
      server.middlewares.use(`/${fileName}`, (_request, response) => {
        response.setHeader('Content-Type', 'application/json; charset=utf-8')
        response.setHeader('Cache-Control', 'no-store')
        response.end(fs.readFileSync(source, 'utf8'))
      })
    },
    generateBundle() {
      this.emitFile({ type: 'asset', fileName, source: fs.readFileSync(source, 'utf8') })
    },
  }
}

function webtermEntryPlugin() {
  const middleware = (request, _response, next) => {
    const url = new URL(request.url, 'http://localhost')
    if (/^\/webterm\/[^/]+\/?$/.test(url.pathname)) request.url = `/webterm.html${url.search}`
    next()
  }
  return {
    name: 'standalone-webterm-entry',
    configureServer(server) { server.middlewares.use(middleware) },
    configurePreviewServer(server) { server.middlewares.use(middleware) },
  }
}

// https://vitejs.dev/config/
export default defineConfig(({ mode }) => {
  const isContainerBuild = (process.env.VITE_BUILD_TARGET || '').trim() === 'container'
  return {
    plugins: [vue(), realsenseLayoutPlugin(), webtermEntryPlugin(), ...(isContainerBuild ? [containerModulesPlugin()] : [])],
    build: {
      rollupOptions: {
        input: {
          main: fileURLToPath(new URL('./index.html', import.meta.url)),
          webterm: fileURLToPath(new URL('./webterm.html', import.meta.url)),
        },
        ...(isContainerBuild ? {} : {
          output: {
            manualChunks(id) {
              if (id.includes('/node_modules/three/')) return 'scene-three'
              if (id.includes('/node_modules/@mcap/') || id.includes('/node_modules/@foxglove/') || id.includes('/node_modules/fzstd/')) return 'ros-replay'
            },
          },
        }),
      },
    },
    server: {
      host: '0.0.0.0',
      port: 5173,
      proxy: {
        '/map-tiles/': {
          target: process.env.VITE_MAP_TILE_PROXY_TARGET || 'http://39.107.250.69:8088',
          changeOrigin: true,
        },
        '/webterm-ws/': {
          target: 'ws://127.0.0.1:8766',
          ws: true,
        },
        '/realsense/ws': {
          target: 'ws://127.0.0.1:8765',
          ws: true,
        },
        '/api': {
          target: 'http://127.0.0.1:8000',
          changeOrigin: true,
        },
        '/media': {
          target: 'http://127.0.0.1:8000',
          changeOrigin: true,
        },
        '/live': {
          target: 'http://127.0.0.1:8080',
          changeOrigin: true,
        },
        // The embedded 3D scene. Proxying rather than linking to the host's own
        // port is the whole point: the replay console reaches into the frame's
        // document, which only works while it is same-origin with the app. In
        // production nginx serves this path from the mounted bundle; in dev it is
        //   robot/script/robot/foxglove_web_serve.py --port 8094 \
        //     --default-layout docs/yuwang/embedded_scene_layout.json
        '/foxglove': {
          target: 'http://127.0.0.1:8094',
          changeOrigin: true,
          ws: true,
          // The host serves the bundle at its own root; nginx mounts that same
          // directory under /foxglove/ with an alias. Strip the prefix here so dev
          // and production agree on the URL the app embeds.
          rewrite: (urlPath) => urlPath.replace(/^\/foxglove/, '') || '/',
        },
      },
    },
  }
})
