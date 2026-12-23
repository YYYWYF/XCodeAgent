import { useLayoutEffect, useMemo, useRef, type RefObject } from 'react'

type Props = {
  id: string
  editor: RefObject<HTMLTextAreaElement>
  text: string
  onText: (text: string) => void
}

/** 只给命令、选项和引号内的文本着色，实际解析仍由请求解析器完成。 */
function highlight(text: string) {
  // 大段请求体保留原文，限制每次编辑产生的高亮节点数量。
  if (text.length > 32768) return text
  return text.split(/('(?:\\[\s\S]|[^'\\])*'?|"(?:\\[\s\S]|[^"\\])*"?|(?:^|(?<=\s))(?:curl(?:\.exe)?\b|--?[\w-]+))/i)
    .map((part, index) => index % 2 === 0 ? part :
      <span key={index} className={part.startsWith('-') ? 'curl-flag' : /^curl/i.test(part) ? 'curl-keyword' : 'curl-string'}>{part}</span>)
}

/** 用原生文本框处理输入、选择与撤销，底层高亮和左侧行号跟随滚动。 */
export default function CurlCommandEditor({ id, editor, text, onText }: Props) {
  const overlay = useRef<HTMLDivElement>(null)
  const gutter = useRef<HTMLDivElement>(null)
  const content = useMemo(() => highlight(text), [text])
  const lines = useMemo(() => {
    const count = (text.match(/\n/g)?.length ?? 0) + 1
    return Array.from({ length: count }, (_, i) => i + 1).join('\n')
  }, [text])

  /** 粘贴、清空或滚动时同步两层偏移，行号只跟随纵向滚动。 */
  function syncScroll() {
    const input = editor.current
    if (!input || !overlay.current || !gutter.current) return
    overlay.current.style.transform = 'translate(' + -input.scrollLeft + 'px,' + -input.scrollTop + 'px)'
    gutter.current.style.transform = 'translateY(' + -input.scrollTop + 'px)'
  }
  useLayoutEffect(syncScroll, [text, editor])

  return <div className="curl-editor">
    <div className="curl-gutter" aria-hidden="true"><div ref={gutter}>{lines}</div></div>
    <div className="curl-input">
      <div className="curl-highlight" aria-hidden="true" ref={overlay}>{content}</div>
      <textarea id={id} ref={editor} spellCheck={false} wrap="off" placeholder="在这里粘贴 cURL 命令"
        value={text} onScroll={syncScroll} onChange={event => onText(event.target.value)} />
    </div>
  </div>
}
