import { expect, test } from '@playwright/test'
import { defaultRuntimeConfig } from '../../src/services/runtimeConfig.js'

const robots = [
  { id: 1, code: 'robot-a', name: '南入口机器狗' },
  { id: 2, code: 'robot-b', name: '北入口机器狗' },
]

const session = {
  id: '2a393b49-0842-481e-85f8-cd714054ec1c', username: 'dogrobot',
  client_ip: '192.0.2.42', client_port: 54321, tty: 'pts/2',
  source_ip: '2001:db8::42', source_port: 12345, client_program: 'MobaXterm', source_kind: 'jump',
  started_at: new Date(Date.now() - 600000).toISOString(), ended_at: null,
  command_capture: 'enabled',
}

const codexModes = '\u001b[?1049h\u001b[?1000h\u001b[?1002h\u001b[?1003h\u001b[?1004h\u001b[?1006h\u001b[?2004h'

async function prepare(context, { unavailable = false, activity = { status: 'available', online_count: 2 } } = {}) {
  await context.addInitScript(() => {
    localStorage.setItem('inspection_token', 'test-platform-token')
    localStorage.setItem('inspection_user', JSON.stringify({ username: 'operator' }))
  })
  await context.route('**/modules.json', route => route.fulfill({ json: defaultRuntimeConfig() }))
  await context.route(url => url.pathname.startsWith('/api/'), route => {
    const path = new URL(route.request().url()).pathname
    if (path === '/api/robots/') return route.fulfill({ json: robots })
    if (path.endsWith('/commands/') && path.includes('/terminal/sessions/')) {
      return route.fulfill({ json: { session, count: 1, page: 1, has_next: false,
        results: [{ id: 'command-1', occurred_at: new Date().toISOString(), text: 'cd /tmp\nprintf "ready"' }],
      } })
    }
    if (path.endsWith('/terminal/sessions/')) {
      return route.fulfill({ json: { ...activity, observed_at: new Date().toISOString(), server_time: new Date().toISOString(),
        count: 1, page: 1, has_next: false, results: [session],
      } })
    }
    if (path.includes('/terminal/')) {
      if (unavailable) return route.fulfill({ status: 400, json: { detail: '该机器狗尚未配置 SSH 隧道' } })
      const robot = robots.find(item => path.includes(`/robots/${item.id}/`))
      return route.fulfill({ json: {
        robot: robot.id, robot_code: robot.code, robot_name: robot.name,
        address: `dogrobot@127.0.0.1:${8999 + robot.id}`, websocket_path: '/webterm-ws/',
      } })
    }
    return route.fulfill({ json: path.includes('/conversations/') ? { tasks: [], turns: [] } : [] })
  })
}

test('selected robot opens an authenticated terminal in a separate tab', async ({ context, page }) => {
  await prepare(context)
  const messages = []
  const sockets = []
  await context.routeWebSocket('**/webterm-ws/', socket => {
    sockets.push(socket)
    socket.onMessage(raw => {
      const message = JSON.parse(String(raw))
      messages.push(message)
      if (message.type === 'auth') {
        socket.send(JSON.stringify({ type: 'ready' }))
        socket.send(Buffer.from('SSH TEST READY\r\n$ '))
      }
    })
  })
  await page.goto('/dashboard/remote-development')
  await page.locator('.robot-field select').selectOption('2')
  const login = page.getByRole('link', { name: '远程登录' })
  await expect(login).toHaveAttribute('href', '/webterm/2')
  const popupPromise = context.waitForEvent('page')
  await login.click()
  const terminal = await popupPromise
  await terminal.waitForLoadState()
  await expect(terminal.getByRole('heading', { name: '北入口机器狗' })).toBeVisible()
  await expect(terminal.getByRole('status')).toHaveText('SSH 会话')
  await expect.poll(() => messages.find(message => message.type === 'auth')).toMatchObject({
    token: 'test-platform-token', robot_id: 2,
  })
  expect(terminal.url()).not.toContain('test-platform-token')
  await terminal.locator('.xterm-helper-textarea').press('Control+c')
  await expect.poll(() => messages.some(message => message.type === 'input' && message.data === '\u0003')).toBe(true)
  const sizeBefore = messages.length
  await terminal.setViewportSize({ width: 900, height: 600 })
  await expect.poll(() => messages.slice(sizeBefore).some(message => message.type === 'resize')).toBe(true)
  await terminal.getByRole('button', { name: '断开连接' }).click()
  await expect(terminal.getByRole('status')).toHaveText('已断开')
  await terminal.getByRole('button', { name: '重新连接' }).click()
  await expect.poll(() => sockets.length).toBe(2)
  await expect(terminal.getByRole('status')).toHaveText('SSH 会话')
})

