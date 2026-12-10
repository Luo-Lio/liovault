package com.dmm.storyvault.app

import java.io.File
import java.io.IOException
import java.security.MessageDigest

/**
 * 素材缓存:按「代际内路径」为键的文件级 LRU。
 *
 * 策略:
 * - 只缓存完整响应(200 全量);调用方负责别把 206 切片塞进来;
 * - 键 = URL 路径的 SHA-256 十六进制,旁挂 `<key>.meta`(JSON 一行:
 *   url / mime / bytes / lastUse),数据在 `<key>.data`;
 * - 超预算按 lastUse 最旧逐个淘汰,目录消失自动重建;
 * - 线程安全:所有公开方法都在实例锁内(shouldInterceptRequest 是
 *   WebView 的 IO 线程逐请求调用,串行化足够)。
 *
 * @param directory 缓存目录(建议 Context.cacheDir 下的子目录,
 *   系统可在存储紧张时清理 —— 缓存语义正确)。
 * @property budgetBytes 预算(字节);0 = 关闭缓存(直读直写全部跳过)。
 */
class DiskCache(private val directory: File, private val budgetBytes: Long) {

    /** 一条缓存记录的元数据。 */
    data class Meta(val url: String, val mime: String, val bytes: Long, val lastUse: Long)

    /** 缓存是否启用(预算 > 0)。 */
    val enabled: Boolean get() = budgetBytes > 0

    /** 当前占用(字节;目录不可用时为 0)。 */
    fun usage(): Long = synchronized(this) {
        readAll().sumOf { it.bytes }
    }

    /**
     * 查缓存:命中返回数据流与元数据(并刷新 lastUse),未命中返回 null。
     *
     * @param url 完整 URL(仅作键;不发起网络)。
     * @return 命中的 `(Meta, File)`;数据流由调用方自己开(文件在淘汰前
     *   不会被删 —— 淘汰只发生在 put 内,同一把锁保证)。
     */
    fun lookup(url: String): Pair<Meta, File>? = synchronized(this) {
        if (!enabled) return null
        val key = keyOf(url)
        val meta = readMeta(key) ?: return null
        val data = File(directory, "$key.data")
        if (!data.isFile || data.length() != meta.bytes) {
            // 数据与元数据不一致(崩溃残留):整体作废。
            data.delete()
            File(directory, "$key.meta").delete()
            return null
        }
        val refreshed = meta.copy(lastUse = System.currentTimeMillis())
        writeMeta(key, refreshed)
        refreshed to data
    }

    /**
     * 写入缓存并按预算淘汰;任何磁盘错误吞掉(缓存失败不影响观看)。
     *
     * @param url 完整 URL。
     * @param mime 响应 Content-Type。
     * @param bytes 完整响应体字节数(调用方已把数据落成临时文件)。
     * @param source 已写好的数据文件;成功后移入缓存,失败时保持原样。
     * @return 缓存后的数据文件;未启用或失败时返回 null。
     */
    fun put(url: String, mime: String, bytes: Long, source: File): File? = synchronized(this) {
        if (!enabled || bytes <= 0) return null
        try {
            directory.mkdirs()
            val key = keyOf(url)
            val target = File(directory, "$key.data")
            if (target.exists()) target.delete()
            if (!source.renameTo(target) && !source.copyTo(target, overwrite = true).isFile) {
                return null
            }
            writeMeta(key, Meta(url, mime, target.length(), System.currentTimeMillis()))
            evictIfNeeded()
            target
        } catch (_: IOException) {
            null
        }
    }

    /** 清空缓存(目录整个删掉)。 */
    fun clear() = synchronized(this) {
        directory.deleteRecursively()
    }

    // --- 内部 -----------------------------------------------------------------

    private fun evictIfNeeded() {
        while (true) {
            val all = readAll()
            val total = all.sumOf { it.bytes }
            if (total <= budgetBytes || all.isEmpty()) return
            val victim = all.minByOrNull { it.lastUse } ?: return
            val key = keyOf(victim.url)
            File(directory, "$key.data").delete()
            File(directory, "$key.meta").delete()
        }
    }

    private fun readAll(): List<Meta> {
        val metas = directory.listFiles { file -> file.name.endsWith(".meta") } ?: return emptyList()
        return metas.mapNotNull { file -> file.readText().let(::parseMeta) }
    }

    private fun readMeta(key: String): Meta? {
        val file = File(directory, "$key.meta")
        return if (file.isFile) parseMeta(file.readText()) else null
    }

    private fun writeMeta(key: String, meta: Meta) {
        try {
            File(directory, "$key.meta").writeText(
                "${meta.url}\n${meta.mime}\n${meta.bytes}\n${meta.lastUse}"
            )
        } catch (_: IOException) {
            // 元数据写不进就当作未缓存;数据文件会在下次 lookup 对账时清掉。
        }
    }

    private fun parseMeta(text: String): Meta? {
        val lines = text.split('\n')
        if (lines.size < 4) return null
        val bytes = lines[2].toLongOrNull() ?: return null
        val lastUse = lines[3].toLongOrNull() ?: return null
        return Meta(lines[0], lines[1], bytes, lastUse)
    }

    companion object {
        /** URL → 键(SHA-256 前 32 个十六进制字符;碰撞概率可忽略)。 */
        fun keyOf(url: String): String {
            val digest = MessageDigest.getInstance("SHA-256").digest(url.toByteArray(Charsets.UTF_8))
            return digest.joinToString("") { "%02x".format(it) }.take(32)
        }
    }
}
