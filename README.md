# JavSP (firewelly fork)

**汇总多站点数据的AV元数据刮削器 — macOS / Windows 增强版**

上游项目：[Yuukiy/JavSP](https://github.com/Yuukiy/JavSP)

本 fork 在上游 v1.8 基础上进行了 **javdb 爬虫重写（Playwright）** 和 **macOS / Windows 原生打包与运行支持**，并修复了多个影响日常使用的稳定性问题。

---

## 主要修改（相对上游）

### 1. javdb 爬虫全面重写：cloudscraper → Playwright

上游的 javdb 抓取基于 cloudscraper，在当前 Cloudflare 防护下基本失效。本 fork 用 **Playwright（真实浏览器内核）** 完全重写了 `javsp/web/javdb.py`：

- 通过真实浏览器内核稳定通过 Cloudflare 质询，不再依赖 cookies 池
- 支持 Edge（系统自带）/ Chromium / Firefox 三种引擎；`network.javdb_browser: auto` 默认依次尝试 **Edge → Firefox → Chromium**，某个引擎失败时自动回退
- 默认使用**有头模式 + 持久化 profile**（`.playwright_user_data/`）：自动通过年龄确认、跨影片保留登录态；遇到登录墙会弹出浏览器窗口等待手动登录。设置环境变量 `JAVSP_HEADLESS=1` 可切回无头
- **站点自动选择**：`network.javdb_site: auto` 时，配置了 `proxy_server` 就访问主站 `javdb.com`（实测 SOCKS5 下更快更稳），否则访问国内可直连镜像站 `javdb582.com`；也可强制 `official` / `mirror`
- 主站 `javdb.com` 按版权要求会屏蔽部分地区 IP，因此使用主站时必须配置可用代理（推荐 `socks5h://127.0.0.1:1080`）
- 镜像失效时只需修改 `javsp/web/javdb.py` 顶部的 `base_url` 常量（`_get_proxy_settings` 会自动在用镜像时禁用代理）
- 保留了与上游一致的 `parse_data` / `parse_clean_data` / `collect_actress_alias` 接口，数据汇总逻辑不变

### 2. PyInstaller 打包支持（macOS / Windows）

新增 `JavSP.spec`，`onedir` 模式构建。产物布局对人类友好——**配置与数据独立放置，其余全部打包**：

```
JavSP/
├── JavSP                  # 可执行文件
├── config.yml             # 实际生效的配置（独立，可直接编辑）
├── config.ini             # 旧版配置参考（需用迁移脚本转换）
├── config_migration.py    # config.ini → config.yml 迁移脚本
├── data/                  # genre 映射、女优别名等数据（独立）
├── image/                 # 图标资源（独立）
└── _internal/             # Python 运行时 + 全部依赖（勿动）
```

打包模式下的适配修复：

- `multiprocessing.freeze_support()`：**修复 frozen 模式 fork 炸弹**（子进程重复执行主程序导致内存暴涨失控）
- `resource_path()` 改为基于 `sys.executable` 解析，配置/数据独立放置后依然可找到
- 运行时自动 `chdir` 到可执行文件目录
- `--config` 参数解析加固，过滤 multiprocessing 注入的杂音参数
- macOS tkinter 不支持 `.ico` 的兼容处理；打包环境缺包元数据的兼容处理
- spec 中排除 PyQt6/PySide6/matplotlib 等无关大依赖（避免 anaconda 构建环境的 Qt 多绑定冲突）

### 3. 稳定性改进（刮削主流程）

- **单影片失败跳过**：某部影片所有抓取器都失败时，记录错误并继续处理下一部（上游会直接抛异常终止整个任务）
- `extrafanart` 目录创建改用 `os.makedirs(..., exist_ok=True)`：重复刮削同一影片不再因目录已存在而崩溃；单张剧照下载失败只警告并跳过
- **sidecar JSON**：JavDB 抓取成功时在 NFO 同目录写出 `movie.json`（schema `javsp-sidecar/1`），包含封面、分类、评分、时长、片商、磁力、剧照及女优个人页链接等全量字段，供媒体库导入
- **LTX 版本支持**：文件名形如 `xxx.mp4 LTX`（修复工具在扩展名后追加标记）也能正常扫描，输出文件名自动去掉 ` LTX`
- **番号别名兼容**：`300MIUM-xxx` 会按站内实际番号 `MIUM-xxx` 搜索；`(XXX-AV)(21545)` 这类括号格式会解析为 `XXX-AV-21545`
- Windows 下不再尝试删除作为工作目录的扫描根目录，避免 WinError 32 把成功的整理误报为失败

### 4. 代理配置建议

实测在 macOS + Clash 系代理下，`socks5h://`（由代理端解析 DNS）比 `socks5://` 明显更可靠：

```yaml
network:
  proxy_server: socks5h://127.0.0.1:1080
```

---

## 快速开始（Windows）

### 环境要求

- Windows 10/11
- 系统 Python **3.12**（不创建虚拟环境，依赖直接安装到该解释器）
- 浏览器：系统自带的 Microsoft Edge 即可，`network.javdb_browser: auto` 默认优先使用 Edge

### 安装依赖（国内镜像）

```bat
:: 将 D:\bin\python3_12 替换为你的 Python 3.12 安装目录
uv pip install --python D:\bin\python3_12\python.exe -r requirements-windows.txt ^
  --index-url https://pypi.tuna.tsinghua.edu.cn/simple
```

或使用 pip + 上海交大源：

```bat
D:\bin\python3_12\python.exe -m pip install -r requirements-windows.txt ^
  -i https://mirror.sjtu.edu.cn/pypi/web/simple
```

### 安装 Playwright 浏览器（可选）

Edge 由系统提供，无需下载。若要使用 Chromium / Firefox 作为回退引擎，执行（国内 npmmirror）：

```bat
set PLAYWRIGHT_DOWNLOAD_HOST=https://cdn.npmmirror.com/binaries/playwright
py -3.12 -m playwright install chromium firefox
```

PowerShell：

```powershell
$env:PLAYWRIGHT_DOWNLOAD_HOST="https://cdn.npmmirror.com/binaries/playwright"
py -3.12 -m playwright install chromium firefox
```

### 运行

```bat
run.bat
```

或手动：

```bat
py -3.12 -m javsp
```

首次运行请编辑 `config.yml`：

- `scanner.input_directory`：留空 `null` 时启动会弹出文件夹选择窗口
- `network.proxy_server`：封面图床/外网下载不稳定时建议设置为 `socks5h://127.0.0.1:1080`
- `network.javdb_site`：`auto`（默认，有代理走主站、无代理走镜像）/ `official` / `mirror`
- `network.javdb_browser`：`auto`（默认）/ `msedge` / `chromium` / `firefox`
- `crawler.save_sidecar_json`：默认 `true`，在 NFO 同目录写出 `movie.json`

说明：

- 默认**有头模式**，刮削时会弹出 Edge 窗口，属正常行为；可用 `set JAVSP_HEADLESS=1` 临时切无头
- 登录态保存在项目根目录 `.playwright_user_data/`；首次遇到登录墙时，请在弹出的窗口中登录一次，后续自动复用

### 打包 EXE（可选）

```bat
build_windows.bat
```

- 产物 `dist\JavSP\`：`JavSP.exe` + `_internal` + `config.yml` + `data` + `image`，可整体拷贝分发
- 打包版默认 `scanner.input_directory: null`：双击 `JavSP.exe` 弹出**文件夹选择窗口**，输出到所选文件夹的 `#整理完成` 子目录
- 目标机器需安装 Microsoft Edge（默认 `msedge` 引擎直接使用系统 Edge，无需 `playwright install`）；如需 Firefox/Chromium 回退引擎，在目标机器执行 `py -3.12 -m playwright install chromium firefox`
- 命令行模式：`JavSP.exe -c 其他配置.yml`（同源码版）

---

## 快速开始（macOS）

### 方式一：直接下载打包版

从 [Releases](https://github.com/firewelly/JavSP/releases) 下载 `JavSP-macOS.zip` 并解压：

```bash
cd JavSP
xattr -cr ./JavSP   # 清除隔离属性（未签名二进制）
./JavSP
```

- `scanner.input_directory` 留空 `null` 时，启动会**弹出文件夹选择窗口**
- 需要代理请编辑 `config.yml` 的 `network.proxy_server`

### 方式二：源码运行

```bash
git clone https://github.com/firewelly/JavSP.git
cd JavSP
pip3 install cloudscraper colorama pillow pretty-errors requests tqdm \
    cryptography pycryptodome "lxml[html-clean]" confz pydantic-extra-types \
    pendulum playwright
python3 -m playwright install chromium firefox
python3 javsp/__main__.py
```

### 从旧版 config.ini 迁移配置

```bash
python3 config_migration.py -i config.ini -o config.yml
```

迁移后请将 `proxy_server` 的 `socks5://` 手动改为 `socks5h://`。

### 自行打包

```bash
pip3 install pyinstaller
python3 -m PyInstaller JavSP.spec --noconfirm
# 产物在 dist/JavSP/，将 config.yml、data/、image/、config_migration.py 复制进去即可
```

---

## 已知限制

- javdb 镜像域名会不定期变化（官方持续更换 alternative 域名），失效时需手动更新 `javsp/web/javdb.py` 的 `base_url`
- 镜像站会按访问频率限流，刮削时 `Page.goto` 可能超时；程序会自动在 Edge/Firefox/Chromium 间回退，但单部影片耗时可能从数十秒到数分钟不等
- 默认有头模式会在桌面上弹出浏览器窗口；触发登录墙时窗口会停留在登录页，最长等待 30 分钟
- Firefox 回退使用有头模式（无头模式容易被 Cloudflare 拦截）
- 封面图床 `c0.jdbstatic.com` 直连可能超时，此时请在 `network.proxy_server` 配置可用代理
- airav / javlib 的反爬在无浏览器环境下依然经常失败，属正常现象；数据汇总以 javdb / javbus / fanza 为主力
- macOS 版未做代码签名与公证，首次运行需 `xattr -cr` 清除隔离属性

## 致谢

- 上游作者 [Yuukiy](https://github.com/Yuukiy) 及所有 JavSP 贡献者
- Playwright 版 javdb 爬虫的初始实现参考了社区中浏览器自动化绕过 Cloudflare 的实践

## 许可

继承上游 GPL-3.0 License 与 [Anti 996 License](https://github.com/996icu/996.ICU/blob/master/LICENSE_CN)。
