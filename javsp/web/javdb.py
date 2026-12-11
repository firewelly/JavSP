"""从JavDB抓取数据"""
import os
import random
import re
import time
import logging
from urllib.parse import urljoin, urlsplit, urlunsplit

import lxml.html
from lxml import etree
import requests
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

from javsp.web.base import Request
from javsp.web.exceptions import *
from javsp.web.pwcommon import launch_context, close_context
from javsp.func import *
from javsp.avid import guess_av_type
from javsp.config import Cfg, CrawlerID
from javsp.datatype import MovieInfo, GenreMap


logger = logging.getLogger(__name__)
genre_map = GenreMap('data/genre_javdb.csv')
permanent_url = 'https://javdb.com'
MIRROR_URL = 'https://javdb582.com'


def _resolve_base_url():
    """根据 javdb_site 配置选择主站或镜像站；auto 时配置了代理用主站，否则用镜像"""
    site = Cfg().network.javdb_site
    if site == 'official':
        return permanent_url
    if site == 'mirror':
        return MIRROR_URL
    return permanent_url if Cfg().network.proxy_server is not None else MIRROR_URL


# JavDB 官方域名可能屏蔽部分地区 IP，因此 auto 模式在无代理时回退到国内镜像 javdb582.com
base_url = _resolve_base_url()

request = Request()
request.headers['Accept-Language'] = 'zh-CN,zh;q=0.9,zh-TW;q=0.8,en-US;q=0.7,en;q=0.6,ja;q=0.5'

USER_AGENT = (
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
    'AppleWebKit/537.36 (KHTML, like Gecko) '
    'Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0'
)

# 可用的浏览器引擎: Edge(优先) / Firefox / Chromium
# 均使用持久化profile + 有头模式，以便通过年龄确认与登录墙（可用 JAVSP_HEADLESS=1 强制无头）
_ENGINES = ('msedge', 'firefox', 'chromium')
_working_engine = None
# 供 parallel_crawler 计算线程等待时间：Playwright 需启动浏览器，且登录墙恢复最长等待30分钟
CRAWLER_TIMEOUT = 2400


def _candidate_engines() -> list:
    """返回本次尝试的浏览器引擎列表；auto 时优先使用上次成功的引擎"""
    configured = Cfg().network.javdb_browser
    engines = list(_ENGINES) if configured == 'auto' else [configured]
    if _working_engine in engines:
        engines.remove(_working_engine)
        engines.insert(0, _working_engine)
    return engines


INIT_SCRIPT = """
Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
window.chrome = window.chrome || { runtime: {} };
"""


def _launch_context(p, proxy, engine):
    """按引擎启动带持久化profile的有头会话"""
    browser, context = launch_context(p, proxy, user_agent=USER_AGENT, engine=engine)
    context.add_init_script(INIT_SCRIPT)
    return browser, context


def _get_proxy_settings():
    # 镜像站为国内可直连地址，不使用代理；主站通过 network.proxy_server 访问
    if base_url != permanent_url:
        return None
    proxy_url = Cfg().network.proxy_server
    if proxy_url is None:
        return None
    server = str(proxy_url)
    # Playwright 不支持 socks5h，统一降级为 socks5 交给浏览器处理。
    if server.startswith('socks5h://'):
        server = 'socks5://' + server[len('socks5h://'):]
    return {'server': server}