for (const viewport of [{ width: 1440, height: 900 }, { width: 390, height: 844 }]) {
  test(`terminal fits ${viewport.width}px viewport`, async ({ context, page }) => {
    await prepare(context)
    await context.routeWebSocket('**/webterm-ws/', socket => {
      socket.onMessage(raw => {
        if (JSON.parse(String(raw)).type === 'auth') {
          socket.send(JSON.stringify({ type: 'ready' }))
          socket.send(Buffer.from('dogrobot@127.0.0.1 password:\r\n'))
        }
      })
    })
    await page.setViewportSize(viewport)
    await page.goto('/webterm/1')
    await expect(page.getByRole('status')).toHaveText('SSH 会话')
    await expect(page.locator('.xterm-screen')).toBeVisible()
    const geometry = await page.evaluate(() => {
      const terminal = document.querySelector('.xterm-screen').getBoundingClientRect()
      const header = document.querySelector('.webterm-header').getBoundingClientRect()
      return { right: terminal.right, bottom: terminal.bottom, top: terminal.top, headerBottom: header.bottom, width: innerWidth, height: innerHeight }
    })
    expect(geometry.right).toBeLessThanOrEqual(geometry.width)
    expect(geometry.bottom).toBeLessThanOrEqual(geometry.height)
    expect(geometry.top).toBeGreaterThanOrEqual(geometry.headerBottom)
    await page.screenshot({ path: `test-results/webterm-${viewport.width}.png` })
  })
}

test('missing tunnel shows a usable error state', async ({ context, page }) => {
  await prepare(context, { unavailable: true })
  await page.goto('/webterm/2')
  await expect(page.getByRole('alert')).toHaveText('该机器狗尚未配置 SSH 隧道')
  await expect(page.getByRole('button', { name: '重新连接' })).toBeEnabled()
})

async function connectedTerminal(context, page, options = {}) {
  await prepare(context, options)
  const messages = []
  await context.routeWebSocket('**/webterm-ws/', socket => {
    socket.onMessage(raw => {
      const message = JSON.parse(String(raw))
      messages.push(message)
      if (message.type === 'auth') {
        socket.send(JSON.stringify({ type: 'ready' }))
        if (options.output) socket.send(Buffer.from(options.output))
      }
    })
  })
  await page.goto('/webterm/1')
  await expect(page.getByRole('status')).toHaveText('SSH 会话')
  return messages
}

test('standalone terminal does not load the platform module catalog', async ({ context, page }) => {
  await prepare(context)
  const configRequests = []
  await context.route('**/modules.json', route => {
    configRequests.push(route.request().url())
    return route.fulfill({ json: {
      schema_version: 1, release_version: 'v1.0.0', enabled_modules: ['future-platform-module'],
    } })
  })
  await context.routeWebSocket('**/webterm-ws/', socket => {
    socket.onMessage(raw => {
      if (JSON.parse(String(raw)).type === 'auth') socket.send(JSON.stringify({ type: 'ready' }))
    })
  })

  await page.goto('/webterm/1')

  await expect(page.getByRole('status')).toHaveText('SSH 会话')
  await expect(page.locator('.xterm-screen')).toBeVisible()
  expect(configRequests).toEqual([])
  expect(page.url()).not.toContain('configuration-error')
})

