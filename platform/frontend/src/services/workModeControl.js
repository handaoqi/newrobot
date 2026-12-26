const FAILED_STATES = new Set(['failed', 'rejected', 'cancelled', 'timed_out', 'expired'])

export async function waitForWorkMode({
  initialCommand,
  fetchCommand,
  fetchStatus,
  expectedMode,
  expectedChargeRequested,
  requireServices = false,
  isCurrent = () => true,
  timeoutMs = 300_000,
  intervalMs = 2000,
  sleep = (milliseconds) => new Promise(resolve => window.setTimeout(resolve, milliseconds)),
  now = () => Date.now(),
}) {
  const deadline = now() + timeoutMs
  let command = initialCommand
  while (now() < deadline && isCurrent()) {
    if (FAILED_STATES.has(command?.status)) {
      throw new Error(command.error_message || '设备拒绝或未完成模式切换')
    }
    const latest = await fetchStatus()
    if (!isCurrent()) return null
    const mode = latest?.powerMode
    if (mode?.transition_state === 'error') throw new Error(mode.last_error || '工作模式切换异常')
    const services = Object.values(mode?.services || {})
    const chargeMatches = expectedChargeRequested === undefined || (
      latest?.power?.available && Boolean(latest.power.charging_requested) === expectedChargeRequested
    )
    if (
      command?.status === 'succeeded'
      && (!expectedMode || mode?.mode === expectedMode)
      && mode?.transition_state === 'ready'
      && chargeMatches
      && (!requireServices || (services.length > 0 && services.every(service => service.matches_mode)))
    ) return latest
    await sleep(intervalMs)
    if (!isCurrent()) return null
    if (command?.status !== 'succeeded') command = await fetchCommand(command.id)
  }
  if (!isCurrent()) return null
  throw new Error('设备尚未确认切换完成，请刷新状态核对')
}