def _interactive_login(proxy):
    """弹出有头浏览器窗口停在登录页，等待用户手动登录javdb

    登录态保存到持久profile，之后的刮削自动携带；用户关闭窗口视为放弃。
    """
    with sync_playwright() as p:
        browser, context = launch_context(
            p, proxy, user_agent=USER_AGENT, engine='msedge', headless=False)
        try:
            page = context.pages[0] if context.pages else context.new_page()
            login_url = f'{base_url}/login'
            logger.info('JavDB: 检测到需要登录，已弹出浏览器窗口，请手动完成登录（完成后自动继续）')
            print('JavDB: 已弹出浏览器窗口，请在窗口中登录javdb（登录后自动继续刮削）')
            try:
                page.goto(login_url, wait_until='domcontentloaded', timeout=60000)
            except Exception as e:
                logger.debug(f'JavDB: 打开登录页失败: {e}')
            _dismiss_age_confirmation(page)
            logged_in = False
            # 最多等待30分钟，每3秒检查一次登录状态
            for _ in range(600):
                if page.is_closed():
                    break
                try:
                    if 'login' not in page.url and page.locator("a[href*='sign_out']").count() > 0:
                        logged_in = True
                        break
                except Exception:
                    pass
                page.wait_for_timeout(3000)
            if logged_in:
                logger.info('JavDB: 手动登录成功，继续抓取')
            else:
                logger.warning('JavDB: 登录窗口被关闭或超时，未能完成登录')
            return logged_in
        finally:
            close_context(browser, context)


def _normalize_actor_link(href):
    """将演员个人页链接归一化为javdb.com主站的绝对地址"""
    if not href:
        return None
    link = urljoin(permanent_url, href)
    # 相对链接已按实际访问的域名展开，无论当前使用主站还是镜像站，统一改回主站域名
    parts = urlsplit(link)
    host = urlsplit(permanent_url).netloc
    if parts.netloc and parts.netloc != host and 'javdb' in parts.netloc:
        link = urlunsplit((parts.scheme, host, parts.path, parts.query, parts.fragment))
    return link


def parse_actress_entries(node) -> list:
    """从「演員:」字段的节点中提取女优名和个人页链接（不含男优）

    JavDB的页面结构存在新旧两个版本，这里同时兼容:
    - 新版: 用a标签的class标记性别（actor-female / actor-male）
    - 旧版: 用♀/♂符号标记性别，符号位于演员链接之前或链接内部

    Args:
        node: 「演員:」对应的span节点

    Returns:
        [list]: [{'name': 女优名, 'link': 个人页绝对链接或None}, ...]
    """
    actors = node.xpath("a")
    if not actors:
        return []
    # 新版页面: 直接根据class判断性别
    classes = [i.get('class') or '' for i in actors]
    if any('actor-female' in i or 'actor-male' in i for i in classes):
        entries = []
        for actor, cls in zip(actors, classes):
            if 'actor-female' not in cls:
                continue
            name = actor.text_content().strip()
            if name:
                entries.append({'name': name, 'link': _normalize_actor_link(actor.get('href'))})
        return entries
    # 旧版页面: 按文档顺序遍历，记录每个演员链接之前最近出现的性别符号
    entries, gender = [], ''
    for elem in node.iter():
        if elem.tag in ('strong', 'b'):
            text = elem.text or ''
            if '♀' in text:
                gender = '♀'
            elif '♂' in text:
                gender = '♂'
        elif elem.tag == 'a':
            # 性别符号也可能被包在演员链接内部
            inner = elem.text_content()
            if '♀' in inner:
                cur = '♀'
            elif '♂' in inner:
                cur = '♂'
            else:
                cur = gender
            name = inner.replace('♀', '').replace('♂', '').strip()
            if cur == '♀' and name:
                entries.append({'name': name, 'link': _normalize_actor_link(elem.get('href'))})
    return entries


def _human_pace(page, low=2.0, high=5.0):
    """页间随机停顿：过快且规律的动作序列是反爬系统的典型特征"""
    time.sleep(random.uniform(low, high))


def _dismiss_age_confirmation(page):
    """自动通过年龄确认弹窗（持久化profile下cookie长期有效，通常只需一次）

    JavDB 的确认按钮为 `.over18-modal` 内的 `a.button.is-success`。
    """
    try:
        modal = page.locator('.over18-modal.is-active')
        if modal.count() == 0:
            return
        accept = modal.locator('a.button.is-success')
        if accept.count() > 0:
            accept.first.click(timeout=5000)
            try:
                page.wait_for_load_state('domcontentloaded', timeout=15000)
            except PlaywrightTimeoutError:
                pass
            page.wait_for_timeout(800)
            logger.debug('JavDB: 已自动通过年龄确认')
    except Exception as e:
        logger.debug(f'JavDB: 年龄确认处理失败: {e}')