for (const width of [1440, 390]) {
  test(`right scrollbar drags through replayed history at ${width}px`, async ({ context, page }) => {
    await page.setViewportSize({ width, height: 844 })
    await prepare(context)
    const input = []
    let terminalSocket
    await context.routeWebSocket('**/webterm-ws/', socket => {
      terminalSocket = socket
      socket.onMessage(raw => {
        const message = JSON.parse(String(raw))
        if (message.type === 'input') input.push(message.data)
        if (message.type !== 'auth') return
        socket.send(JSON.stringify({ type: 'ready' }))
        const history = Array.from({ length: 300 }, (_, index) => `HISTORY-${index}\r\n`).join('')
        socket.send(Buffer.from(`${history}\u001b[H\u001b[2JLIVE SCREEN\u001b[?1003h\u001b[?1006h`))
      })
    })
    await page.goto('/webterm/1')
    await expect(page.getByRole('status')).toHaveText('SSH 会话')
    const viewport = page.locator('.xterm-viewport')
    await expect.poll(() => viewport.evaluate(element => element.scrollHeight - element.clientHeight)).toBeGreaterThan(1000)
    const geometry = await viewport.evaluate(element => {
      const rect = element.getBoundingClientRect()
      return {
        right: rect.right, top: rect.top, bottom: rect.bottom,
        gutter: element.offsetWidth - element.clientWidth,
        thumb: Math.max(28, element.clientHeight ** 2 / element.scrollHeight),
      }
    })
    expect(geometry.gutter).toBeGreaterThanOrEqual(10)
    const x = geometry.right - geometry.gutter / 2
    await page.mouse.move(x, geometry.bottom - geometry.thumb / 2)
    await page.mouse.down()
    await page.mouse.move(x, geometry.top, { steps: 12 })
    await page.mouse.up()
    await expect.poll(() => viewport.evaluate(element => element.scrollTop)).toBeLessThan(100)
    const screen = await page.locator('.xterm-screen').boundingBox()
    await page.mouse.move(screen.x + 30, screen.y + 30, { steps: 5 })
    await expect.poll(() => viewport.evaluate(element => element.scrollTop)).toBeLessThan(100)
    await expect(page.locator('.xterm-rows')).toContainText('HISTORY-0')
    terminalSocket.send(Buffer.from('\u001b[H\u001b[2KLIVE SCREEN UPDATED'))
    await expect.poll(() => viewport.evaluate(element => element.scrollTop)).toBeLessThan(100)
    await expect(page.locator('.xterm-rows')).toContainText('HISTORY-0')
    await page.screenshot({ path: `test-results/webterm-scrollbar-${width}.png` })
    await page.mouse.move(x, geometry.top + geometry.thumb / 2)
    await page.mouse.down()
    await page.mouse.move(x, geometry.bottom, { steps: 12 })
    await page.mouse.up()
    await expect.poll(() => viewport.evaluate(element => element.scrollHeight - element.clientHeight - element.scrollTop)).toBeLessThan(100)
    expect(input).toEqual([])
    await page.mouse.move(screen.x + 50, screen.y + 30)
    await expect.poll(() => input.join('')).toContain('\u001b[<35;')
  })

  test(`streamed agent output grows scrollback and follows the live screen at ${width}px`, async ({ context, page }) => {
    await page.setViewportSize({ width, height: 844 })
    await prepare(context)
    let terminalSocket
    let rows
    const lines = (start, count) => Array.from({ length: count }, (_, index) => `AGENT-${start + index}\r\n`).join('')
    await context.routeWebSocket('**/webterm-ws/', socket => {
      terminalSocket = socket
      socket.onMessage(raw => {
        const message = JSON.parse(String(raw))
        if (message.type !== 'auth') return
        rows = message.rows
        socket.send(JSON.stringify({ type: 'ready' }))
        socket.send(Buffer.from(`\u001b[?1003h\u001b[?1006h${lines(0, 120)}`))
      })
    })
    await page.goto('/webterm/1')
    await expect(page.getByRole('status')).toHaveText('SSH 会话')
    const viewport = page.locator('.xterm-viewport')
    const bottomGap = () => viewport.evaluate(element => element.scrollHeight - element.clientHeight - element.scrollTop)
    await expect.poll(() => viewport.evaluate(element => element.scrollTop)).toBeGreaterThan(1000)
    await expect.poll(bottomGap).toBeLessThan(20)
    const initialHeight = await viewport.evaluate(element => element.scrollHeight)

    // Inline TUIs reserve rows for their composer and scroll the output region.
    const stream = (start, count) => terminalSocket.send(Buffer.from(`\u001b[1;${rows - 3}r\u001b[${rows - 3};1H${lines(start, count)}\u001b[r`))
    stream(120, 40)
    await expect.poll(() => viewport.evaluate(element => element.scrollHeight)).toBeGreaterThan(initialHeight + 400)
    await expect.poll(bottomGap).toBeLessThan(20)
    await expect(page.locator('.xterm-rows')).toContainText('AGENT-159')

    await viewport.evaluate(element => { element.scrollTop = 0 })
    await expect(page.locator('.xterm-rows')).toContainText('AGENT-0')
    const historyHeight = await viewport.evaluate(element => element.scrollHeight)
    const screen = await page.locator('.xterm-screen').boundingBox()
    await page.mouse.move(screen.x + 30, screen.y + 30)
    stream(160, 40)
    await expect.poll(() => viewport.evaluate(element => element.scrollHeight)).toBeGreaterThan(historyHeight + 400)
    await expect.poll(() => viewport.evaluate(element => element.scrollTop)).toBeLessThan(20)
    await expect(page.locator('.xterm-rows')).toContainText('AGENT-0')

    const geometry = await viewport.evaluate(element => {
      const rect = element.getBoundingClientRect()
      return { x: rect.right - (element.offsetWidth - element.clientWidth) / 2, top: rect.top, bottom: rect.bottom,
        thumb: Math.max(28, element.clientHeight ** 2 / element.scrollHeight) }
    })
    await page.mouse.move(geometry.x, geometry.top + geometry.thumb / 2)
    await page.mouse.down()
    await page.mouse.move(geometry.x, geometry.bottom, { steps: 12 })
    await page.mouse.up()
    await expect.poll(bottomGap).toBeLessThan(20)
    await expect(page.locator('.xterm-rows')).toContainText('AGENT-199')
    await page.screenshot({ path: `test-results/webterm-streaming-${width}.png` })
  })
}

