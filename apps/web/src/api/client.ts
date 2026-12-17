import type { components } from './types.gen'

const base = '/api'
const GET_TIMEOUT_MS = 15_000

type Schemas = components['schemas']
export type DraftItem = Schemas['DraftItem']
export type Draft = Required<Schemas['Draft']>
export type Message = Schemas['Message']
export type Source = Schemas['Source'] & { text?: string }
export type Knowledge = { [K in keyof Schemas['Knowledge']]-?: Required<NonNullable<Schemas['Knowledge'][K]>[number]>[] }
export type Node = Omit<Schemas['NodeDetail'], 'knowledge' | 'dropped' | 'sources'> & {
  knowledge: Knowledge | null
  dropped: { concepts?: number; practices?: number; pitfalls?: number; experiences?: number } | null
  sources: Source[]
}
export type Course = Omit<Schemas['Course'], 'draft'> & { draft: Draft }
export type CourseSummary = Schemas['CourseSummary']

export class ApiHttpError extends Error {
  constructor(readonly status: number, message: string) {
    super(message)
    this.name = 'ApiHttpError'
  }
}

export class ApiConnectionError extends Error {
  constructor(message: string) {
    super(message)
    this.name = 'ApiConnectionError'
  }
}

export function apiErrorMessage(cause: unknown, fallback: string): string {
  if (cause instanceof ApiHttpError) return `服务器返回 HTTP ${cause.status}：${cause.message}`
  if (cause instanceof ApiConnectionError) return `连接失败：${cause.message}`
  if (cause instanceof Error) return `请求失败：${cause.message}`
  return `请求失败：${fallback}`
}

export async function request<T>(path: string, options?: RequestInit): Promise<T> {
  let response: Response
  const isGet = (options?.method ?? 'GET').toUpperCase() === 'GET'
  const controller = isGet ? new AbortController() : undefined
  const callerSignal = options?.signal
  const forwardAbort = () => controller?.abort(callerSignal?.reason)
  let timedOut = false
  if (controller && callerSignal) {
    if (callerSignal.aborted) forwardAbort()
    else callerSignal.addEventListener('abort', forwardAbort, { once: true })
  }
  const timeout = controller ? globalThis.setTimeout(() => {
    timedOut = true
    controller.abort()
  }, GET_TIMEOUT_MS) : undefined
  try {
    response = await fetch(base + path, {
      ...options,
      ...(controller ? { signal: controller.signal } : {}),
      headers: { 'Content-Type': 'application/json', ...options?.headers },
    })
    if (!response.ok) {
      let message = `请求失败 (${response.status})`
      try {
        message = (await response.json()).detail ?? message
      } catch (cause) {
        if (timedOut || callerSignal?.aborted) throw cause
      }
      throw new ApiHttpError(response.status, message)
    }
    return await response.json() as T
  } catch (cause) {
    if (cause instanceof ApiHttpError) throw cause
    if (timedOut) throw new ApiConnectionError('请求超时，请稍后重试')
    throw new ApiConnectionError(cause instanceof Error ? cause.message : '网络请求失败')
  } finally {
    if (timeout !== undefined) globalThis.clearTimeout(timeout)
    callerSignal?.removeEventListener('abort', forwardAbort)
  }
}

export const api = {
  health: () => request<Schemas['Health']>('/health'),
  courses: () => request<CourseSummary[]>('/courses'),
  course: (id: number) => request<Course>(`/courses/${id}`),
  newCourse: () => request<Course>('/courses', { method: 'POST' }),
  messages: (courseId: number, nodeId?: number) => request<Message[]>(
    nodeId ? `/nodes/${nodeId}/messages` : `/courses/${courseId}/messages`,
  ),
  chat: (id: number, text: string) => request<{
    reply: string; asked: boolean; ask_count: number; ready: boolean; draft: Draft
  }>(`/courses/${id}/chat`, { method: 'POST', body: JSON.stringify({ text }) }),
  route: (id: number) => request<Schemas['RouteResult']>(`/courses/${id}/route`, { method: 'POST' }),
  revise: (id: number, text: string) => request(`/courses/${id}/route/revise`, {
    method: 'POST', body: JSON.stringify({ text }),
  }),
  generate: (id: number, fresh = false, refreshSources = false, sourceUrl?: string) => request<{ status: string }>(
    `/nodes/${id}/generate${fresh ? '?fresh=1' : refreshSources ? '?refresh_sources=1' : ''}`,
    sourceUrl?.trim()
      ? { method: 'POST', body: JSON.stringify({ source_url: sourceUrl.trim() }) }
      : { method: 'POST' },
  ),
  generateAll: (id: number) => request<{ queued: number }>(
    `/courses/${id}/nodes/generate-all`, { method: 'POST' },
  ),
  node: (id: number) => request<Node>(`/nodes/${id}`),
  source: (id: number) => request<Source>(`/sources/${id}`),
}

