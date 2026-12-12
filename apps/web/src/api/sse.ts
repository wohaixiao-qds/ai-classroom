export type TutorEvent =
  | { type: 'delta'; text: string }
  | { type: 'links'; links: { n: number; title: string; url: string }[] }
  | { type: 'done'; message_id: number }
  | { type: 'error'; message: string }

export async function* ask(
  nodeId: number,
  text: string,
  signal?: AbortSignal,
): AsyncGenerator<TutorEvent> {
  const response = await fetch(`/api/nodes/${nodeId}/ask`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ text }),
    signal,
  })
  if (!response.ok || !response.body) {
    let message = `请求失败 (${response.status})`
    try { message = (await response.json()).detail ?? message } catch { /* keep status */ }
    throw new Error(message)
  }
  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  try {
    while (true) {
      const { value, done } = await reader.read()
      buffer += decoder.decode(value, { stream: !done })
      const frames = buffer.split('\n\n')
      buffer = frames.pop() ?? ''
      for (const frame of frames) {
        const type = frame.match(/^event: (.+)$/m)?.[1]
        const data = frame.match(/^data: (.+)$/m)?.[1]
        if (type && data) yield { type, ...JSON.parse(data) } as TutorEvent
      }
      if (done) return
    }
  } finally {
    await reader.cancel().catch(() => undefined)
    reader.releaseLock()
  }
}
