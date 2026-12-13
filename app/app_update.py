"""检查软件本身有没有新版本（电脑版和安卓版共用）。

看 GitHub 上最新的发布（Release）。电脑版和安卓版不一定同时更新（比如 v2.1.1 只有安卓版变了），
按附件区分平台。只读取自有仓库稳定标签下的同名资产，附件版本不得高于标签。
  WanxiangDownloader-2.1.1-android.apk / WanxiangDownloader-2.1.0-windows-setup.exe / WanxiangDownloader-2.1.0-windows.zip

发布说明的格式约定（README「发布流程」里也写了）：

    ## 更新内容
    ### 新功能
    - 一条一行，可以用 **粗体** 和 `行内代码`
    - [电脑版] 只适用于电脑版的条目加这个前缀
    - [安卓版] 只适用于安卓版的
    ### 改进
    - …
    ### 修复
    - …

更新窗口按「新功能 / 改进 / 修复」分组显示，各端只显示自己的和通用的条目。格式不符时退回显示普通列表。
"""
import hashlib
import json
import os
import re
import urllib.error
import urllib.request
import urllib.parse
import tempfile
import time

from . import APP_VERSION, GITHUB_URL, PRODUCT, REPO

RELEASES_PAGE = f'{GITHUB_URL}/releases/latest'
_API = f'https://api.github.com/repos/{REPO}/releases/latest'
_VERSION = r'[0-9]+\.[0-9]+\.[0-9]+'
_TAG = re.compile('v' + _VERSION)
_ASSET = {
    'windows': re.compile(rf'{re.escape(PRODUCT)}-({_VERSION})-windows(?:-setup\.exe|\.zip)'),
    'android': re.compile(rf'{re.escape(PRODUCT)}-({_VERSION})-android\.apk'),
}
_PLATFORM_TAGS = {'windows': ('电脑版', 'Windows', 'PC', '桌面版'), 'android': ('安卓版', 'Android', '手机版')}
GROUPS = ('新功能', '改进', '修复')


def _norm(v):
    return tuple(int(x) for x in re.findall(r'\d+', v or ''))


def parse_notes(body, platform):
    """发布说明 → [{'title': '新功能', 'items': ['…', …]}, …]，只留这个平台的和通用的条目。
    没有按约定分组时返回一组没有标题的普通列表；什么都没有返回 []。"""
    lines = [line.rstrip() for line in (body or '').replace('\r\n', '\n').split('\n')]
    # 只看「## 更新内容」这一节（没有这一节就看全文）
    start = next((i for i, line in enumerate(lines) if re.match(r'##\s*更新内容', line.strip())), None)
    if start is not None:
        end = next((i for i in range(start + 1, len(lines)) if re.match(r'##\s+\S', lines[i].strip())
                    and not lines[i].strip().startswith('###')), len(lines))
        lines = lines[start + 1:end]
    mine = _PLATFORM_TAGS.get(platform, ())
    others = [t for p, tags in _PLATFORM_TAGS.items() if p != platform for t in tags]
    groups, plain = [], []
    cur = None
    skipping = False
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        m = re.match(r'###\s*(.+?)\s*#*$', line)
        if m:
            cur = {'title': m.group(1).strip(), 'items': []}
            groups.append(cur)
            skipping = False
            continue
        if re.match(r'#{1,2}\s', line):
            continue
        m = re.match(r'(?:[-*+•]|\d+[.、])\s+(.*)$', line)
        bullet = bool(m)
        text = (m.group(1) if m else line).strip()
        tag = re.match(r'[\[【(（]\s*([^\]】)）]{1,12})\s*[\]】)）]\s*[:：]?\s*(.*)$', text)
        if not bullet and skipping:
            continue                                # 被跳过的那一条的续行
        skipping = bool(tag and tag.group(1).strip() in others)
        if skipping:
            continue                                # 只适用于另一端的
        if tag and tag.group(1).strip() in mine:
            text = tag.group(2).strip()
        if not text:
            continue
        target = cur['items'] if cur is not None else plain
        if bullet or not target:
            target.append(text)
        else:
            target[-1] += ' ' + text                # 上一条的续行
    groups = [g for g in groups if g['items']]
    if groups:
        order = {t: i for i, t in enumerate(GROUPS)}
        groups.sort(key=lambda g: order.get(g['title'], len(order)))
        if plain:
            groups.insert(0, {'title': '', 'items': plain})
        return groups
    return [{'title': '', 'items': plain}] if plain else []