for (const viewport of [{ width: 1440, height: 900 }, { width: 390, height: 844 }]) {
  test(`session details and history fit ${viewport.width}px viewport`, async ({ context, page }) => {
    await page.setViewportSize(viewport)
    await connectedTerminal(context, page)
    const count = page.getByRole('button', { name: '查看登录终端详情' })
    await expect(count).toContainText('登录终端 2')
    await count.click()
    const dialog = page.getByRole('dialog', { name: 'SSH 会话', exact: true })
    await expect(dialog).toBeVisible()
    await expect(dialog.getByText('会话采集未知', { exact: true })).not.toBeVisible()
    await dialog.getByRole('button', { name: /dogrobot.*在线/ }).click()
    await expect(dialog.getByRole('heading', { name: '命令列表' })).toBeVisible()
    await expect(dialog.locator('pre')).toHaveText('cd /tmp\nprintf "ready"')
    await expect(dialog.getByRole('definition').nth(0)).toHaveText('[2001:db8::42]:12345')
    await expect(dialog.getByRole('definition').nth(1)).toHaveText('MobaXterm')
    await expect(dialog.getByRole('definition').nth(2)).toHaveText('192.0.2.42:54321')
    const geometry = await dialog.evaluate(el => {
      const rect = el.getBoundingClientRect()
      return { right: rect.right, bottom: rect.bottom, width: innerWidth, height: innerHeight, overflow: el.scrollWidth > el.clientWidth }
    })
    expect(geometry.right).toBeLessThanOrEqual(geometry.width)
    expect(geometry.bottom).toBeLessThanOrEqual(geometry.height)
    expect(geometry.overflow).toBe(false)
    await page.screenshot({ path: `test-results/webterm-sessions-${viewport.width}.png` })
    if (viewport.width < 640) await dialog.getByRole('button', { name: '返回会话列表' }).click()
    await dialog.getByRole('tab', { name: '最近 7 天' }).click()
    await expect(dialog.getByRole('tab', { name: '最近 7 天' })).toHaveAttribute('aria-selected', 'true')
    await page.keyboard.press('Escape')
    await expect(dialog).not.toBeVisible()
  })
}

for (const width of [1440, 390]) {
  test(`input dialog fits ${width}px viewport`, async ({ context, page }) => {
    await page.setViewportSize({ width, height: 844 })
    const messages = await connectedTerminal(context, page)
    await page.getByRole('button', { name: '输入', exact: true }).click()
    const dialog = page.getByRole('dialog', { name: '输入', exact: true })
    await dialog.getByRole('textbox').fill('printf first')
    await dialog.getByRole('textbox').press('End')
    await dialog.getByRole('textbox').press('Enter')
    await dialog.getByRole('textbox').pressSequentially('printf second')
    await expect(dialog.getByRole('textbox')).toHaveValue('printf first\nprintf second')
    expect(messages.filter(item => item.type === 'input')).toHaveLength(0)
    const geometry = await dialog.evaluate(el => ({ width: innerWidth, right: el.getBoundingClientRect().right, overflow: el.scrollWidth > el.clientWidth }))
    expect(geometry.right).toBeLessThanOrEqual(geometry.width)
    expect(geometry.overflow).toBe(false)
    await page.screenshot({ path: `test-results/webterm-input-${width}.png` })
  })
}

test('unavailable collection never displays a zero session count', async ({ context, page }) => {
  await connectedTerminal(context, page, { activity: { status: 'stale', online_count: null } })
  await expect(page.getByRole('button', { name: '查看登录终端详情' })).toHaveText('登录终端 未知')
  await page.getByRole('button', { name: '查看登录终端详情' }).click()
  await expect(page.getByText('采集数据已过期', { exact: true })).toBeVisible()
})

