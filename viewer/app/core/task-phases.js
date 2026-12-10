/**
 * 采集阶段的显示映射与「第几阶段」计算。
 *
 * 采集器按固定顺序推进 select、download、export、merge、publish、prune，
 * 进度事件的 phase 取这六个值之一（见 collector/pipeline.py 的 `_notify` 调用）。
 * 页面只拿这里的结果拼文本，不在渲染层再维护一份顺序。
 */

/** 六个阶段的推进顺序；下标 + 1 就是界面显示的阶段序号。 */
export const PHASES = ['select', 'download', 'export', 'merge', 'publish', 'prune']

/** 阶段名到中文标签的映射；未知阶段不在这里，显示时原样返回。 */
export const PHASE_LABELS = {
  select: '挑选范围',
  download: '下载资源',
  export: '导出文件',
  merge: '合并索引',
  publish: '发布版本',
  prune: '清理旧版',
}

/** 不属于采集六阶段的额外任务标签（导入资源包等）。 */
const EXTRA_PHASE_LABELS = {
  import: '导入资源',
}

/**
 * 把阶段名规范成去空白的字符串。
 * @param {unknown} phase - 进度事件里的 phase。
 * @returns {string} 去首尾空白后的阶段名；非字符串与空白返回空串。
 */
export function normalizePhase(phase) {
  return typeof phase === 'string' ? phase.trim() : ''
}

/**
 * 阶段的中文名；未知阶段原样返回，空值返回空串。
 * @param {unknown} phase - 进度事件里的 phase。
 * @returns {string} 中文标签或原始阶段名。
 */
export function phaseLabel(phase) {
  const key = normalizePhase(phase)
  if (!key) return ''
  // 用自有属性判断，避免 toString、constructor 这类原型键被当成已知阶段。
  if (Object.prototype.hasOwnProperty.call(PHASE_LABELS, key)) return PHASE_LABELS[key]
  if (Object.prototype.hasOwnProperty.call(EXTRA_PHASE_LABELS, key)) {
    return EXTRA_PHASE_LABELS[key]
  }
  return key
}

/**
 * 当前阶段在流水线里的序号，从 1 起（select=1 … prune=6）。
 * @param {unknown} phase - 进度事件里的 phase。
 * @returns {number|null} 序号；未知阶段与空值返回 null，调用方不要给它编一个分数。
 */
export function phaseStep(phase) {
  const index = PHASES.indexOf(normalizePhase(phase))
  return index === -1 ? null : index + 1
}

/**
 * 阶段行文本：已知阶段拼成 `导出文件 · 3/6`；未知阶段只给原名，空值给空串。
 * @param {unknown} phase - 进度事件里的 phase。
 * @returns {string} 任务条目里显示的阶段文本。
 * 时间 O(PHASES.length)，空间 O(输出长度)。
 */
export function phaseText(phase) {
  const label = phaseLabel(phase)
  if (!label) return ''
  const step = phaseStep(phase)
  if (step === null) return label
  return label + ' · ' + step + '/' + PHASES.length
}
