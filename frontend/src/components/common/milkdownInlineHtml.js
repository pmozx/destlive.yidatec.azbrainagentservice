import { remarkStringifyOptionsCtx, config } from '@milkdown/kit/core'
import { $markSchema, $remark } from '@milkdown/kit/utils'

/**
 * Milkdown 默认把原始 HTML 当作文本原子节点原样显示，不渲染标签。
 * 这里只给白名单行内标签补上「解析成 mark → 渲染为真实标签 → 序列化回原 HTML」的能力，
 * 避免有损改写切块里的 MinerU 产物。
 */
const INLINE_TAGS = {
  sup: { mark: 'htmlSup', dom: 'sup' },
  sub: { mark: 'htmlSub', dom: 'sub' },
  u: { mark: 'htmlUnderline', dom: 'u' },
  mark: { mark: 'htmlMark', dom: 'mark' },
}

const OPEN_TAG_RE = /^<([a-zA-Z]+)>$/
const CLOSE_TAG_RE = /^<\/([a-zA-Z]+)>$/

/** 把同一级 children 里配对的 <tag>...</tag> 转成对应的 mdast 节点 */
function pairInlineHtml(children) {
  const result = []
  let i = 0
  while (i < children.length) {
    const child = children[i]
    const open = child.type === 'html' ? OPEN_TAG_RE.exec((child.value ?? '').trim()) : null
    const def = open ? INLINE_TAGS[open[1].toLowerCase()] : null
    if (!def) {
      result.push(child)
      i += 1
      continue
    }

    const tag = open[1].toLowerCase()
    let depth = 1
    let j = i + 1
    for (; j < children.length; j += 1) {
      const candidate = children[j]
      if (candidate.type !== 'html') continue
      const value = (candidate.value ?? '').trim()
      const nestedOpen = OPEN_TAG_RE.exec(value)
      if (nestedOpen && nestedOpen[1].toLowerCase() === tag) {
        depth += 1
        continue
      }
      const close = CLOSE_TAG_RE.exec(value)
      if (close && close[1].toLowerCase() === tag) {
        depth -= 1
        if (depth === 0) break
      }
    }
    // 没有配对的闭合标签：保持原样，交给默认 html 节点处理
    if (j >= children.length) {
      result.push(child)
      i += 1
      continue
    }

    result.push({
      type: def.mark,
      children: pairInlineHtml(children.slice(i + 1, j)),
    })
    i = j + 1
  }
  return result
}

function transformInlineHtml(node) {
  if (!node || !Array.isArray(node.children)) return
  if (node.type !== 'root') {
    node.children = pairInlineHtml(node.children)
  }
  for (const child of node.children) {
    // 已转换出的 mark 节点内部在上面递归处理过，不再重复进入
    if (!child.children || Object.values(INLINE_TAGS).some((d) => d.mark === child.type)) continue
    transformInlineHtml(child)
  }
}

export const remarkInlineHtml = $remark('remarkInlineHtml', () => () => (tree) => {
  transformInlineHtml(tree)
  return tree
})

function htmlTagHandler(tag) {
  return (node, _parent, state, info) => {
    const tracker = state.createTracker(info)
    const exit = state.enter('htmlInline')
    const open = `<${tag}>`
    const close = `</${tag}>`
    let value = tracker.move(open)
    value += tracker.move(
      state.containerPhrasing(node, {
        before: value,
        after: close,
        ...tracker.current(),
      }),
    )
    value += tracker.move(close)
    exit()
    return value
  }
}

const handlers = Object.fromEntries(
  Object.values(INLINE_TAGS).map(({ mark, dom }) => [mark, htmlTagHandler(dom)]),
)

/** remark-stringify 不认识自定义 mdast 类型，这里补上序列化器，保证写回原 HTML 标签 */
export const inlineHtmlSerializer = config((ctx) => {
  ctx.update(remarkStringifyOptionsCtx, (prev) => ({
    ...prev,
    handlers: {
      ...prev.handlers,
      ...handlers,
    },
  }))
})

function createInlineHtmlMark({ mark, dom }) {
  return $markSchema(mark, () => ({
    parseDOM: [{ tag: dom }],
    toDOM: () => [dom, 0],
    parseMarkdown: {
      match: (node) => node.type === mark,
      runner: (state, node, markType) => {
        if (state.hasMark(markType)) {
          state.next(node.children)
          return
        }
        state.openMark(markType)
        state.next(node.children)
        state.closeMark(markType)
      },
    },
    toMarkdown: {
      match: (mark_) => mark_.type.name === mark,
      runner: (state, mark_) => {
        state.withMark(mark_, mark)
      },
    },
  }))
}

export const inlineHtmlMarks = Object.values(INLINE_TAGS).map(createInlineHtmlMark)

export const milkdownInlineHtmlPlugins = [remarkInlineHtml, inlineHtmlSerializer, ...inlineHtmlMarks]