test('input dialog cancels without sending and preserves raw text on confirmation', async ({ context, page }) => {
  const messages = await connectedTerminal(context, page)
  await page.getByRole('button', { name: '输入', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: '输入', exact: true })
  const content = '中文\n\\n\tprintf test'
  await dialog.getByRole('textbox').fill(content)
  await dialog.getByRole('button', { name: '取消', exact: true }).click()
  expect(messages.filter(item => item.type === 'input')).toHaveLength(0)
  await page.getByRole('button', { name: '输入', exact: true }).click()
  await expect(dialog.getByRole('textbox')).toHaveValue(content)
  await expect(dialog.getByRole('checkbox', { name: '发送后回车' })).not.toBeChecked()
  await dialog.getByRole('button', { name: '发送', exact: true }).click()
  await expect(dialog).not.toBeVisible()
  await expect.poll(() => messages.filter(item => item.type === 'input').map(item => item.data).join('')).toBe(content)
})

test('long unicode input is chunked and optional return is appended once', async ({ context, page }) => {
  const messages = await connectedTerminal(context, page)
  await page.getByRole('button', { name: '输入', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: '输入', exact: true })
  const content = '中文\u{1f600}'.repeat(5000)
  await dialog.getByRole('textbox').fill(content)
  await dialog.getByRole('checkbox', { name: '发送后回车' }).check()
  await dialog.getByRole('button', { name: '发送', exact: true }).click()
  await expect.poll(() => messages.filter(item => item.type === 'input').map(item => item.data).join('')).toBe(`${content}\r`)
  expect(messages.filter(item => item.type === 'input').length).toBeGreaterThan(1)
})

test('paste reads clipboard and failed permission opens manual input', async ({ context, page }) => {
  await context.addInitScript(() => {
    let reads = 0
    Object.defineProperty(navigator, 'clipboard', { value: { readText: async () => {
      if (reads++) throw new Error('denied')
      return 'printf clipboard\n'
    } } })
  })
  const messages = await connectedTerminal(context, page)
  await page.getByRole('button', { name: '粘贴', exact: true }).click()
  await expect.poll(() => messages.filter(item => item.type === 'input').map(item => item.data).join('')).toBe('printf clipboard\r')
  await page.getByRole('button', { name: '粘贴', exact: true }).click()
  await expect(page.getByRole('dialog', { name: '输入', exact: true })).toBeVisible()
  await expect(page.getByRole('alert')).toContainText('无法读取剪贴板')
})

test('disconnect retains a draft and prevents sending', async ({ context, page }) => {
  await context.addInitScript(() => {
    window.clipboardReads = 0
    Object.defineProperty(navigator, 'clipboard', { value: { readText: async () => {
      window.clipboardReads += 1
      return 'disconnected clipboard'
    } } })
  })
  await prepare(context)
  let current
  await context.routeWebSocket('**/webterm-ws/', socket => {
    current = socket
    socket.onMessage(raw => {
      if (JSON.parse(String(raw)).type === 'auth') socket.send(JSON.stringify({ type: 'ready' }))
    })
  })
  await page.goto('/webterm/1')
  await expect(page.getByRole('status')).toHaveText('SSH 会话')
  await page.getByRole('button', { name: '输入', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: '输入', exact: true })
  await dialog.getByRole('textbox').fill('keep draft')
  current.close()
  await expect(dialog.getByRole('button', { name: '发送', exact: true })).toBeDisabled()
  await expect(dialog.getByRole('textbox')).toHaveValue('keep draft')
  await page.keyboard.press('Escape')
  await expect(page.getByRole('button', { name: '粘贴', exact: true })).toBeDisabled()
  await page.locator('.xterm-helper-textarea').press('Control+Shift+v')
  expect(await page.evaluate(() => window.clipboardReads)).toBe(0)
})