def parse_release(data, platform, current=APP_VERSION, *, portable=False):
    """从 GitHub API 返回的发布信息里找这个平台比 current 新的版本。没有新版返回 None。
    返回 {'version', 'page', 'download', 'notes', 'sections', 'published', 'size', 'digest', 'name'}：
    sections 是分好组的更新内容（见 parse_notes），published 发布时间（ISO 格式），
    size 安装包字节数，digest 安装包的 sha256（GitHub 给的，没有就是空），name 安装包文件名。"""
    tag = data.get('tag_name') or ''
    if not _TAG.fullmatch(tag) or data.get('draft') or data.get('prerelease'):
        return None
    page = f'{GITHUB_URL}/releases/tag/{tag}'
    if data.get('html_url') != page:
        return None
    rx = _ASSET[platform]
    best, asset = None, None
    for a in data.get('assets') or []:
        name = a.get('name') or ''
        if portable and (platform != 'windows' or not name.endswith('-windows.zip')):
            continue
        m = rx.fullmatch(name)
        if (not m or _norm(m.group(1)) > _norm(tag) or a.get('state', 'uploaded') != 'uploaded'
                or a.get('browser_download_url') != f'{GITHUB_URL}/releases/download/{tag}/{name}'):
            continue
        if platform == 'android' and not re.fullmatch('sha256:[0-9a-fA-F]{64}', a.get('digest') or ''):
            continue
        v = m.group(1)
        # 同一版本有安装包和压缩包时，优先给安装包
        if best is None or _norm(v) > _norm(best) or (v == best and a['name'].endswith('-setup.exe')):
            best, asset = v, a
    if not best or _norm(best) <= _norm(current):
        return None
    digest = asset.get('digest') or ''
    body = data.get('body') or ''
    return {'version': best, 'page': page, 'tag': tag,
            'download': asset.get('browser_download_url') or '', 'notes': body[:4000],
            'sections': parse_notes(body, platform), 'published': data.get('published_at') or '',
            'size': int(asset.get('size') or 0), 'digest': digest[7:].lower() if re.fullmatch('sha256:[0-9a-fA-F]{64}', digest) else '',
            'name': asset.get('name') or ''}


