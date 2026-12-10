/**
 * 最小 PNG 解码器(零依赖)。
 *
 * 只支持本项目实际会遇到的格式:8 位深、非隔行、颜色类型 2(RGB)或 6(RGBA)。
 * 用途是给 oracle 取帧做数值分析(找按钮中心、量矩形、比色),不追求兼容全格式。
 *
 * @module tools/png
 */

import { inflateSync } from 'node:zlib'

const SIGNATURE = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a])

/**
 * 按 Paeth 预测器还原一个字节。
 * @param {number} a - 左邻字节。@param {number} b - 上邻字节。@param {number} c - 左上字节。
 * @returns {number} 预测值。
 */
function paeth(a, b, c) {
  const p = a + b - c
  const pa = Math.abs(p - a)
  const pb = Math.abs(p - b)
  const pc = Math.abs(p - c)
  if (pa <= pb && pa <= pc) return a
  return pb <= pc ? b : c
}

/**
 * 解码一张 PNG。
 * @param {Buffer} buffer - 文件字节。
 * @returns {{width: number, height: number, channels: number, data: Uint8Array}} 像素数据,按行优先排列。
 */
export function decodePng(buffer) {
  if (!buffer.subarray(0, 8).equals(SIGNATURE)) throw new Error('不是 PNG 文件')

  let offset = 8
  let width = 0
  let height = 0
  let colorType = 0
  let bitDepth = 0
  let interlace = 0
  const idat = []

  while (offset < buffer.length) {
    const length = buffer.readUInt32BE(offset)
    const type = buffer.toString('ascii', offset + 4, offset + 8)
    const body = buffer.subarray(offset + 8, offset + 8 + length)
    if (type === 'IHDR') {
      width = body.readUInt32BE(0)
      height = body.readUInt32BE(4)
      bitDepth = body.readUInt8(8)
      colorType = body.readUInt8(9)
      interlace = body.readUInt8(12)
    } else if (type === 'IDAT') idat.push(body)
    else if (type === 'IEND') break
    offset += 12 + length
  }

  if (bitDepth !== 8) throw new Error(`只支持 8 位深,实际 ${bitDepth}`)
  if (interlace !== 0) throw new Error('不支持隔行扫描')
  if (colorType !== 2 && colorType !== 6) throw new Error(`不支持颜色类型 ${colorType}`)

  const channels = colorType === 6 ? 4 : 3
  const raw = inflateSync(Buffer.concat(idat))
  const stride = width * channels
  const data = new Uint8Array(stride * height)

  // 逐行反滤波:每行首字节是滤波类型,后接 stride 个字节
  for (let y = 0; y < height; y += 1) {
    const filter = raw[y * (stride + 1)]
    const src = raw.subarray(y * (stride + 1) + 1, (y + 1) * (stride + 1))
    const dst = data.subarray(y * stride, (y + 1) * stride)
    const prev = y > 0 ? data.subarray((y - 1) * stride, y * stride) : null
    for (let i = 0; i < stride; i += 1) {
      const left = i >= channels ? dst[i - channels] : 0
      const up = prev ? prev[i] : 0
      const upLeft = prev && i >= channels ? prev[i - channels] : 0
      let value = src[i]
      if (filter === 1) value += left
      else if (filter === 2) value += up
      else if (filter === 3) value += (left + up) >> 1
      else if (filter === 4) value += paeth(left, up, upLeft)
      dst[i] = value & 0xff
    }
  }

  return { width, height, channels, data }
}

/**
 * 取某个像素的 RGB。
 * @param {{width: number, channels: number, data: Uint8Array}} image - 已解码图像。
 * @param {number} x - 横坐标。@param {number} y - 纵坐标。
 * @returns {[number, number, number]} RGB 三元组。
 */
export function pixelAt(image, x, y) {
  const base = (y * image.width + x) * image.channels
  return [image.data[base], image.data[base + 1], image.data[base + 2]]
}