test('Codex-style alternate screen and mouse modes preserve Shift selection, copy, and focus', async ({ context, page }) => {
  await prepare(context)
  await context.addInitScript(() => {
    window.copiedTerminalText = null
    Object.defineProperty(navigator, 'clipboard', { value: {
      writeText: async text => { window.copiedTerminalText = text },
    } })
  })
  const messages = []
  await context.routeWebSocket('**/webterm-ws/', socket => {
    socket.onMessage(raw => {
      const message = JSON.parse(String(raw))
      messages.push(message)
      if (message.type === 'auth') {
        socket.send(JSON.stringify({ type: 'ready' }))
        socket.send(Buffer.from(`${codexModes}COPY-\u001b[31mPLAIN\u001b[0m-TEXT\r\n$ `))
      }
    })
  })
  await page.goto('/webterm/1')
  await expect(page.locator('.webterm-hint')).toHaveCount(0)
  await expect(page.getByRole('button', { name: '复制选中内容' })).toHaveAttribute('title', '按住 Shift 选择文本；Shift+Ctrl+C 复制选中纯文本')
  await expect(page.getByRole('button', { name: '粘贴', exact: true })).toHaveAttribute('title', 'Shift+Ctrl+V 粘贴纯文本')
  const row = page.locator('.xterm-rows > div').first()
  await expect(row).toHaveText('COPY-PLAIN-TEXT')
  const box = await row.boundingBox()
  await page.mouse.click(box.x + 1, box.y + box.height / 2)
  await expect.poll(() => messages.filter(item => item.type === 'input').map(item => item.data).join('')).toMatch(/\u001b\[<0;\d+;\d+m$/)
  messages.length = 0
  await page.keyboard.down('Shift')
  await page.mouse.move(box.x + 1, box.y + box.height / 2)
  await page.mouse.down()
  await page.mouse.move(box.x + box.width - 2, box.y + box.height / 2, { steps: 10 })
  await page.mouse.up()
  await page.keyboard.up('Shift')
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2, { steps: 5 })
  await expect(page.locator('.xterm-selection > div')).not.toHaveCount(0)
  const mouseInput = messages.filter(item => item.type === 'input').map(item => item.data).join('')
  await page.getByRole('button', { name: '复制选中内容' }).click()
  await expect.poll(() => page.evaluate(() => window.copiedTerminalText)).toBe('COPY-PLAIN-TEXT')
  await expect(page.locator('.xterm-helper-textarea')).toBeFocused()
  expect(messages.filter(item => item.type === 'input').map(item => item.data).join('')).toBe(mouseInput)
  messages.length = 0
  await page.evaluate(() => { window.copiedTerminalText = null })
  await page.locator('.xterm-helper-textarea').focus()
  await page.keyboard.press('Control+Shift+c')
  await expect.poll(() => page.evaluate(() => window.copiedTerminalText)).toBe('COPY-PLAIN-TEXT')
  expect(messages.filter(item => item.type === 'input')).toHaveLength(0)
  await page.evaluate(() => { window.copiedTerminalText = null })
  await page.keyboard.press('Control+c')
  await expect.poll(() => messages.filter(item => item.type === 'input').map(item => item.data).join('')).toBe('\u0003')
  await expect(page.getByRole('button', { name: '复制选中内容' })).toBeDisabled()
  expect(await page.evaluate(() => window.copiedTerminalText)).toBe(null)
  await page.getByRole('button', { name: '输入', exact: true }).click()
  await page.getByRole('dialog', { name: '输入', exact: true }).getByRole('button', { name: '取消', exact: true }).click()
})

for (const shiftFirst of [false, true]) {
  test(`releasing a copied drag selection keeps its highlight without remote input (shift first: ${shiftFirst})`, async ({ context, page }) => {
    await context.addInitScript(() => {
      window.copiedTerminalText = null
      Object.defineProperty(navigator, 'clipboard', { value: { writeText: async text => { window.copiedTerminalText = text } } })
    })
    const messages = await connectedTerminal(context, page, { output: `${codexModes}DRAG-RELEASE-TEXT\r\n` })
    const row = page.locator('.xterm-rows > div').first()
    await expect(row).toHaveText('DRAG-RELEASE-TEXT')
    await expect.poll(() => messages.some(item => item.type === 'input' && item.data === '\u001b[I')).toBe(true)
    messages.length = 0
    const box = await row.boundingBox()
    await page.keyboard.down('Shift')
    await page.mouse.move(box.x + 1, box.y + box.height / 2)
    await page.mouse.down()
    await page.mouse.move(box.x + box.width - 2, box.y + box.height / 2, { steps: 10 })
    await expect(page.locator('.xterm-selection > div')).not.toHaveCount(0)
    await page.keyboard.down('Control')
    await page.keyboard.press('c')
    await page.keyboard.up('Control')
    await expect.poll(() => page.evaluate(() => window.copiedTerminalText)).toBe('DRAG-RELEASE-TEXT')
    if (shiftFirst) await page.keyboard.up('Shift')
    await page.mouse.up()
    if (!shiftFirst) await page.keyboard.up('Shift')
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2, { steps: 5 })
    await expect(page.locator('.xterm-selection > div')).not.toHaveCount(0)
    await page.getByRole('button', { name: '复制选中内容' }).click()
    expect(messages.filter(item => item.type === 'input')).toEqual([])
    await page.locator('.xterm-helper-textarea').press('Control+c')
    await expect.poll(() => messages.filter(item => item.type === 'input').map(item => item.data).join('')).toBe('\u0003')
    await expect(page.locator('.xterm-selection > div')).toHaveCount(0)
  })
}

