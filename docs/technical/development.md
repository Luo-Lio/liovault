# 开发与验证

## Python

在 `LioVault/` 目录安装开发依赖后运行测试：

```text
python -m pip install -r requirements-dev.txt
pytest -q
```

`requirements-dev.txt` 会递归安装 `requirements-optional.txt`，并补上 pytest、ruff 与 mypy。依赖测试素材的用例会按夹具规则跳过；纯逻辑测试不需要这些素材。

带 `needs_cache` 的用例依赖工作区 `../data/` 下的真实下载清单或采集缓存，带 `network` 的用例会发起真实网络或组播请求。CI 只跑可移植子集：

```text
pytest -q -m "not needs_cache and not network"
```

需要全量验证本机库与网络行为时，不加 `-m` 直接跑 `pytest -q`。静态检查入口是 `python -m ruff check` 与 `python -m mypy`：ruff 开启 `E,W,F,I,B,UP,C4,PIE,SIM,RUF`，只忽略中文标点误报（`RUF001/2/3`）与长行（`E501`）；mypy 检查 `core`、`collector`、`host`、`tools`，并对拆分后的 HTTP 处理器 mixin 组合关闭 `attr-defined`。

`tests/conftest.py` 用 autouse 夹具把 `DSV_DATA_ROOT` 指到临时目录，默认清单、缓存与报告路径因此只写临时区，采集用例不会覆盖真实 `data/reports/`。需要临时改默认可写根时，设同一个环境变量即可（空串与纯空白按未设置处理）。

运行采集、导出与更新还需要 `requirements-optional.txt` 里的依赖：

- `UnityPy`：从 bundle 导出纹理、文本与预制体。
- `cricodecs`：把 DOTABYSS 的 CRI ACB 里的 HCA 解码成 PCM（带原生扩展的轮子）。
- `numpy`：把 WAV 的 PCM 样本整理成 PyAV 需要的声道布局。
- `av`：把解码后的 PCM 编码成 AAC/M4A（PyAV）。
- `brotli`：解压 WebGL 客户端的 `WebGL.data.br`。
- `cryptography`：验签程序更新清单，并解密 DOTABYSS 公开版本接口的会话封包。
- `msgpack`：解析 DOTABYSS 的 Master MessagePack 数据。
- `Pillow`：读取与合成纹理图，也用于图片相关测试。
- `qrcode`：设置页与控制面板的访问二维码。
- `zeroconf`：局域网 mDNS 发现。

`cricodecs` 与 `av` 只在导出 DOTABYSS 剧情音频时用到：前者解码 HCA，后者把解码后的 PCM 编码成 AAC/M4A。任一缺失时该条目记成带原因的导出失败（`缺少 cricodecs 解码器` 或 `缺少 av 编码器`），其余素材不受影响。`brotli` 用于解压 WebGL 客户端的 `WebGL.data.br`：设置面板导出与公开版本密钥解析都依赖它。`cryptography` 缺失时程序更新无法验签、DOTABYSS 更新检查会失败，不影响已安装版本。`qrcode` 与 `zeroconf` 缺失时二维码和局域网发现按功能缺口处理，观看服务照常启动。

## CI

`.github/workflows/ci.yml` 在 `windows-latest` 上使用 Python 3.12 与 Node 22：安装 `requirements-dev.txt`，执行 `ruff check`、`mypy`、`pytest -m "not needs_cache and not network"`、`npm test`、`md_style_lint.py` 与 `check_public_release.py`。CI 不访问真实游戏 CDN，也不依赖本机 `data/` 大缓存。

## JavaScript

```text
npm test
```

Viewer 测试使用 Node 原生 test runner。测试通过注入 `fetch` 响应运行，不需要启动 HTTP 服务。

页面版式调整走独立的 `*.ui.css` 层：主页是 `viewer/app/home.ui.css`，各游戏页是 `viewer/app/games/<id>/page.ui.css`，都作为该页 `index.html` 的最后一条样式链接引入，叠在基础样式之后。这一层只覆盖版式、密度与状态呈现，不改类名、DOM 结构与基础样式里被测试按选择器锁定的规则。配套的键盘与焦点处理以追加监听的方式写在页面脚本末尾，不改已有函数。

## 本地服务与控制面板

在 `LioVault/` 目录启动观看服务：

```text
python -m collector.cli serve --storage <存储根> --port 10721 --no-browser --no-tray
```

`--no-browser` 不自动打开浏览器，`--no-tray` 不装托盘。启动后在主页设置的「连接」页管理局域网开关、访问地址与二维码、访问密码与配对码；`/panel` 仍可直接打开，查看日志、任务、库状态与诊断包。面板与二维码优先使用当前连接实际使用的网卡，多网卡或 VPN 环境可在 `lanAddress` 填具体本机地址，此时服务只绑并只公布该网卡。播放页加 `?debug=1` 打开指令检查器，游戏页的流畅模式共用 `localStorage` 的 `cg-smooth`。要开局域网，先在设置「连接」里设置访问密码或配好一台设备，否则开关会返回 400。凭证存在用户数据目录的 `auth.json`，删掉它会清空密码与全部已配对设备。日志写到用户数据目录的 `logs/liovault.log`，测试时可用 `DSV_LOG_DIR` 指到临时目录，避免污染本机日志。