def _wait_for_content(page, selectors=()):
    for selector in selectors:
        try:
            page.wait_for_selector(selector, timeout=15000)
            return
        except PlaywrightTimeoutError:
            continue


def _check_page_state(url, page):
    title = page.title()
    content = page.content()
    current_url = page.url

    if '/login' in current_url:
        raise CredentialError('JavDB: 当前页面被重定向到登录页，需要登录')
    if current_url.rstrip('/').endswith('/pay'):
        raise SitePermissionError(f"JavDB: 此资源被限制为仅VIP可见: '{url}'")
    if 'Attention Required! | Cloudflare' in title or 'cf-error-code' in content:
        raise SiteBlocked(f'JavDB: Cloudflare 拦截: {url}')
    if 'Just a moment...' in title:
        raise SiteBlocked(f'JavDB: Cloudflare 验证页: {url}')
    return content, current_url


def _page_to_html(url, page):
    content, current_url = _check_page_state(url, page)
    html = lxml.html.fromstring(content)
    html.make_links_absolute(current_url, resolve_base_href=True)
    return html, current_url


def get_html_wrapper(url, page, selectors=()):
    """使用 Playwright 打开页面并返回可 xpath 的 html"""
    for cnt in range(3):
        try:
            page.goto(url, wait_until='domcontentloaded', timeout=60000)
            break
        except PlaywrightTimeoutError:
            logger.debug(f'JavDB: 页面加载超时，尝试继续解析已加载内容: {url}')
            break
        except PlaywrightError as e:
            # 网络抖动时重试导航
            if cnt == 2:
                raise
            logger.debug(f'JavDB: 页面导航失败，正在重试 ({cnt+1}/3): {e}')
            page.wait_for_timeout(3000)
    try:
        page.wait_for_load_state('networkidle', timeout=10000)
    except PlaywrightTimeoutError:
        pass
    _wait_for_content(page, selectors)
    page.wait_for_timeout(1200)
    # 首次访问时可能有年龄确认弹窗，先通过再解析内容
    _dismiss_age_confirmation(page)
    # 网络缓慢时content()可能返回进行中的空文档或抛错，稍候重试
    for cnt in range(4):
        try:
            return _page_to_html(url, page)
        except (PlaywrightError, etree.ParserError) as e:
            logger.debug(f'JavDB: 读取页面内容失败，正在重试 ({cnt+1}/4): {e}')
            page.wait_for_timeout(3000)
    return _page_to_html(url, page)


def _partial_parse_from_search(movie: MovieInfo, html, index, detail_url):
    box = html.xpath("//a[@class='box']")[index]
    movie.url = detail_url
    movie.title = box.get('title')
    cover = box.xpath("div/img/@src")
    if cover:
        movie.cover = cover[0]
    score_tag = box.xpath("div[@class='score']/span/span")
    if score_tag and score_tag[0].tail:
        score_match = re.search(r'([\d.]+)分', score_tag[0].tail)
        if score_match:
            movie.score = "{:.2f}".format(float(score_match.group(1)) * 2)
    publish_date = box.xpath("div[@class='meta']/text()")
    if publish_date:
        movie.publish_date = publish_date[0].strip()


# JavDB将部分带数字前缀的厂商番号收录为去掉数字前缀的形式（如 300MIUM-1443 → MIUM-1443）
_SITE_SEARCH_ALIASES = {'300MIUM-': 'MIUM-'}


def _site_search_id(dvdid: str) -> str:
    """将文件名中的番号转换为JavDB站内实际使用的番号"""
    upper = dvdid.upper()
    for prefix, repl in _SITE_SEARCH_ALIASES.items():
        if upper.startswith(prefix):
            return repl + dvdid[len(prefix):]
    return dvdid