test('browser terminal selection copies to the real clipboard with a shortcut or button outside terminal focus', async ({ context, page }) => {
  await context.grantPermissions(['clipboard-read', 'clipboard-write'])
  const messages = await connectedTerminal(context, page, { output: 'CODEX-\u001b[31mPLAIN\u001b[0m-TEXT\r\n' })
  const row = page.locator('.xterm-rows > div').first()
  await expect(row).toHaveText('CODEX-PLAIN-TEXT')
  await expect(page.getByRole('button', { name: '复制选中内容' })).toBeDisabled()
  await page.getByRole('status').evaluate(element => {
    element.tabIndex = -1
    element.focus()
  })
  await row.evaluate(element => {
    const range = document.createRange()
    range.selectNodeContents(element)
    window.getSelection().removeAllRanges()
    window.getSelection().addRange(range)
  })
  expect(await page.evaluate(() => window.getSelection().getRangeAt(0).toString())).toBe('CODEX-PLAIN-TEXT')
  await page.keyboard.press('Control+Shift+c')
  await expect.poll(() => page.evaluate(() => navigator.clipboard.readText())).toBe('CODEX-PLAIN-TEXT')
  await page.evaluate(() => navigator.clipboard.writeText('reset'))
  await page.getByRole('button', { name: '复制选中内容' }).click()
  await expect.poll(() => page.evaluate(() => navigator.clipboard.readText())).toBe('CODEX-PLAIN-TEXT')
  expect(messages.filter(item => item.type === 'input')).toHaveLength(0)
  await row.click({ position: { x: 1, y: 5 } })
  await expect(page.getByRole('button', { name: '复制选中内容' })).toBeDisabled()
  await page.getByRole('heading').first().evaluate(element => {
    const range = document.createRange()
    range.selectNodeContents(element)
    window.getSelection().removeAllRanges()
    window.getSelection().addRange(range)
  })
  await expect(page.getByRole('button', { name: '复制选中内容' })).toBeDisabled()
})

test('paste button preserves Codex focus and bracketed paste', async ({ context, page }) => {
  await context.addInitScript(() => {
    Object.defineProperty(navigator, 'clipboard', { value: { readText: async () => 'first\nsecond' } })
  })
  const messages = await connectedTerminal(context, page, { output: `${codexModes}CODEX READY\r\n` })
  await expect(page.locator('.xterm-rows > div').first()).toHaveText('CODEX READY')
  await expect.poll(() => messages.some(item => item.type === 'input' && item.data === '\u001b[I')).toBe(true)
  messages.length = 0
  await page.getByRole('button', { name: '粘贴', exact: true }).click()
  await expect.poll(() => messages.filter(item => item.type === 'input').map(item => item.data).join('')).toBe('\u001b[200~first\rsecond\u001b[201~')
  await expect(page.locator('.xterm-helper-textarea')).toBeFocused()
})

test('copy shortcut in the input dialog does not copy an older terminal selection', async ({ context, page }) => {
  await context.addInitScript(() => {
    window.copiedTerminalText = null
    Object.defineProperty(navigator, 'clipboard', { value: { writeText: async text => { window.copiedTerminalText = text } } })
  })
  await connectedTerminal(context, page, { output: 'SELECTED\r\n' })
  const row = page.locator('.xterm-rows > div').first()
  await expect(row).toHaveText('SELECTED')
  await row.dblclick({ position: { x: 15, y: 5 } })
  await expect(page.getByRole('button', { name: '复制选中内容' })).toBeEnabled()
  await page.getByRole('button', { name: '输入', exact: true }).click()
  await page.getByRole('dialog', { name: '输入', exact: true }).getByRole('textbox').press('Control+Shift+c')
  expect(await page.evaluate(() => window.copiedTerminalText)).toBe(null)
})

test('Shift-Ctrl-V uses the native clipboard paste event exactly once', async ({ context, page }) => {
  await context.grantPermissions(['clipboard-read', 'clipboard-write'])
  const messages = await connectedTerminal(context, page)
  await page.evaluate(() => navigator.clipboard.writeText('plain\ttext\n'))
  await page.locator('.xterm-helper-textarea').press('Control+Shift+v')
  await expect.poll(() => messages.filter(item => item.type === 'input').map(item => item.data).join('')).toBe('plain\ttext\r')
  await expect(page.getByRole('dialog', { name: '输入', exact: true })).not.toBeVisible()
})