class _ReleaseRedirect(urllib.request.HTTPRedirectHandler):
    """Only allow the HTTPS redirects used by GitHub release assets."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        url = urllib.parse.urlsplit(newurl)
        if (req.full_url == _API or url.scheme != 'https'
                or url.netloc not in ('github.com', 'release-assets.githubusercontent.com',
                                      'objects.githubusercontent.com', 'github-releases.githubusercontent.com')):
            raise RuntimeError('更新链接重定向到非授权地址，已停止下载')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _opener(proxy=''):
    """设置里填了 http(s) 代理就用它；没填（或者是 urllib 不支持的 socks 代理）跟随系统代理。"""
    if proxy and proxy.lower().startswith(('http://', 'https://')):
        return urllib.request.build_opener(_ReleaseRedirect(), urllib.request.ProxyHandler({'http': proxy, 'https': proxy}))
    return urllib.request.build_opener(_ReleaseRedirect())


def check(platform, current=APP_VERSION, timeout=10, proxy='', *, explain=False, portable=False):
    """联网检查。有新版返回 dict（见 parse_release），没有返回 None；网络错误会抛异常，调用方自己决定要不要提示。"""
    req = urllib.request.Request(_API, headers={'User-Agent': 'WanxiangDownloader-update-check',
                                                'Accept': 'application/vnd.github+json'})
    try:
        response = _opener(proxy).open(req, timeout=timeout)
    except urllib.error.HTTPError as err:
        err.close()
        if err.code == 429 or (err.code == 403 and (err.headers or {}).get('X-RateLimit-Remaining') == '0'):
            raise RuntimeError('GitHub 更新请求已达限额，请稍后重试或在项目发布页查看。') from err
        raise
    with response as r:
        if r.geturl() != _API:
            raise RuntimeError('更新源已重定向，已停止检查')
        data = json.load(r)
    selected = parse_release(data, platform, current, portable=portable)
    # A desktop-only release must never point the Android installation flow to
    # a CI artifact, a debug build or a different application ID.
    if (explain and platform == 'android' and not selected
            and parse_release(data, 'windows', current='0.0.0')
            and not parse_release(data, 'android', current='0.0.0')):
        return {'version': '', 'message': '本次发布未提供可更新的 Android 正式包，请继续使用当前版本'}
    return selected


def _sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest().lower()


def valid_installer(rel, platform='windows', *, portable=False):
    """只接受本仓库里与目标系统、版本和 SHA-256 匹配的安装文件。"""
    if platform not in _ASSET or (portable and platform != 'windows'):
        return False
    name, tag = rel.get('name') or '', rel.get('tag') or ''
    match = _ASSET[platform].fullmatch(name)
    suffix = '-android.apk' if platform == 'android' else ('-windows.zip' if portable else '-setup.exe')
    return bool(match and name.endswith(suffix) and _TAG.fullmatch(tag)
                and _norm(APP_VERSION) < _norm(match.group(1)) <= _norm(tag)
                and rel.get('version') == match.group(1)
                and rel.get('page') == f'{GITHUB_URL}/releases/tag/{tag}'
                and rel.get('download') == f'{GITHUB_URL}/releases/download/{tag}/{name}'
                and re.fullmatch('[0-9a-f]{64}', rel.get('digest') or ''))


def download_installer(rel, folder, progress=None, cancelled=None, timeout=60, proxy='', *, platform='windows', portable=False):
    """双端应用内更新：把安装包下载到 folder，核对 GitHub 给出的 sha256，返回文件路径。
    没有校验值、或者校验不通过，一律抛异常并删掉文件——来路说不清的安装包绝不运行。
    之前已经下载好、校验也对得上的（下载完选了「稍后安装」）直接用，不重新下载。取消时抛 InterruptedError。"""
    if not valid_installer(rel, platform, portable=portable):
        raise RuntimeError('这个版本没有可以直接安装的安装包，请到下载页下载')
    expected = int(rel.get('size') or 0)
    if not 0 < expected <= 1024 ** 3:
        raise RuntimeError('安装包大小无效，请重新检查版本')
    if cancelled and cancelled():
        raise InterruptedError('已取消')
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, re.sub(r'[^\w.\-]', '_', rel['name']))
    def check_cancel():
        if cancelled and cancelled():
            raise InterruptedError('已取消')

    if os.path.lexists(path):
        if (not os.path.islink(path) and os.path.isfile(path) and os.path.getsize(path) == expected
                and _sha256(path) == rel['digest']):
            check_cancel()
            if progress:
                progress(1.0)
            check_cancel()
            return path
        os.unlink(path)
    check_cancel()
    h = hashlib.sha256()
    req = urllib.request.Request(rel['download'], headers={'User-Agent': 'WanxiangDownloader-update'})
    part = None
    try:
        with _opener(proxy).open(req, timeout=timeout) as r:
            check_cancel()
            if r.status != 200 or int(r.headers.get('Content-Length', expected)) != expected:
                raise RuntimeError('服务器返回的安装包大小与发布记录不一致')
            done, last = 0, None
            with tempfile.NamedTemporaryFile(prefix=rel['name'] + '.', suffix='.part', dir=folder, delete=False) as f:
                part = f.name
                while chunk := r.read(256 * 1024):
                    check_cancel()
                    done += len(chunk)
                    if done > expected:
                        raise RuntimeError('安装包超过发布记录的大小')
                    f.write(chunk)
                    h.update(chunk)
                    now = time.monotonic()
                    if progress and (last is None or now - last >= 0.08 or done == expected):
                        progress(done / expected)
                        last = now
                    check_cancel()
        if done != expected or h.hexdigest().lower() != rel['digest']:
            raise RuntimeError('安装包 SHA256 校验不通过，已停止安装。请重试。')
        check_cancel()
        os.replace(part, path)
        part = None
        return path
    finally:
        if part:
            try:
                os.unlink(part)
            except FileNotFoundError:
                pass
