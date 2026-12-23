<template>
  <div ref="rootRef" class="milkdown-editor"></div>
</template>

<script setup>
import { Crepe } from '@milkdown/crepe'
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import '@milkdown/crepe/theme/common/style.css'
import '@milkdown/crepe/theme/frame.css'

import { milkdownInlineHtmlPlugins } from './milkdownInlineHtml'

defineOptions({ name: 'MilkdownEditor' })

const props = defineProps({
  /** Markdown 源文本，双向绑定 */
  modelValue: { type: String, default: '' },
  /** 只读预览模式：不显示工具栏/块操作，禁止编辑 */
  readonly: { type: Boolean, default: false },
})
const emit = defineEmits(['update:modelValue'])

/** Crepe 默认文案是英文，这里只覆盖常用项，其余回退默认值 */
const locale = {
  'common.confirm': '确定',
  'placeholder.text': '请输入内容…',
  'format.bold': '加粗',
  'format.italic': '斜体',
  'format.strikethrough': '删除线',
  'format.inlineCode': '行内代码',
  'format.inlineMath': '行内公式',
  'format.link': '链接',
  'block.paragraph': '正文',
  'block.heading1': '一级标题',
  'block.heading2': '二级标题',
  'block.heading3': '三级标题',
  'block.heading4': '四级标题',
  'block.heading5': '五级标题',
  'block.heading6': '六级标题',
  'block.quote': '引用',
  'block.divider': '分隔线',
  'block.bulletList': '无序列表',
  'block.orderedList': '有序列表',
  'block.taskList': '任务列表',
  'block.image': '图片',
  'block.table': '表格',
  'block.codeBlock': '代码块',
  'block.mathBlock': '公式块',
  'slashMenu.textGroup': '文本',
  'slashMenu.listGroup': '列表',
  'slashMenu.advancedGroup': '高级',
  'slashMenu.text': '正文',
  'slashMenu.bulletList': '无序列表',
  'slashMenu.orderedList': '有序列表',
  'slashMenu.taskList': '任务列表',
  'slashMenu.codeBlock': '代码块',
  'slashMenu.math': '公式',
  'blockHandle.add': '插入块',
  'link.placeholder': '粘贴链接…',
  'link.copy': '复制链接',
  'link.edit': '编辑链接',
  'link.remove': '移除链接',
  'image.upload': '上传',
  'image.uploadFile': '上传文件',
  'image.pasteLink': '或粘贴链接',
  'image.caption': '填写图片说明',
  'code.searchLanguage': '搜索语言',
  'code.noResult': '无匹配',
  'code.noLanguage': '纯文本',
  'code.copy': '复制',
  'code.edit': '编辑',
  'code.hide': '隐藏',
  'code.preview': '预览',
  'code.previewLoading': '加载中…',
  'table.addRow': '插入行',
  'table.addColumn': '插入列',
  'table.deleteRow': '删除行',
  'table.deleteColumn': '删除列',
  'table.alignLeft': '左对齐',
  'table.alignCenter': '居中对齐',
  'table.alignRight': '右对齐',
}

const rootRef = ref(null)
let crepe = null
let lastEmitted = props.modelValue

onMounted(async () => {
  crepe = new Crepe({
    root: rootRef.value,
    defaultValue: props.modelValue,
    // 未编辑时原样返回加载的 Markdown，编辑后只重写改动的块，避免保存产生假变更
    preserveSource: true,
    features: props.readonly
      ? {
          [Crepe.Feature.TopBar]: false,
          [Crepe.Feature.Toolbar]: false,
          [Crepe.Feature.BlockEdit]: false,
          [Crepe.Feature.Placeholder]: false,
        }
      : {
          [Crepe.Feature.TopBar]: true,
        },
    locale,
  })
  crepe.setReadonly(props.readonly)
  // 让 <sup>/<sub>/<u>/<mark> 等行内标签真正渲染，并在保存时原样写回 HTML
  crepe.editor.use(milkdownInlineHtmlPlugins)
  crepe.on((listener) => {
    listener.markdownUpdated((_ctx, markdown) => {
      lastEmitted = markdown
      emit('update:modelValue', markdown)
    })
  })
  await crepe.create()
})

watch(
  () => props.modelValue,
  (value) => {
    if (!crepe || value === lastEmitted) return
    lastEmitted = value
    crepe.setMarkdown(value)
  },
)

watch(
  () => props.readonly,
  (value) => {
    crepe?.setReadonly(value)
  },
)

onBeforeUnmount(() => {
  crepe?.destroy()
  crepe = null
})
</script>

<style scoped lang="scss">
.milkdown-editor {
  height: 100%;
  overflow: auto;

  /* Crepe 默认是整页文档版式（ProseMirror 上下 60 左右 120 内边距、大号标题），
     弹窗内两栏场景收紧留白与字号，避免内容被挤成窄条 */
  :deep(.milkdown) {
    --crepe-base-font-size: 14px;
    --crepe-font-default: -apple-system, 'PingFang SC', 'Microsoft YaHei', sans-serif;
    --crepe-font-title: var(--crepe-font-default);
    min-height: 100%;
  }

  :deep(.milkdown .ProseMirror) {
    min-height: 100%;
    padding: 10px 14px;

    h1,
    h2,
    h3,
    h4,
    h5,
    h6 {
      margin-top: 12px;
    }

    h1 {
      font-size: 1.65em;
    }

    h2 {
      font-size: 1.4em;
    }

    h3 {
      font-size: 1.2em;
    }

    h4,
    h5,
    h6 {
      font-size: 1.05em;
    }

    p {
      padding: 2px 0;
      line-height: 1.65;
    }

    blockquote {
      padding-left: 22px;
    }
  }
}
</style>