def _parse_once(movie: MovieInfo, search_url: str, search_id: str, engine: str):
    """使用指定的浏览器引擎抓取并解析"""
    with sync_playwright() as p:
        proxy = _get_proxy_settings()
        browser, context = _launch_context(p, proxy, engine)
        page = context.pages[0] if context.pages else context.new_page()
        try:
            # JavDB搜索番号时会有多个搜索结果，从中查找匹配番号的那个
            html, _ = get_html_wrapper(search_url, page, selectors=("a.box", "div.video-title"))
            ids = list(map(str.lower, html.xpath("//div[@class='video-title']/strong/text()")))
            movie_urls = html.xpath("//a[@class='box']/@href")
            match_count = len([i for i in ids if i == search_id.lower()])
            if match_count == 0:
                raise MovieNotFoundError(__name__, movie.dvdid, ids)
            if match_count > 1:
                # javdb偶有同番号的重复条目（数据质量问题），取第一个匹配项
                logger.warning(f"JavDB: '{search_id}' 存在{match_count}个完全匹配的搜索结果，取第一个")

            index = ids.index(search_id.lower())
            detail_url = movie_urls[index]
            if detail_url.startswith('/'):
                detail_url = urljoin(permanent_url, detail_url)

            _human_pace(page)
            try:
                html2, actual_url = get_html_wrapper(
                    detail_url,
                    page,
                    selectors=("img.video-cover", "nav.panel.movie-panel-info"),
                )
            except (SitePermissionError, CredentialError):
                _partial_parse_from_search(movie, html, index, detail_url)
                return

            container = html2.xpath("/html/body/section/div/div[@class='video-detail']")[0]
            info = container.xpath("//nav[@class='panel movie-panel-info']")[0]
            title = container.xpath("h2/strong[@class='current-title']/text()")[0]
            show_orig_title = container.xpath(
                "//a[contains(@class, 'meta-link') and not(contains(@style, 'display: none'))]"
            )
            if show_orig_title:
                ori_title = container.xpath("h2/span[@class='origin-title']/text()")
                if ori_title:
                    movie.ori_title = ori_title[0]
            cover = container.xpath("//img[@class='video-cover']/@src")[0]
            preview_pics = container.xpath("//a[@class='tile-item'][@data-fancybox='gallery']/@href")
            preview_video_tag = container.xpath("//video[@id='preview-video']/source/@src")
            if preview_video_tag:
                preview_video = preview_video_tag[0]
                if preview_video.startswith('//'):
                    preview_video = 'https:' + preview_video
                movie.preview_video = preview_video
            dvdid = info.xpath("div/span")[0].text_content()
            publish_date = info.xpath("div/strong[text()='日期:']")[0].getnext().text
            duration = info.xpath("div/strong[text()='時長:']")[0].getnext().text.replace('分鍾', '').strip()
            director_tag = info.xpath("div/strong[text()='導演:']")
            if director_tag:
                movie.director = director_tag[0].getnext().text_content().strip()
            av_type = guess_av_type(movie.dvdid)
            if av_type != 'fc2':
                producer_tag = info.xpath("div/strong[text()='片商:']")
            else:
                producer_tag = info.xpath("div/strong[text()='賣家:']")
            if producer_tag:
                movie.producer = producer_tag[0].getnext().text_content().strip()
            publisher_tag = info.xpath("div/strong[text()='發行:']")
            if publisher_tag:
                movie.publisher = publisher_tag[0].getnext().text_content().strip()
            serial_tag = info.xpath("div/strong[text()='系列:']")
            if serial_tag:
                movie.serial = serial_tag[0].getnext().text_content().strip()
            score_tag = info.xpath("//span[@class='score-stars']")
            if score_tag and score_tag[0].tail:
                score = re.search(r'([\d.]+)分', score_tag[0].tail).group(1)
                movie.score = "{:.2f}".format(float(score) * 2)
            genre_tags = info.xpath("//strong[text()='類別:']/../span/a")
            genre, genre_id = [], []
            for tag in genre_tags:
                pre_id = tag.get('href').split('/')[-1]
                genre.append(tag.text)
                genre_id.append(pre_id)
                # 判定影片有码/无码
                subsite = pre_id.split('?')[0]
                movie.uncensored = {'uncensored': True, 'tags': False}.get(subsite)
            actors_tag = info.xpath("//strong[text()='演員:']/../span")
            actress_links = parse_actress_entries(actors_tag[0]) if actors_tag else []
            actress = [i['name'] for i in actress_links]
            magnet = container.xpath("//div[@class='magnet-name column is-four-fifths']/a/@href")

            movie.dvdid = dvdid
            movie.url = actual_url.replace(base_url, permanent_url)
            movie.title = title.replace(dvdid, '').strip()
            movie.cover = cover
            movie.preview_pics = preview_pics
            movie.publish_date = publish_date
            movie.duration = duration
            movie.genre = genre
            movie.genre_id = genre_id
            movie.actress = actress
            movie.actress_links = actress_links or None
            movie.magnet = [i.replace('[javdb.com]', '') for i in magnet]
        finally:
            close_context(browser, context)


