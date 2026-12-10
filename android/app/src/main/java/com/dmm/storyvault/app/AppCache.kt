package com.dmm.storyvault.app

import android.content.Context
import java.io.File

/**
 * 磁盘缓存的进程级单例:预算变化时(设置里改)整体换一个实例,
 * 旧目录在下次「清除缓存」或系统清理时回收。
 */
object AppCache {

    @Volatile
    private var instance: DiskCache? = null
    private var instanceBudget: Long = -1

    /** 当前缓存实例(按 [BackendStore] 的预算惰性创建)。 */
    fun current(context: Context): DiskCache {
        val store = BackendStore(context)
        val budget = store.cacheBudget()
        val existing = instance
        if (existing != null && instanceBudget == budget) return existing
        val directory = File(context.cacheDir, "gen-cache")
        synchronized(this) {
            val cached = instance
            if (cached != null && instanceBudget == budget) return cached
            instance = DiskCache(directory, budget)
            instanceBudget = budget
            return instance!!
        }
    }
}