省略 `--library` 时，服务与其他子命令读取用户数据目录 `settings.json` 的 `libraryRoot`；该键为空才回退平台默认库。显式 `--library` 优先，且不写设置。源码态不弹首次启动向导；要固定存储位置，用 `--storage` 写入设置，或用 `DSV_STORAGE_ROOT` 只覆盖本次进程。未设置存储根时保持旧行为，冻结态以启动目录为可写根，源码态以仓库根为可写根。设置文件损坏或 `libraryRoot` 不是绝对路径时命令直接报错，不回退默认库，以免采集写进另一座库。存储迁移与接管接口见[当前架构](architecture.md)的「存储位置」一节。

## 冻结包构建

`tools/build_smoke.py` 用 PyInstaller 构建文件夹形态的 `dsv` 程序（需先安装 `pyinstaller`，它不在 `requirements-dev.txt` 里），产物写到工作区根的 `dist/smoke/dsv/`：文件夹根是 `dsv.exe`，运行时与原生库都在同级的 `_internal/` 里，不再每次启动解压到 Temp：

```text
python -B tools/build_smoke.py
python -B tools/build_smoke.py --icon viewer/app/assets/brand/liovault.ico
python -B tools/build_smoke.py --require-vendor   # 发布构建，缺 vendor/ 直接失败
```

`--icon` 指定 exe 图标，缺省读 `viewer/app/assets/brand/liovault.ico`；相对路径按 `LioVault/` 解析，文件不存在时构建前直接报错。图标随 `viewer/` 一起打进包，托盘运行时按资源根下的同名路径加载，加载失败时回退到程序化位图。托盘菜单只有「打开主页」与「退出」两项。

构建命令以 `--windowed` 生成 GUI 子系统 exe：双击启动不创建命令行窗口；从 cmd/PowerShell 启动时，`collector.cli._attach_parent_console()` 附加父控制台，命令行子命令照常输出，资源管理器双击则保持静默。GUI 子系统下 cmd 与 PowerShell 不等待进程结束，需要按顺序执行或读取退出码时用 `start /wait` 或 `Start-Process -Wait`。exe 同目录（文件夹形态下即程序文件夹内）放 `portable.txt` 时进入便携模式，`LOCALAPPDATA` 指到同目录 `user-data/`，存储根设为 exe 所在目录：库在 `<exe>/library-root`，`data/`、`plugins/` 与 `updates/` 直接在 exe 目录下。`DSV_DATA_ROOT` 也指向 exe 所在目录，测试包和随身目录用它隔离本机设置与资源。

`vendor/` 从仓库根打进包内 `vendor/`，含 Spine 与 Live2D 运行时；目录缺失时构建继续但打印警告，发布构建加 `--require-vendor` 后改为直接失败。源码包由 `tools/build_update.py` 打包时也会带上同级的 `vendor/`，同样支持 `--require-vendor`。

插件代码不在发布树里，PyInstaller 的静态分析看不到插件的第三方依赖。DOTABYSS 用到的 `msgpack` 由构建命令里的 `--collect-all msgpack` 打进冻结包，剧情音频解码用的 `cricodecs` 同样以 `--collect-all cricodecs` 打进包内；冻结程序不能在运行时安装 Python 包，插件新增第三方依赖时也要在这里补 `--collect-all`，否则会以 `ModuleNotFoundError` 或「缺少 cricodecs 解码器」失败。

UnityPy 导出纹理与音频采样时都会导入 `UnityPy.export` 包，而该包在初始化时顶层导入 `AudioClipConverter`，后者又在顶层导入 `fmod_toolkit`，并在导入时用 `ctypes.CDLL` 加载 `fmod.dll`。`fmod_toolkit` 与 `pyfmodex` 因此都以 `--collect-all` 显式打进冻结包：前者带 DLL 文件，后者在 `fmod_toolkit.importer` 里是函数内的动态导入，只靠静态分析在部分构建环境下会漏收，漏收与 DLL 在用户机器上加载失败的表现相同，都是导纹理时抛 `PyInstallerImportError` 把整包图标拖垮。运行时再由 `collector.unity.ensure_unity_export_importable()` 兜底：真实导入失败时装一个只在解码时报错的占位 `fmod_toolkit`，纹理与 Ogg、WAV 音频的导出不再依赖 FMOD 加载成功，只有真正需要 FMOD 解码 FSB、PCM 的音频条目会按单条失败上报。文件夹形态本身也降低误杀概率：单文件形态每次把 DLL 解压到 Temp 的 `_MEI` 目录再加载，是杀毒启发式拦截最常见的形态；程序更新时冻结资产改为程序文件夹的 zip（`tools/build_update.py` 的 `--exe` 传文件夹），客户端解压后整目录替换，上一版目录保留在同级备份目录以便回滚，更新助手 exe 连同 `_internal` 一并复制到安装目录之外后独立运行（常规安装为数据目录，便携模式为系统临时目录）。单文件客户端收到 zip 资产会直接拒绝并提示手动安装文件夹版（仅 0.7.23 及以后；更早的 0.7.21、0.7.22 客户端没有这段判断，会先下载整个 zip，再把它当 exe 校验并报「下载的 exe 不是有效的 Windows 程序」，只能手动安装），这是刻意的安全行为：便携模式下库与数据就在 exe 同目录，整目录迁移必须由用户把数据目录一起搬过去，不能在程序更新里静默完成。

