package com.hanhan.kaogong

import android.app.Activity
import android.app.AlertDialog
import android.content.Context
import android.content.Intent
import android.graphics.Color
import android.net.Uri
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.text.InputType
import android.view.Gravity
import android.view.View
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.EditText
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.TextView
import com.chaquo.python.PyObject
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.net.HttpURLConnection
import java.net.URL

/**
 * 考公脑库 · 平板壳。
 *
 * 本地跑的是和桌面完全相同的 server.py（Chaquopy 提供 Python 运行时），
 * WebView 只是打开 http://127.0.0.1:8300。所以离线可用、行为与电脑一致。
 *
 * 数据目录 filesDir/kg：
 *   kaogong.db   题库（首启从 assets/seed 释放；可被「同步题库」整库替换）
 *   users.db     本机学习进度（可被「同步进度」覆盖）
 *   static/      前端资源（每次升级 APK 重新释放）
 *   90-图片/      配图缓存（按需从电脑回源，越用越全）
 */
class MainActivity : Activity() {

    private lateinit var web: WebView
    private lateinit var status: TextView
    private lateinit var bar: ProgressBar
    private lateinit var mask: LinearLayout
    private val ui = Handler(Looper.getMainLooper())
    private val root by lazy { File(filesDir, "kg") }
    private val prefs by lazy { getSharedPreferences("kg", Context.MODE_PRIVATE) }
    private var port = 8300
    private var boot: PyObject? = null

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        buildUi()
        Thread { firstRun() }.start()
    }

    private fun buildUi() {
        val box = FrameLayout(this)
        web = WebView(this).apply {
            settings.javaScriptEnabled = true
            settings.domStorageEnabled = true
            settings.databaseEnabled = true
            settings.mediaPlaybackRequiresUserGesture = false
            settings.cacheMode = WebSettings.LOAD_DEFAULT
            // Android WebView 默认**不处理** <input type="file">：不实现 onShowFileChooser
            // 的话前端「选择文件 / 选择图片」点了毫无反应（只有长按能弹出"保存图片"）。
            // 这里把它接到系统文件选择器，选完在 onActivityResult 里把 Uri 交回网页。
            webChromeClient = object : WebChromeClient() {
                override fun onShowFileChooser(
                    view: WebView?, cb: ValueCallback<Array<Uri>>?, params: FileChooserParams?
                ): Boolean {
                    fcCallback?.onReceiveValue(null)
                    fcCallback = cb
                    val intent = params?.createIntent() ?: Intent(Intent.ACTION_GET_CONTENT).apply {
                        addCategory(Intent.CATEGORY_OPENABLE)
                        type = "*/*"
                    }
                    return try {
                        this@MainActivity.startActivityForResult(intent, FC_REQ)
                        true
                    } catch (e: Exception) {
                        fcCallback = null
                        false
                    }
                }
            }
            webViewClient = WebViewClient()
            // 去掉 ActionBar 后，原生动作（同步题库 / 更新题库 / 重载）改由网页设置页经此桥调用
            addJavascriptInterface(Bridge(), "KaogongNative")
        }
        box.addView(web, FrameLayout.LayoutParams(-1, -1))

        mask = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER
            setBackgroundColor(Color.rgb(250, 248, 244))
            setPadding(48, 48, 48, 48)
            addView(TextView(this@MainActivity).apply {
                text = "考公脑库"
                textSize = 24f
                gravity = Gravity.CENTER
                setTextColor(Color.rgb(40, 40, 40))
            })
            status = TextView(this@MainActivity).apply {
                text = "启动中…"
                textSize = 15f
                gravity = Gravity.CENTER
                setPadding(0, 32, 0, 24)
                setTextColor(Color.rgb(90, 90, 90))
            }
            addView(status)
            bar = ProgressBar(this@MainActivity, null, android.R.attr.progressBarStyleHorizontal).apply {
                max = 100
                progress = 0
            }
            addView(bar, LinearLayout.LayoutParams(-1, -2).apply { topMargin = 8 })
        }
        box.addView(mask, FrameLayout.LayoutParams(-1, -1))
        setContentView(box)
    }

    // ---------------- 首次准备 / 启动 ----------------

    private var fcCallback: ValueCallback<Array<Uri>>? = null
    private val FC_REQ = 0x51

    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        if (requestCode == FC_REQ) {
            val cb = fcCallback ?: return
            fcCallback = null
            var uris: Array<Uri>? = null
            if (resultCode == RESULT_OK && data != null) {
                val clip = data.clipData
                uris = when {
                    clip != null -> Array(clip.itemCount) { clip.getItemAt(it).uri }
                    data.data != null -> arrayOf(data.data!!)
                    else -> null
                }
            }
            cb.onReceiveValue(uris)
            return
        }
        super.onActivityResult(requestCode, resultCode, data)
    }

    /** 热更目录：应用专属外部目录，adb 直接 push 即可（不需要 root / debuggable）。 */
    private fun hotDir(): String {
        val ext = getExternalFilesDir(null) ?: return ""
        val hot = File(ext, "hot")
        hot.mkdirs()
        File(hot, "static").mkdirs()
        File(hot, "py").mkdirs()
        return hot.absolutePath
    }

    private fun firstRun() {
        try {
            root.mkdirs()
            say("准备前端资源…")
            copyStatic()
            val db = File(root, "kaogong.db")
            if (!db.exists() || db.length() < 1024) {
                say("首次运行：释放内置题库（约 148MB）…")
                copyAsset("seed/kaogong.db", db)
            }
            // 内置图片包：解出**一个** pack 文件（不解成 4 万个小文件），
            // 服务端缺图时按偏移直接 seek 读，离线也能看图 —— 「下载即用」靠它。
            val ip = File(root, "images.pack")
            val ver = packageManager.getPackageInfo(packageName, 0).versionCode
            if (!ip.exists() || ip.length() < 1024 || prefs.getInt("imgPackVer", -1) != ver) {
                say("释放内置图片包（约 88MB，仅首次与升级时）…")
                copyAsset("images.pack", ip)
                prefs.edit().putInt("imgPackVer", ver).apply()
            }
            say("启动本地服务…")
            startPy()
            ui.post {
                web.loadUrl("http://127.0.0.1:$port/")
                mask.visibility = View.GONE
            }
        } catch (e: Throwable) {
            say("启动失败：" + (e.message ?: e.toString()))
        }
    }

    private fun startPy() {
        if (!Python.isStarted()) Python.start(AndroidPlatform(this))
        boot = Python.getInstance().getModule("kgboot")
        port = boot!!.callAttr(
            "start", root.absolutePath, File(root, "static").absolutePath,
            prefs.getString("remote", "") ?: "", port, hotDir()
        ).toInt()
    }

    /** 从 index.html 里取出前端版本标记（kg-app-ver 的 content） */
    private fun verOf(text: String): String {
        val m = Regex("kg-app-ver\"\\s+content=\"([^\"]+)\"").find(text)
        return m?.groupValues?.getOrNull(1) ?: ""
    }

    private fun copyStatic() {
        val dst = File(root, "static")
        // 判据用**前端自己的版本标记**，不再用 versionCode：
        // 之前用 versionCode，只 bump kg-app-ver 而不 bump versionCode 时装上新包设备里
        // 仍是旧前端（这个坑踩过 3 次，改成读标记后永久消失）。
        val want = try {
            assets.open("static/index.html").use { ins ->
                verOf(ByteArray(2048).let { buf ->
                    val n = ins.read(buf); String(buf, 0, maxOf(0, n), Charsets.UTF_8)
                })
            }
        } catch (e: Exception) { "" }
        val have = try { verOf(File(dst, "index.html").readText()) } catch (e: Exception) { "" }
        if (dst.exists() && want.isNotEmpty() && have == want) return
        dst.deleteRecursively()
        dst.mkdirs()
        copyAssetDir("static", dst)
    }

    private fun copyAssetDir(assetPath: String, dst: File) {
        val names = assets.list(assetPath) ?: return
        for (n in names) {
            val child = if (assetPath.isEmpty()) n else "$assetPath/$n"
            val out = File(dst, n)
            val sub = assets.list(child) ?: emptyArray()
            if (sub.isNotEmpty()) {          // 目录
                out.mkdirs()
                copyAssetDir(child, out)
            } else {
                copyAsset(child, out)
            }
        }
    }

    private fun copyAsset(assetPath: String, dst: File) {
        dst.parentFile?.mkdirs()
        assets.open(assetPath).use { ins ->
            FileOutputStream(dst).use { out ->
                val buf = ByteArray(256 * 1024)
                var total = 0L
                while (true) {
                    val n = ins.read(buf)
                    if (n < 0) break
                    out.write(buf, 0, n)
                    total += n
                    if (total % (8 * 1024 * 1024) < buf.size) ui.post { say("释放题库 ${total / 1048576} MB …") }
                }
            }
        }
    }

    // ---------------- 同步 ----------------

    private fun askSync() {
        val input = EditText(this).apply {
            setText(prefs.getString("remote", "192.168.10.115:8300"))
            inputType = InputType.TYPE_CLASS_TEXT
            setSingleLine()
        }
        AlertDialog.Builder(this)
            .setTitle("从电脑同步")
            .setMessage("填运行 python3 server.py 的那台电脑（同一 Wi-Fi 下）")
            .setView(input)
            .setPositiveButton("题库+进度") { _, _ -> doSync(input.text.toString(), true, true) }
            .setNeutralButton("只同步进度") { _, _ -> doSync(input.text.toString(), false, true) }
            .setNegativeButton("取消", null)
            .show()
    }

    private fun doSync(rawBase: String, withBank: Boolean, withState: Boolean) {
        val base = normalize(rawBase)
        if (base.isEmpty()) { toast("地址不能为空"); return }
        showMask("连接 $base …")
        Thread {
            try {
                val info = JSONObject(getText("$base/api/sync/info", 20000))
                val users = info.optJSONArray("users")
                var uid = info.optString("uid")
                var uname = ""
                if (users != null && users.length() > 0) {
                    var best = users.getJSONObject(0)
                    for (i in 1 until users.length()) {
                        val u = users.getJSONObject(i)
                        if (u.optInt("n") > best.optInt("n")) best = u
                    }
                    uid = best.optString("id")
                    uname = best.optString("name")
                }
                say("目标账号：${if (uname.isEmpty()) uid else uname} · 题库 ${info.optInt("questions")} 题")

                boot?.callAttr("stop")
                Thread.sleep(400)          // 等 HTTP 线程真正退出，再动库文件

                if (withBank) {
                    say("下载题库 ${info.optInt("questions")} 题…")
                    val tmp = File(root, "kaogong.db.tmp")
                    tmp.delete()
                    download("$base/api/sync/bank", tmp)
                    checkSqlite(tmp)
                    swapBank(tmp)
                }
                if (withState && uid.isNotEmpty()) {
                    say("同步学习进度…")
                    val st = getText("$base/api/sync/state?uid=" + urlenc(uid), 30000)
                    boot!!.callAttr("import_state", st)
                }
                boot?.callAttr("set_remote", base)
                prefs.edit().putString("remote", base).apply()

                say("重启本地服务…")
                startPy()
                ui.post {
                    web.loadUrl("http://127.0.0.1:$port/")
                    mask.visibility = View.GONE
                    toast("同步完成")
                }
            } catch (e: Throwable) {
                val msg = e.message ?: e.toString()
                say("同步失败：$msg")
                if (boot != null) { try { startPy() } catch (_: Throwable) {} }
                ui.post { toast("同步失败：$msg") }
            }
        }.start()
    }

    private fun swapBank(tmp: File) {
        val db = File(root, "kaogong.db")
        val bak = File(root, "kaogong.db.bak")
        bak.delete()
        if (db.exists()) db.renameTo(bak)
        if (!tmp.renameTo(db)) {
            bak.renameTo(db)                 // 回滚，别把旧库弄丢
            throw RuntimeException("题库替换失败")
        }
        bak.delete()
        boot?.callAttr("after_bank_swap")
    }

    private fun githubBank() {
        val base = "https://raw.githubusercontent.com/jangviktor-web/GongkaoNaoku/master/"
        AlertDialog.Builder(this)
            .setTitle("从 GitHub 更新题库")
            .setMessage("下载上游题库（约 148MB，5 个分卷）覆盖本机题库。\n\n注意：只更新题库，不含你的学习进度；配图仍需连电脑按需缓存。")
            .setPositiveButton("开始") { _, _ ->
                showMask("连接 GitHub …")
                Thread {
                    try {
                        boot?.callAttr("stop")
                        Thread.sleep(400)
                        val tmp = File(root, "kaogong.db.tmp")
                        tmp.delete()
                        for (i in 0..4) {
                            val p = "0$i"
                            say("下载分卷 ${i + 1}/5 …")
                            downloadAppend("$base/kaogong.db.part-$p", tmp)
                        }
                        checkSqlite(tmp)
                        swapBank(tmp)
                        say("重启本地服务…")
                        startPy()
                        ui.post {
                            web.loadUrl("http://127.0.0.1:$port/")
                            mask.visibility = View.GONE
                            toast("题库已更新")
                        }
                    } catch (e: Throwable) {
                        say("更新失败：" + (e.message ?: e.toString()))
                        if (boot != null) { try { startPy() } catch (_: Throwable) {} }
                    }
                }.start()
            }
            .setNegativeButton("取消", null)
            .show()
    }

    private fun checkSqlite(f: File) {
        if (!f.exists() || f.length() < 4096) throw RuntimeException("下载不完整")
        f.inputStream().use { ins ->
            val head = ByteArray(16)
            val n = ins.read(head)
            val magic = String(head, 0, maxOf(n, 0), Charsets.ISO_8859_1)
            if (!magic.startsWith("SQLite format 3")) throw RuntimeException("不是合法的题库文件")
        }
    }

    // ---------------- HTTP ----------------

    private fun normalize(s: String): String {
        var v = s.trim()
        if (v.isEmpty()) return ""
        if (!v.startsWith("http://") && !v.startsWith("https://")) v = "http://$v"
        return v.trimEnd('/')
    }

    private fun open(url: String, timeout: Int): HttpURLConnection {
        val c = URL(url).openConnection() as HttpURLConnection
        c.connectTimeout = 15000
        c.readTimeout = timeout
        c.instanceFollowRedirects = true
        return c
    }

    private fun getText(url: String, timeout: Int): String {
        val c = open(url, timeout)
        try {
            if (c.responseCode != 200) throw RuntimeException("HTTP ${c.responseCode}")
            return c.inputStream.bufferedReader().use { it.readText() }
        } finally { c.disconnect() }
    }

    private fun download(url: String, dst: File) {
        val c = open(url, 120000)
        try {
            if (c.responseCode != 200) throw RuntimeException("HTTP ${c.responseCode}")
            val total = c.contentLengthLong
            c.inputStream.use { ins ->
                FileOutputStream(dst).use { out ->
                    val buf = ByteArray(256 * 1024)
                    var got = 0L
                    while (true) {
                        val n = ins.read(buf)
                        if (n < 0) break
                        out.write(buf, 0, n)
                        got += n
                        if (total > 0) ui.post { bar.progress = (got * 100 / total).toInt() }
                    }
                }
            }
        } finally { c.disconnect() }
    }

    private fun downloadAppend(url: String, dst: File) {
        val c = open(url, 120000)
        try {
            if (c.responseCode != 200) throw RuntimeException("HTTP ${c.responseCode}")
            c.inputStream.use { ins ->
                FileOutputStream(dst, true).use { out ->
                    val buf = ByteArray(256 * 1024)
                    while (true) {
                        val n = ins.read(buf)
                        if (n < 0) break
                        out.write(buf, 0, n)
                    }
                }
            }
        } finally { c.disconnect() }
    }

    // ---------------- 小工具 ----------------

    private fun urlenc(s: String): String =
        java.net.URLEncoder.encode(s, "UTF-8")

    private fun say(msg: String) {
        ui.post { status.text = msg }
    }

    private fun showMask(msg: String) {
        ui.post {
            mask.visibility = View.VISIBLE
            bar.progress = 0
            status.text = msg
        }
    }

    private fun toast(msg: String) {
        android.widget.Toast.makeText(this, msg, android.widget.Toast.LENGTH_LONG).show()
    }

    // ---------------- 原生动作（网页侧「设置 → 安卓原生」调用） ----------------
    // 2026-12-08：去掉顶部 ActionBar（AndroidManifest 已改 NoActionBar），让刷题页占满整屏；
    // 原三点菜单里的三项改由网页设置页调用，名字与 static/app.js 的 KaogongNative 对应。
    inner class Bridge {
        @android.webkit.JavascriptInterface
        fun syncFromPc() {
            runOnUiThread { askSync() }
        }

        @android.webkit.JavascriptInterface
        fun updateBankFromGithub() {
            runOnUiThread { githubBank() }
        }

        @android.webkit.JavascriptInterface
        fun reloadPage() {
            runOnUiThread { web.reload() }
        }
    }

    // ---------------- 返回键 ----------------

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        if (web.canGoBack()) web.goBack() else super.onBackPressed()
    }
}