test('missing origin and program stay unknown rather than displaying the tunnel peer as the origin', async ({ context, page }) => {
  await prepare(context)
  await context.routeWebSocket('**/webterm-ws/', socket => {
    socket.onMessage(raw => {
      if (JSON.parse(String(raw)).type === 'auth') socket.send(JSON.stringify({ type: 'ready' }))
    })
  })
  const old = { ...session, source_ip: null, source_port: null, client_program: '', source_kind: '' }
  await context.route('**/terminal/sessions/**', route => route.fulfill({ json: {
    status: 'available', online_count: 1, count: 1, page: 1, has_next: false, results: [old],
  } }))
  await page.goto('/webterm/1')
  await page.getByRole('button', { name: '查看登录终端详情' }).click()
  const dialog = page.getByRole('dialog', { name: 'SSH 会话', exact: true })
  await expect(dialog.getByText('源头 未知', { exact: true })).toBeVisible()
  await expect(dialog.getByText('未知客户端', { exact: true })).toBeVisible()
})

test('keep-alive toggle defaults on and switches off', async ({ context, page }) => {
  await connectedTerminal(context, page)
  const keepalive = page.getByRole('button', { name: '保持连接' })
  await expect(keepalive).toHaveAttribute('aria-pressed', 'true')
  await keepalive.click()
  await expect(keepalive).toHaveAttribute('aria-pressed', 'false')
  await keepalive.click()
  await expect(keepalive).toHaveAttribute('aria-pressed', 'true')
})

test('keep-alive reconnects after an unexpected drop', async ({ context, page }) => {
  await prepare(context)
  const sockets = []
  await context.routeWebSocket('**/webterm-ws/', socket => {
    sockets.push(socket)
    socket.onMessage(raw => {
      if (JSON.parse(String(raw)).type === 'auth') socket.send(JSON.stringify({ type: 'ready' }))
    })
  })
  await page.goto('/webterm/1')
  await expect(page.getByRole('status')).toHaveText('SSH 会话')
  await expect.poll(() => sockets.length).toBe(1)
  sockets[0].close()
  await expect(page.getByRole('status')).toHaveText('SSH 会话')
  await expect.poll(() => sockets.length).toBe(2)
})

test('reconnect and page reload resume the same remote session', async ({ context, page }) => {
  await prepare(context)
  const sessionId = '6375f913536a4cb0bba81ade55249dc8'
  const auth = []
  const sockets = []
  await context.routeWebSocket('**/webterm-ws/', socket => {
    sockets.push(socket)
    socket.onMessage(raw => {
      const message = JSON.parse(String(raw))
      if (message.type === 'auth') {
        auth.push(message)
        socket.send(JSON.stringify({ type: 'ready', session_id: sessionId }))
      }
    })
  })
  await page.goto('/webterm/1')
  await expect(page.getByRole('status')).toHaveText('SSH 会话')
  sockets[0].close()
  await expect.poll(() => auth.length).toBe(2)
  expect(auth[1].session_id).toBe(sessionId)
  await page.reload()
  await expect(page.getByRole('status')).toHaveText('SSH 会话')
  expect(auth.at(-1).session_id).toBe(sessionId)
})

test('keeps retrying after more than three failed connections', async ({ context, page }) => {
  await prepare(context)
  let attempts = 0
  await context.routeWebSocket('**/webterm-ws/', socket => {
    attempts += 1
    socket.onMessage(raw => {
      if (JSON.parse(String(raw)).type !== 'auth') return
      if (attempts <= 4) socket.close()
      else socket.send(JSON.stringify({ type: 'ready' }))
    })
  })
  await page.goto('/webterm/1')
  await expect.poll(() => attempts, { timeout: 25000 }).toBe(5)
  await expect(page.getByRole('status')).toHaveText('SSH 会话')
  expect(attempts).toBe(5)
})

test('an SSH transport failure retries but a normal shell exit does not', async ({ context, page }) => {
  await prepare(context)
  const sockets = []
  await context.routeWebSocket('**/webterm-ws/', socket => {
    sockets.push(socket)
    socket.onMessage(raw => {
      if (JSON.parse(String(raw)).type === 'auth') socket.send(JSON.stringify({ type: 'ready' }))
    })
  })
  await page.goto('/webterm/1')
  await expect(page.getByRole('status')).toHaveText('SSH 会话')
  sockets[0].send(JSON.stringify({ type: 'exit', exit_code: 255 }))
  sockets[0].close()
  await expect.poll(() => sockets.length).toBe(2)
  sockets[1].send(JSON.stringify({ type: 'exit', exit_code: 0 }))
  sockets[1].close()
  await expect(page.getByRole('status')).toHaveText('已断开')
  await page.waitForTimeout(1500)
  expect(sockets).toHaveLength(2)
})