def parse_data(movie: MovieInfo):
    """从网页抓取并解析指定番号的数据

    遇到登录墙时：关闭当前抓取会话（释放profile锁），弹出有头浏览器窗口停在
    登录页等待用户手动登录，登录完成后自动重建会话继续抓取。
    Args:
        movie (MovieInfo): 要解析的影片信息，解析后的信息直接更新到此变量内
    """
    search_id = _site_search_id(movie.dvdid)
    search_url = f'{base_url}/search?q={search_id}&f=all'
    proxy = _get_proxy_settings()
    global _working_engine
    errors = []
    for engine in _candidate_engines():
        for attempt in range(3):
            try:
                _parse_once(movie, search_url, search_id, engine)
                _working_engine = engine
                return
            except CredentialError:
                # 登录墙：按配置弹出有头窗口等待手动登录，然后重试当前引擎
                if attempt == 2 or not Cfg().network.javdb_interactive_login:
                    raise
                if not _interactive_login(proxy):
                    raise
            except (PlaywrightError, SiteBlocked) as e:
                logger.warning(f"JavDB: 浏览器引擎 '{engine}' 抓取失败，尝试下一个引擎: {e}")
                errors.append(f'{engine}: {e}')
                break
    raise SiteBlocked("JavDB: 所有浏览器引擎均抓取失败: " + '; '.join(errors))


def _open_html(url: str, selectors=()):
    """用可用的浏览器引擎打开页面并返回可 xpath 的 html"""
    errors = []
    proxy = _get_proxy_settings()
    for engine in _candidate_engines():
        with sync_playwright() as p:
            browser = context = None
            try:
                browser, context = _launch_context(p, proxy, engine)
                page = context.pages[0] if context.pages else context.new_page()
                html, _ = get_html_wrapper(url, page, selectors)
                return html
            except (PlaywrightError, SiteBlocked) as e:
                logger.warning(f"JavDB: 浏览器引擎 '{engine}' 打开页面失败，尝试下一个引擎: {e}")
                errors.append(f'{engine}: {e}')
            finally:
                close_context(browser, context)
    raise SiteBlocked("JavDB: 所有浏览器引擎均抓取失败: " + '; '.join(errors))


def parse_clean_data(movie: MovieInfo):
    """解析指定番号的影片数据并进行清洗"""
    try:
        parse_data(movie)
        # 检查封面URL是否真的存在对应图片
        if movie.cover is not None:
            try:
                r = request.head(movie.cover)
                if r.status_code != 200:
                    movie.cover = None
            except requests.exceptions.RequestException as e:
                # 封面图床偶发超时不应导致整个刮削失败，保留封面地址交给下载环节重试
                logger.debug(f'JavDB: 封面地址检查失败，保留封面: {e}')
    except SiteBlocked:
        raise
        logger.error('JavDB: 可能触发了反爬虫机制，请稍后再试')
    if movie.genre_id and (not movie.genre_id[0].startswith('fc2?')):
        movie.genre_norm = genre_map.map(movie.genre_id)
        movie.genre_id = None   # 没有别的地方需要再用到，清空genre id（表明已经完成转换）


