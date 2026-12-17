import { useMemo } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import hljs from 'highlight.js/lib/core'
import bash from 'highlight.js/lib/languages/bash'
import css from 'highlight.js/lib/languages/css'
import go from 'highlight.js/lib/languages/go'
import javascript from 'highlight.js/lib/languages/javascript'
import json from 'highlight.js/lib/languages/json'
import python from 'highlight.js/lib/languages/python'
import rust from 'highlight.js/lib/languages/rust'
import sql from 'highlight.js/lib/languages/sql'
import typescript from 'highlight.js/lib/languages/typescript'
import xml from 'highlight.js/lib/languages/xml'

for (const [name, language] of Object.entries({ bash, css, go, javascript, json, python, rust, sql, typescript, xml })) {
  hljs.registerLanguage(name, language)
}

function isJsonContainer(source: string): boolean {
  try {
    const value: unknown = JSON.parse(source)
    return value !== null && typeof value === 'object'
  } catch {
    return false
  }
}

export function Markdown({ children, className = '', onSourceClick }: {
  children: string; className?: string; onSourceClick?: (label: string) => void
}) {
  const source = useMemo(() => children.replace(/\[S(\d+)\]/g, '[资料 S$1](source:S$1)'), [children])
  return <div className={`prose-classroom ${className}`}>
    <ReactMarkdown remarkPlugins={[remarkGfm]} skipHtml urlTransform={(url) =>
      /^(?:https?:\/\/|source:S\d+$)/i.test(url) ? url : ''
    } components={{
      a: ({ href, children: label }) => href?.startsWith('source:')
        ? <button className="source-inline" onClick={() => onSourceClick?.(href.slice(7))}>{label}</button>
        : href ? <a href={href} target="_blank" rel="noopener noreferrer">{label}</a> : <span>{label}</span>,
      img: () => null,
      code: ({ className: languageClass, children: code, ...props }) => {
        const match = /language-(\w+)/.exec(languageClass ?? '')
        if (match) {
          const declaredLanguage = match[1]
          const language = languageClass === 'language-python' && isJsonContainer(String(code))
            ? 'json'
            : hljs.getLanguage(declaredLanguage) ? declaredLanguage : 'plaintext'
          const html = language === 'plaintext'
            ? String(code).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;')
            : hljs.highlight(String(code), { language }).value
          return <code {...props} className={`hljs language-${language}`} dangerouslySetInnerHTML={{ __html: html }} />
        }
        return <code {...props}>{code}</code>
      },
      li: ({ children: content }) => <li><span>{content}</span></li>,
    }}>{source}</ReactMarkdown>
  </div>
}
