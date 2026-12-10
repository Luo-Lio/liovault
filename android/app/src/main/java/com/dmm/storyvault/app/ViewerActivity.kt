package com.dmm.storyvault.app

import android.app.Activity
import android.os.Bundle
import android.view.View
import android.webkit.WebSettings
import android.webkit.WebView
import android.widget.Button
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.TextView
import java.io.File

/**
 * 观看页:WebView 加载内置 viewer(主 URL ``http://dsv.local/``),
 * 全部请求经 [ProxyWebViewClient] 分派(assets / 缓存的库数据 / 直通)。
 */
class ViewerActivity : Activity() {

    private lateinit var webView: WebView
    private lateinit var errorPanel: LinearLayout
    private lateinit var errorMessage: TextView

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        val base = intent.getStringExtra(EXTRA_BASE) ?: run { finish(); return }
        Fetcher.tempDir = File(cacheDir, "tmp").apply { mkdirs() }

        setContentView(buildContentView(base))

        webView.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            mediaPlaybackRequiresUserGesture = false
            cacheMode = WebSettings.LOAD_NO_CACHE  // 缓存在代理层做,WebView 自身不存
            mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
        }
        webView.webViewClient = ProxyWebViewClient(this, base, AppCache.current(this))
        // dsv.local 不会真的发起 DNS:每个请求都在代理层被拦截。
        webView.loadUrl("http://dsv.local/")
    }

    override fun onDestroy() {
        webView.destroy()
        super.onDestroy()
    }

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        if (webView.canGoBack()) webView.goBack() else super.onBackPressed()
    }

    private fun buildContentView(base: String): View {
        val padding = (resources.displayMetrics.density * 16).toInt()

        webView = WebView(this)

        errorMessage = TextView(this).apply {
            textSize = 14f
            setPadding(padding, padding, padding, padding)
        }
        val retryButton = Button(this).apply {
            text = "重试"
            setOnClickListener {
                errorPanel.visibility = View.GONE
                webView.loadUrl("http://dsv.local/")
            }
        }
        errorPanel = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = android.view.Gravity.CENTER
            visibility = View.GONE
            addView(TextView(this@ViewerActivity).apply {
                text = "连不上库主机"
                textSize = 18f
                setPadding(padding, padding, padding, padding / 4)
            })
            addView(errorMessage)
            addView(retryButton)
        }

        val root = FrameLayout(this)
        root.addView(webView, FrameLayout.LayoutParams(
            FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.MATCH_PARENT,
        ))
        root.addView(errorPanel, FrameLayout.LayoutParams(
            FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.MATCH_PARENT,
        ))
        return root
    }

    companion object {
        const val EXTRA_BASE = "base"
        const val EXTRA_NAME = "name"
    }
}