def collect_actress_alias(type=0, use_original=True):
    """
    收集女优的别名
    type: 0-有码, 1-无码, 2-欧美
    use_original: 是否使用原名而非译名，True-田中レモン，False-田中檸檬
    """
    import json
    import time
    import random

    actressAliasMap = {}

    actressAliasFilePath = "data/actress_alias.json"
    # 检查文件是否存在
    if not os.path.exists(actressAliasFilePath):
        # 如果文件不存在，创建文件并写入空字典
        with open(actressAliasFilePath, "w", encoding="utf-8") as file:
            json.dump({}, file)

    typeList = ["censored", "uncensored", "western"]
    page_url = f"{base_url}/actors/{typeList[type]}"
    while True:
        try:
            html = _open_html(page_url, selectors=("div.box.actor-box",))
            actors = html.xpath("//div[@class='box actor-box']/a")

            count = 0
            for actor in actors:
                count += 1
                actor_name = actor.xpath("strong/text()")[0].strip()
                actor_url = actor.xpath("@href")[0]
                # actor_url = f"https://javdb.com{actor_url}"  # 构造演员主页的完整URL

                # 进入演员主页，获取更多信息
                actor_html = _open_html(actor_url, selectors=("span.actor-section-name",))
                # 解析演员所有名字信息
                names_span = actor_html.xpath("//span[@class='actor-section-name']")[0]
                aliases_span_list = actor_html.xpath("//span[@class='section-meta']")
                aliases_span = aliases_span_list[0]

                names_list = [name.strip() for name in names_span.text.split(",")]
                if len(aliases_span_list) > 1:
                    aliases_list = [
                        alias.strip() for alias in aliases_span.text.split(",")
                    ]
                else:
                    aliases_list = []

                # 将信息添加到actressAliasMap中
                actressAliasMap[names_list[-1 if use_original else 0]] = (
                    names_list + aliases_list
                )
                print(
                    f"{count} --- {names_list[-1 if use_original else 0]}: {names_list + aliases_list}"
                )

                if count == 10:
                    # 将数据写回文件
                    with open(actressAliasFilePath, "r", encoding="utf-8") as file:
                        existing_data = json.load(file)

                    # 合并现有数据和新爬取的数据
                    existing_data.update(actressAliasMap)

                    # 将合并后的数据写回文件
                    with open(actressAliasFilePath, "w", encoding="utf-8") as file:
                        json.dump(existing_data, file, ensure_ascii=False, indent=2)

                    actressAliasMap = {}  # 重置actressAliasMap

                    print(
                        f"已爬取 {count} 个女优，数据已更新并写回文件:",
                        actressAliasFilePath,
                    )

                    # 重置计数器
                    count = 0

                time.sleep(max(1, 10 * random.random()))  # 随机等待 1-10 秒

            # 判断是否有下一页按钮
            next_page_link = html.xpath(
                "//a[@rel='next' and @class='pagination-next']/@href"
            )
            if not next_page_link:
                break  # 没有下一页，结束循环
            else:
                next_page_url = f"{next_page_link[0]}"
                page_url = next_page_url

        except SiteBlocked:
            raise

    with open(actressAliasFilePath, "r", encoding="utf-8") as file:
        existing_data = json.load(file)

    # 合并现有数据和新爬取的数据
    existing_data.update(actressAliasMap)

    # 将合并后的数据写回文件
    with open(actressAliasFilePath, "w", encoding="utf-8") as file:
        json.dump(existing_data, file, ensure_ascii=False, indent=2)

    print(f"已爬取 {count} 个女优，数据已更新并写回文件:", actressAliasFilePath)


if __name__ == "__main__":
    # collect_actress_alias()
    movie = MovieInfo('FC2-2735981')
    try:
        parse_clean_data(movie)
        print(movie)
    except CrawlerError as e:
        print(repr(e))