## 第三方运行时准备

`vendor/` 被根 `.gitignore` 忽略，不进公开仓库，需要在本机准备：

- Live2D：用 `tools/vendor_live2d.py` 从本机 npm 目录生成 `vendor/live2d/`：

```text
python -B tools/vendor_live2d.py --node-modules <node_modules> --core <live2dcubismcore.min.js>
```

- Spine 4.0：把官方 `@esotericsoftware/spine-webgl@4.0.31` 的 `spine-webgl.js` 与 `LICENSE` 放到 `vendor/spine/`，供 TSKX 的 4.0.37 骨架使用。
- Spine 4.1：把官方 `@esotericsoftware/spine-webgl@4.1.23` 的 `spine-webgl.js` 与 `LICENSE` 放到 `vendor/spine41/`，供 DOTABYSS 的 4.1.23 骨架使用。两份运行时会互相覆盖全局 `spine`，同一页面只能按游戏加载其中一份。

脚本默认输出到仓库根 `vendor/live2d`，`--out` 可改；它需要的包与版本写在脚本头部。`live2dcubismcore.min.js` 用官方发布文件，许可见文件头。准备完成后运行 `python -B tools/build_smoke.py --require-vendor`，确认构建命令带 `vendor;vendor` 且产物能加载 `/vendor/`。

## Android

`android/` 是独立 Gradle 工程，构建需要 Android SDK 和 JDK 17 或更高版本。当前工程还没有 Gradle Wrapper 与 Kotlin Gradle 插件，补齐前 `.kt` 源码不会参与构建。Python 与 JavaScript 测试不覆盖 Android APK 构建。

## 构建密钥与更新包

`core/identity.py` 存放随包发布的 Ed25519 公钥与指纹，程序更新用它校验更新清单。首次生成或轮换：

```text
python -B tools/gen_build_key.py
python -B tools/gen_build_key.py --force   # 轮换时覆盖旧私钥
```

私钥默认写到仓库根 `local/keys/`，该目录已被 Git 忽略；脚本拒绝把私钥写进 `LioVault/`。复刻时运行同一脚本生成自己的密钥，替换 `core/identity.py` 的 `PUBLIC_KEY` 与 `KEY_ID` 即可。

生成更新包用 `tools/build_update.py`，它会打包源码 zip、读取可选的冻结 exe、写入清单并签名：

```text
python -B tools/build_update.py --version <版本> --notes-file release-notes.md --require-vendor
python -B tools/build_update.py --version <版本> --notes-file release-notes.md --exe ../dist/smoke/dsv.exe --require-vendor
```

`--version` 必须与 `core/version.py` 的 `APP_VERSION` 一致，构建私钥指纹必须与内置公钥一致。产物默认写到仓库根 `local/updates/<版本>/`。源码包会跳过 `data/`、`local/`、缓存与构建产物，并拒绝超过 32 MiB 的单个文件，防止把游戏素材打进 GitHub Release；仓库根的 `vendor/` 会一并打进 zip 根的 `vendor/`，加 `--require-vendor` 时缺少该目录直接失败。清单格式、安装与回滚流程见 [更新](updates.md)，复刻自己的更新源也见同一页。

## 文档同步

改动代码或数据契约时，在同一次提交里更新对应文档，不要留到发布前补。

- 共享契约、任务 API、库格式、更新与资源包导入流程：更新 `docs/technical/` 对应页面；新增或改名技术文档时同步 `LioVault/README.md` 的文档列表。
- 游戏专属资源格式、分类规则与解析边界：更新对应插件仓的 `docs/game.md`。
- 阶段进度、验收结果、当前库版本与待办完成状态：更新仓库根的 `docs/roadmap.md` 与 `docs/feature-list.md`，这两份不进入发布树。
- 跨游戏维护状态与接手信息：更新 `local/maintenance/project-status.md`。

改完运行 `python -B tools/md_style_lint.py` 与 `python -B tools/check_public_release.py`。

## 文档范围

`docs/technical/` 记录跨游戏的架构、数据流、资源库格式和开发方法。游戏插件仓的 `docs/game.md` 记录该游戏特有且已验证的资源格式、分类规则和解析边界。阶段进度、排期与维护流程不属于这两类公开技术文档。
