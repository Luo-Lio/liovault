package com.dmm.storyvault.app

import android.content.Context
import org.json.JSONArray
import org.json.JSONObject

/** 一个后端(库主机)的记录。 */
data class Backend(
    val id: String,
    /** 展示名(主机名或手填备注)。 */
    val name: String,
    /** 基地址,形如 http://192.0.2.10:10721(无尾斜杠)。 */
    val base: String,
    /** 库身份短码(mDNS 实例名尾部;手动添加时可为空)。 */
    val shortId: String = "",
) {
    val key: String get() = "$base|$shortId"
}

/**
 * 后端记忆(保存最近使用的后端)+ 缓存预算偏好。
 *
 * SharedPreferences 一份 JSON;数据量小(几台机器),不值得上数据库。
 * 只存主机地址与名字 —— 只读客户端不保存任何凭据(后端也没有凭据)。
 */
class BackendStore(context: Context) {

    private val prefs = context.getSharedPreferences("backends", Context.MODE_PRIVATE)

    /** 已保存的后端(按最近使用在前)。 */
    fun list(): List<Backend> {
        val raw = prefs.getString(KEY_BACKENDS, null) ?: return emptyList()
        return runCatching {
            val array = JSONArray(raw)
            List(array.length()) { index ->
                val item = array.getJSONObject(index)
                Backend(
                    id = item.getString("id"),
                    name = item.getString("name"),
                    base = item.getString("base"),
                    shortId = item.optString("shortId", ""),
                )
            }
        }.getOrDefault(emptyList())
    }

    /** 记住(或把既有后端顶到最前);同一地址(base)就是同一台,按它去重。 */
    fun remember(backend: Backend) {
        val merged = listOf(backend) + list().filter { it.base != backend.base }
        prefs.edit().putString(KEY_BACKENDS, encode(merged.take(MAX_REMEMBERED))).apply()
    }

    /** 忘记一个后端。 */
    fun forget(backend: Backend) {
        prefs.edit().putString(
            KEY_BACKENDS,
            encode(list().filter { it.key != backend.key }),
        ).apply()
    }

    /** 最近使用的后端(列表第一个;没有为 null)。 */
    fun latest(): Backend? = list().firstOrNull()

    /** 缓存预算(字节;选项:关/256M/512M(缺省)/1G/2G)。 */
    fun cacheBudget(): Long = prefs.getLong(KEY_BUDGET, DEFAULT_BUDGET)

    fun setCacheBudget(bytes: Long) {
        prefs.edit().putLong(KEY_BUDGET, bytes).apply()
    }

    private fun encode(backends: List<Backend>): String {
        val array = JSONArray()
        for (backend in backends) {
            array.put(
                JSONObject()
                    .put("id", backend.id)
                    .put("name", backend.name)
                    .put("base", backend.base)
                    .put("shortId", backend.shortId),
            )
        }
        return array.toString()
    }

    companion object {
        private const val KEY_BACKENDS = "backends.json"
        private const val KEY_BUDGET = "cache.budget"
        private const val MAX_REMEMBERED = 8

        /** 默认 512 MB。 */
        const val DEFAULT_BUDGET = 512L * 1024 * 1024

        /** 预算选项(字节;0 = 关闭缓存)。 */
        val BUDGET_OPTIONS = longArrayOf(
            0,
            256L * 1024 * 1024,
            512L * 1024 * 1024,
            1024L * 1024 * 1024,
            2L * 1024 * 1024 * 1024,
        )
    }
}
