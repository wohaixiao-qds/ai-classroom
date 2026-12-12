import type { components } from './types.gen'

const base = '/api'

type Schemas = components['schemas']
export type DraftItem = Schemas['DraftItem']
export type Draft = Required<Schemas['Draft']>
export type Message = Schemas['Message']
export type Source = Schemas['Source'] & { text?: string }
type Knowledge = Omit<Schemas['Knowledge'], 'pitfalls' | 'experiences'> & {
  pitfalls: (Required<Omit<Schemas['Pitfall'], 'source_ids'>> & { source_ids: string[] })[]
  experiences: (Required<Omit<Schemas['Experience'], 'source_ids'>> & { source_ids: string[] })[]
}
export type Node = Omit<Schemas['NodeDetail'], 'knowledge' | 'dropped' | 'sources'> & {
  knowledge: Knowledge | null
  dropped: { pitfalls: number; experiences: number } | null
  sources: Source[]
}
export type Course = Omit<Schemas['Course'], 'draft'> & { draft: Draft }
export type CourseSummary = Schemas['CourseSummary']

export async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await fetch(base + path, {
    ...options,
    headers: { 'Content-Type': 'application/json', ...options?.headers },
  })
  if (!response.ok) {
    let message = `请求失败 (${response.status})`
    try { message = (await response.json()).detail ?? message } catch { /* keep status */ }
    throw new Error(message)
  }
  return response.json() as Promise<T>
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
  generate: (id: number, fresh = false) => request<{ status: string }>(
    `/nodes/${id}/generate${fresh ? '?fresh=1' : ''}`, { method: 'POST' },
  ),
  generateAll: (id: number) => request<{ queued: number }>(
    `/courses/${id}/nodes/generate-all`, { method: 'POST' },
  ),
  node: (id: number) => request<Node>(`/nodes/${id}`),
  source: (id: number) => request<Source>(`/sources/${id}`),
}

