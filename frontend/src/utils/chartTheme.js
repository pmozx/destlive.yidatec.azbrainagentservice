/**
 * 图表配色：canvas 画不出 CSS 变量，只能在渲染时读计算后的颜色。
 *
 * 主题模式（html.dark）与主题色（applyPrimaryColor 改写在 :root 上的内联变量）
 * 都会改变这些值，因此调用方要把结果放进 computed，并把 settingStore 的
 * isDark / primaryColor 作为依赖，切换主题后重新求值即可。
 */
export function readChartTheme() {
  const style = getComputedStyle(document.documentElement)
  const read = (name, fallback) => style.getPropertyValue(name).trim() || fallback

  return {
    primary: read('--el-color-primary', '#8b1e56'),
    primaryLight: read('--el-color-primary-light-3', '#b2346f'),
    primarySoft: read('--el-color-primary-light-7', '#e7c9d8'),
    accent: '#c9a227',
    info: '#4a6fa5',
    neutral: '#8b8391',
    text: read('--app-text-primary', '#211b20'),
    textSecondary: read('--app-text-secondary', '#8b8391'),
    axisLabel: read('--app-text-muted', '#a9a1ad'),
    axisLine: read('--app-border-color', '#efe9ee'),
    surface: read('--app-card-bg', '#ffffff'),
  }
}

/** 统一 tooltip 外观：深色主题下默认白底会突兀，这里跟着卡片底色走 */
export function chartTooltip(theme) {
  return {
    backgroundColor: theme.surface,
    borderColor: theme.axisLine,
    textStyle: { color: theme.text, fontSize: 12 },
    extraCssText: 'border-radius:8px;box-shadow:0 6px 18px rgba(0,0,0,0.12);',
  }
}
