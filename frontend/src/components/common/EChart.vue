<template>
  <div ref="host" class="echart" :style="{ height }" />
</template>

<script setup>
/**
 * echarts 轻封装：负责 init / setOption / resize / dispose
 *
 * 只注册用到的图表与组件（core 按需引入），避免整包 echarts 进构建。
 * option 由调用方以 computed 传入：配色随主题变化时 option 重算，
 * 这里的 watch 会带 notMerge 重新应用，不需要额外侦听主题。
 */
import { BarChart, LineChart, PieChart } from 'echarts/charts'
import { GridComponent, LegendComponent, TooltipComponent } from 'echarts/components'
import * as echarts from 'echarts/core'
import { CanvasRenderer } from 'echarts/renderers'
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'

echarts.use([
  BarChart,
  LineChart,
  PieChart,
  GridComponent,
  LegendComponent,
  TooltipComponent,
  CanvasRenderer,
])

const props = defineProps({
  option: { type: Object, required: true },
  height: { type: String, default: '240px' },
})

const host = ref(null)
let chart = null
let observer = null

onMounted(() => {
  chart = echarts.init(host.value)
  chart.setOption(props.option)
  observer = new ResizeObserver(() => chart?.resize())
  observer.observe(host.value)
})

watch(
  () => props.option,
  (option) => chart?.setOption(option, true),
  { deep: true },
)

onBeforeUnmount(() => {
  observer?.disconnect()
  observer = null
  chart?.dispose()
  chart = null
})
</script>

<style scoped lang="scss">
.echart {
  width: 100%;
}
</style>
