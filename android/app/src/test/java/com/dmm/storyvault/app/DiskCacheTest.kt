package com.dmm.storyvault.app

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.nio.file.Files

/** DiskCache 的 JVM 单测(纯 java.io,不依赖 Android)。 */
class DiskCacheTest {

    private fun newCache(dir: File, budget: Long): DiskCache = DiskCache(dir, budget)

    private fun writeTemp(content: String): File =
        File.createTempFile("test", ".tmp").apply { writeText(content) }

    @Test
    fun `键是 url 的稳定散列`() {
        assertEquals(DiskCache.keyOf("http://a/lib/generations/x.png"), DiskCache.keyOf("http://a/lib/generations/x.png"))
        assertNotEquals(DiskCache.keyOf("http://a/x.png"), DiskCache.keyOf("http://a/y.png"))
        assertEquals(32, DiskCache.keyOf("any").length)
    }

    @Test
    fun `未启用时 lookup 与 put 都是空操作`() {
        val cache = newCache(Files.createTempDirectory("dsv-test").toFile(), budget = 0)
        assertFalse(cache.enabled)
        assertNull(cache.lookup("http://a/x"))
        assertNull(cache.put("http://a/x", "image/png", 3, writeTemp("abc")))
    }

    @Test
    fun `put 后能 lookup 到并保持字节`() {
        val dir = Files.createTempDirectory("dsv-test").toFile()
        val cache = newCache(dir, budget = 1024 * 1024)
        val stored = cache.put("http://a/lib/generations/g0001/a.png", "image/png", 4, writeTemp("data"))!!
        val (meta, file) = cache.lookup("http://a/lib/generations/g0001/a.png")!!
        assertEquals("image/png", meta.mime)
        assertEquals(4L, meta.bytes)
        assertEquals("data", file.readText())
        assertEquals(stored, file)
    }

    @Test
    fun `数据与元数据不一致时作废`() {
        val dir = Files.createTempDirectory("dsv-test").toFile()
        val cache = newCache(dir, budget = 1024 * 1024)
        cache.put("http://a/x", "image/png", 4, writeTemp("data"))
        // 人为篡改数据文件(模拟崩溃残留)。
        File(dir, "${DiskCache.keyOf("http://a/x")}.data").writeText("tampered!!")
        assertNull(cache.lookup("http://a/x"))
    }

    @Test
    fun `超预算按 lastUse 淘汰最旧`() {
        val dir = Files.createTempDirectory("dsv-test").toFile()
        // 预算只够放两条,放三条后最旧的必须被淘汰。
        val cache = newCache(dir, budget = 30)
        cache.put("http://a/old", "b", 10, writeTemp("0123456789"))
        Thread.sleep(5)
        cache.put("http://a/mid", "b", 10, writeTemp("0123456789"))
        Thread.sleep(5)
        cache.put("http://a/new", "b", 10, writeTemp("0123456789"))
        assertNull(cache.lookup("http://a/old"))
        assertTrue(cache.lookup("http://a/mid") != null)
        assertTrue(cache.lookup("http://a/new") != null)
        assertTrue(cache.usage() <= 30)
    }

    @Test
    fun `clear 后 usage 归零`() {
        val dir = Files.createTempDirectory("dsv-test").toFile()
        val cache = newCache(dir, budget = 1024 * 1024)
        cache.put("http://a/x", "b", 10, writeTemp("0123456789"))
        assertTrue(cache.usage() > 0)
        cache.clear()
        assertEquals(0L, cache.usage())
        assertNull(cache.lookup("http://a/x"))
    }
}
