package com.dmm.storyvault.app

import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.net.wifi.WifiManager
import android.os.Bundle
import android.view.Gravity
import android.view.View
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import java.util.UUID

/**
 * 连接页:已保存的后端 + mDNS 发现列表 + 手动地址;
 * 缓存设置也在这一页。
 *
 * 界面全部代码搭建(工程零第三方依赖,不用 XML 布局)。
 */
class MainActivity : Activity() {

    private lateinit var store: BackendStore
    private lateinit var nsd: NsdFinder
    private lateinit var listContainer: LinearLayout
    private lateinit var cacheUsageText: TextView

    /** mDNS 组播锁:不少机型不持有就收不到发现包。 */
    private var multicastLock: WifiManager.MulticastLock? = null

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        store = BackendStore(this)
        nsd = NsdFinder(this)

        setContentView(buildContentView())
        takeMulticastLock()
        nsd.start { found -> runOnUiThread { renderBackends(found) } }
    }

    override fun onDestroy() {
        nsd.stop()
        multicastLock?.release()
        super.onDestroy()
    }

    // --- 界面 -------------------------------------------------------------------

    private fun buildContentView(): View {
        val padding = (resources.displayMetrics.density * 16).toInt()

        val title = TextView(this).apply {
            text = "LioVault · 只读客户端"
            textSize = 20f
            setPadding(padding, padding, padding, padding / 2)
        }
        val subtitle = TextView(this).apply {
            text = "连接同一局域网内的库主机;观看与素材只读,管理仍在本机进行"
            textSize = 13f
            setPadding(padding, 0, padding, padding)
        }

        listContainer = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(padding, 0, padding, 0)
        }

        val manualButton = Button(this).apply {
            text = "手动添加地址"
            setOnClickListener { showManualDialog() }
        }

        cacheUsageText = TextView(this).apply {
            setPadding(padding, padding, padding, padding / 2)
            textSize = 13f
        }

        val cacheSettingsButton = Button(this).apply {
            text = "缓存设置"
            setOnClickListener { showCacheDialog() }
        }

        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            addView(title)
            addView(subtitle)
            addView(ScrollView(this).apply {
                addView(listContainer)
            }, LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f,
            ))
            addView(manualButton, LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT,
            ))
            addView(cacheUsageText)
            addView(cacheSettingsButton, LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT,
            ))
        }
        return root
    }

    /** 渲染后端列表:已保存的(可直接连/长按忘记)+ mDNS 发现的(点一下保存并连)。 */
    private fun renderBackends(discovered: List<NsdFinder.Found>) {
        listContainer.removeAllViews()
        val padding = (resources.displayMetrics.density * 12).toInt()

        fun sectionLabel(text: String) {
            listContainer.addView(TextView(this).apply {
                this.text = text
                textSize = 12f
                setPadding(0, padding, 0, padding / 2)
            })
        }

        val saved = store.list()
        sectionLabel("最近使用")
        if (saved.isEmpty()) {
            listContainer.addView(TextView(this).apply {
                text = "还没有保存的后端;发现列表里点一个,或手动添加地址。"
                textSize = 13f
                setPadding(0, 0, 0, padding)
            })
        }
        for (backend in saved) {
            listContainer.addView(backendRow(backend, forgettable = true, padding))
        }

        // 已保存的(按地址去重,手动添加的没有 shortId 也算同一台)不再重复出现在发现区。
        val knownBases = saved.map { it.base }.toSet()
        val fresh = discovered.filter { it.base !in knownBases }
        if (fresh.isNotEmpty()) {
            sectionLabel("局域网发现")
            for (found in fresh) {
                listContainer.addView(
                    backendRow(
                        Backend(UUID.randomUUID().toString(), found.name, found.base, shortIdOf(found.name)),
                        forgettable = false,
                        padding,
                    ),
                )
            }
        }

        renderCacheUsage()
    }

    /** 服务名 ``dsv-主机名-短码._dsv._tcp.local.`` → 库短码(标签段最后一段)。 */
    private fun shortIdOf(serviceName: String): String =
        serviceName.substringBefore("._dsv").substringAfterLast("-")

    private fun backendRow(backend: Backend, forgettable: Boolean, padding: Int): View {
        val row = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(padding, padding / 2, padding, padding / 2)
            gravity = Gravity.CENTER_VERTICAL
        }
        row.addView(TextView(this).apply {
            text = backend.name
            textSize = 15f
        })
        row.addView(TextView(this).apply {
            text = backend.base
            textSize = 12f
        })
        row.setOnClickListener { connect(backend) }
        if (forgettable) {
            row.setOnLongClickListener {
                store.forget(backend)
                renderBackends(emptyList())
                true
            }
        }
        return row
    }

    private fun renderCacheUsage() {
        val cache = AppCache.current(this)
        val usage = if (cache.enabled) formatBytes(cache.usage()) else "已关闭"
        val budget = if (cache.enabled) formatBytes(cache.budgetBytes) else ""
        cacheUsageText.text = "缓存:$usage${if (budget.isNotEmpty()) " / $budget" else ""}"
    }

    // --- 动作 -------------------------------------------------------------------

    private fun connect(backend: Backend) {
        store.remember(backend)
        startActivity(
            Intent(this, ViewerActivity::class.java).apply {
                putExtra(ViewerActivity.EXTRA_BASE, backend.base)
                putExtra(ViewerActivity.EXTRA_NAME, backend.name)
            },
        )
    }

    private fun showManualDialog() {
        val input = EditText(this).apply {
            hint = "http://192.0.2.10:10721"
            setSingleLine()
        }
        AlertDialog.Builder(this)
            .setTitle("手动添加地址")
            .setMessage("输入库主机的局域网地址(托盘二维码或主机设置页可查)")
            .setView(input)
            .setPositiveButton("连接") { _, _ ->
                val base = input.text.toString().trim().trimEnd('/')
                if (!Regex("^https?://[^/]+").matches(base)) {
                    Toast.makeText(this, "地址格式不对", Toast.LENGTH_SHORT).show()
                    return@setPositiveButton
                }
                connect(Backend(UUID.randomUUID().toString(), base.removePrefix("http://"), base))
            }
            .setNegativeButton("取消", null)
            .show()
    }

    private fun showCacheDialog() {
        val options = BackendStore.BUDGET_OPTIONS
        val labels = options.map { bytes ->
            if (bytes == 0L) "关闭缓存" else formatBytes(bytes)
        }.toTypedArray()
        val current = options.indexOfFirst { it == store.cacheBudget() }.let {
            if (it >= 0) it else 2
        }
        AlertDialog.Builder(this)
            .setTitle("资源缓存")
            .setSingleChoiceItems(labels, current) { dialog, which ->
                store.setCacheBudget(options[which])
                AppCache.current(this).clear()
                renderCacheUsage()
                dialog.dismiss()
            }
            .setNeutralButton("清除缓存") { _, _ ->
                AppCache.current(this).clear()
                renderCacheUsage()
                Toast.makeText(this, "缓存已清除", Toast.LENGTH_SHORT).show()
            }
            .setNegativeButton("取消", null)
            .show()
    }

    private fun takeMulticastLock() {
        val wifi = applicationContext.getSystemService(Context.WIFI_SERVICE) as? WifiManager
        multicastLock = wifi?.createMulticastLock("dsv-nsd")?.apply { setReferenceCounted(false); acquire() }
    }

    companion object {
        fun formatBytes(bytes: Long): String = when {
            bytes >= 1024L * 1024 * 1024 -> "%.1f GB".format(bytes / 1024f / 1024 / 1024)
            bytes >= 1024L * 1024 -> "%.0f MB".format(bytes / 1024f / 1024)
            else -> "%.0f KB".format(bytes / 1024f)
        }
    }
}
