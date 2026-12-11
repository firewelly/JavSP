"""各抓取器共享的Playwright持久化会话工具（Windows版）

- 默认使用**有头模式**，便于通过年龄确认/登录墙，并把 cookie 持久化到
  `.playwright_user_data`，跨影片、跨运行保留登录态
- 设置环境变量 JAVSP_HEADLESS=1 可临时切换为无头模式
- 优先使用 msedge 真实浏览器通道（指纹更接近真人），不可用时回退内置 chromium
"""
import glob
import logging
import os
import sys
import time

logger = logging.getLogger(__name__)


def _profile_root() -> str:
    if getattr(sys, 'frozen', False):
        base = os.path.dirname(sys.executable)
    else:
        base = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(base, '.playwright_user_data')


PLAYWRIGHT_PROFILE_ROOT = _profile_root()


def _use_bundled_browsers() -> None:
    """打包版：若 exe 旁存在 playwright-browsers/，浏览器内核直接从包内加载。

    通过设置 PLAYWRIGHT_BROWSERS_PATH 实现，必须在首次启动 Playwright 驱动前生效。
    """
    if not getattr(sys, 'frozen', False):
        return
    bundled = os.path.join(os.path.dirname(sys.executable), 'playwright-browsers')
    if os.path.isdir(bundled):
        os.environ['PLAYWRIGHT_BROWSERS_PATH'] = bundled


_use_bundled_browsers()

DEFAULT_UA = (
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
    'AppleWebKit/537.36 (KHTML, like Gecko) '
    'Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0'
)

DEFAULT_VIEWPORT = {'width': 1440, 'height': 2400}


def launch_context(p, proxy=None, user_agent=DEFAULT_UA, viewport=None,
                   extra_args=(), headless=None, engine='msedge'):
    """启动带持久化profile的浏览器上下文

    默认有头运行；设置环境变量 JAVSP_HEADLESS=1 可切到无头模式。

    Returns:
        (browser, context): browser为None时context即持久化上下文
    """
    if headless is None:
        headless = os.getenv('JAVSP_HEADLESS', '0').strip().lower() in ('1', 'true', 'yes')
    viewport = viewport or DEFAULT_VIEWPORT
    profile_dir = os.path.join(PLAYWRIGHT_PROFILE_ROOT, engine)
    os.makedirs(profile_dir, exist_ok=True)

    common = dict(
        headless=headless,
        proxy=proxy,
        locale='zh-CN',
        user_agent=user_agent,
        viewport=viewport,
        java_script_enabled=True,
    )
    if engine == 'firefox':
        try:
            return None, p.firefox.launch_persistent_context(profile_dir, **common)
        except TypeError:
            # 不同Playwright版本对持久化上下文参数的支持略有差异
            return None, p.firefox.launch_persistent_context(
                profile_dir, headless=headless, proxy=proxy)

    launch_args = ['--disable-blink-features=AutomationControlled', '--lang=zh-CN']
    if proxy is None:
        # 明确禁用代理，避免浏览器继承系统代理
        launch_args.append('--no-proxy-server')
    launch_args.extend(extra_args)
    common['args'] = launch_args

    last_error = None
    for attempt in range(3):
        channels = ('msedge', None) if engine == 'msedge' else (None,)
        for channel in channels:
            try:
                if channel:
                    return None, p.chromium.launch_persistent_context(
                        profile_dir, channel=channel, **common)
                return None, p.chromium.launch_persistent_context(profile_dir, **common)
            except Exception as e:
                last_error = e
                logger.debug(f'持久化profile启动失败(第{attempt+1}次, channel={channel}): {e}')
        if attempt < 2:
            time.sleep(3)

    # 重试无效：清理陈旧的Singleton锁（Windows下为普通文件）后最后再试一次
    logger.warning('持久化profile多次启动失败，清理陈旧锁后重试')
    for lock in glob.glob(os.path.join(profile_dir, 'Singleton*')):
        try:
            os.remove(lock)
        except OSError:
            pass
    if engine == 'msedge':
        try:
            return None, p.chromium.launch_persistent_context(
                profile_dir, channel='msedge', **common)
        except Exception as e:
            last_error = e
    try:
        return None, p.chromium.launch_persistent_context(profile_dir, **common)
    except Exception as e:
        logger.error(f'持久化profile启动最终失败: {e}')
        raise last_error or e


def close_context(browser, context):
    """关闭launch_context返回的会话"""
    if context is not None:
        try:
            context.close()
        except Exception:
            pass
    if browser is not None:
        try:
            browser.close()
        except Exception:
            pass
