"""WeChat Official Account public articles and portable offline media archives."""

from __future__ import annotations

import hashlib
import html
import re
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import requests
from bs4 import BeautifulSoup, Comment, Tag
from markdownify import markdownify

from ms_vendor.core.browser import BrowserRenderError, render_page_html
from .wechat_archive import save_archive
from .wechat_media import ArticleMedia, MEDIA, absolute
from ms_vendor.core.tasks import TaskContext
from ms_vendor.core.http import TIMEOUT, metadata_session, configure_proxy
from ms_vendor.platform_adapters.base import PlatformAdapter


class WechatAdapter(PlatformAdapter):
    platform_id = "wechat"
    name = "微信公众号"
    short_name = "公众号"
    description = "保存公众号正文、配图、视频和音频，生成本地 HTML 及 Markdown。"
    placeholder = "粘贴微信公众号文章链接，例如：https://mp.weixin.qq.com/s/..."
    folder_name = "微信公众号"
    accent = "#07c160"
    download_label = "保存离线文章"
    options: list[dict[str, Any]] = [
        {
            "id": "source_mode",
            "type": "select",
            "label": "文章抓取方式",
            "default": "http",
            "choices": [
                {"value": "browser", "label": "浏览器真实页面"},
                {"value": "http", "label": "直接请求页面（更快）"},
            ],
        }
    ]

    _url_pattern = re.compile(
        r"https?://mp\.weixin\.qq\.com/(?:s(?:/|\?)[^\s\"'<>]*|[^\s\"'<>]+)",
        re.IGNORECASE,
    )
    _noise_selectors = [
        "script",
        "style",
        "noscript",
        "svg",
        ".js_img_loading",
        ".js_insertlocalimg",
        ".js_preview_reward_wording",
        ".code-snippet__fix-copy-btn",
        ".js_video_channel_container",
        ".js_product_section",
        ".js_audio_area",
        ".reward_area",
        ".js_releved_list",
        ".original_area_primary",
        ".original_primary_card_tips",
        ".wx_profile_card_inner",
        ".js_ad_link",
        ".js_cover",
        ".js_img_placeholder",
    ]

    def __init__(self) -> None:
        self.session = metadata_session()
        self.session.headers["Accept"] = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"

    def can_handle(self, text: str) -> bool:
        return bool(self._url_pattern.search(html.unescape(text or "")))

    def _extract_url(self, text: str) -> str:
        match = self._url_pattern.search(html.unescape(text or ""))
        if not match:
            raise ValueError("没有识别到微信公众号文章链接")
        url = match.group(0).rstrip("。，,;；!！?？)]}")
        if urlparse(url).hostname != "mp.weixin.qq.com":
            raise ValueError("仅支持 mp.weixin.qq.com 的公众号文章")
        return url

    def parse(
        self,
        share_text: str,
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        source_url = self._extract_url(share_text)
        options = options or {}
        configure_proxy(self.session, options)
        source_mode = str(options.get("source_mode") or "http").lower()
        browser_error: Exception | None = None

        if source_mode != "http":
            try:
                rendered = render_page_html(source_url, proxy=options.get("proxy") or "")
                result = self._parse_html(
                    rendered.html,
                    source_url=source_url,
                    final_url=rendered.final_url,
                    media_urls=getattr(rendered, "media_urls", ()),
                )
                result.setdefault("warnings", []).insert(
                    0,
                    "已使用本机 Edge 浏览器加载真实页面；如遇验证请在弹出的窗口中完成后重试",
                )
                return result
            except Exception as exc:
                browser_error = exc

        try:
            result = self._parse_http(source_url)
        except Exception as http_error:
            if browser_error:
                raise ValueError(
                    f"浏览器抓取失败：{self._compact_error(browser_error)}；"
                    f"直接请求也失败：{http_error}"
                ) from http_error
            raise

        if browser_error:
            result.setdefault("warnings", []).insert(
                0,
                "浏览器抓取未成功，已回退直接请求；如页面内容不完整请重试或切换浏览器模式",
            )
            result["warnings"].append(self._compact_error(browser_error))
        return result

    def _parse_http(self, source_url: str) -> dict[str, Any]:
        try:
            response = self.session.get(
                source_url,
                timeout=TIMEOUT,
                allow_redirects=True,
            )
            if response.status_code in (401, 403):
                raise ValueError("微信需要登录或验证，请在浏览器中完成后重试")
            response.raise_for_status()
        except requests.RequestException as exc:
            raise ValueError(f"公众号文章加载失败（{type(exc).__name__}）") from exc
        return self._parse_html(
            response.content,
            source_url=source_url,
            final_url=str(response.url),
        )

    def _parse_html(
        self,
        page_html: str | bytes,
        *,
        source_url: str,
        final_url: str,
        media_urls: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        if isinstance(page_html, bytes):
            page_html = page_html.decode("utf-8", "replace")
        soup = BeautifulSoup(page_html, "html.parser")
        media = ArticleMedia(soup, final_url, self.session, media_urls)
        root = self._find_content_root(soup)
        if root is None and media.video_groups:
            root = soup.new_tag("article")
        if root is None:
            page_text = soup.get_text(" ", strip=True)
            if "环境异常" in page_text or "访问过于频繁" in page_text:
                raise ValueError("微信需要登录或验证，请在浏览器中完成后重试")
            raise ValueError("没有找到公众号正文，文章可能已删除或需要登录后访问")

        title = self._find_text(
            soup,
            ["#activity-name", ".rich_media_title"],
            meta_property="og:title",
        ) or "wechat-article"
        author = self._find_text(
            soup,
            ["#js_name", ".rich_media_meta_nickname"],
            meta_property="article:author",
        ) or "微信公众号"
        cover = media.image(self._find_meta(soup, "og:image"), "cover")
        # Standalone video articles can put their primary player above js_content.
        for node in reversed(soup.select("#js_video_page, #js_mp_video_container, #js_video_container")):
            if node is not root and root not in node.parents and node not in root.parents:
                root.insert(0, node.extract())
        template = self._convert_article(soup, root, media)
        media.remaining()
        assets = media.assets
        if not template.strip():
            if not assets:
                raise ValueError("正文转换结果为空，请确认链接是可公开访问的公众号文章")
            template = "见文末附件。\n"

        images = [asset for asset in assets if asset["type"] == "image"]
        return {
            "success": True,
            "platform": self.platform_id,
            "content_type": "article",
            "work_id": self._article_id(final_url),
            "title": title,
            "author": author,
            "cover": (cover or (images[0] if images else {})).get("preview_url"),
            "asset_count": len(assets),
            "assets": assets,
            "source_url": source_url,
            "final_url": final_url,
            "warnings": media.warnings,
            "_article": {
                "markdown": template,
                "html": root.decode_contents(),
                "missing": list(media.warnings),
                "images": [{k: a[k] for k in ("url", "filename", "placeholder")} for a in images],
            },
        }

    @staticmethod
    def _compact_error(error: Exception) -> str:
        if isinstance(error, BrowserRenderError):
            return str(error)
        return f"浏览器抓取失败：{error}"

    @staticmethod
    def _find_content_root(soup: BeautifulSoup) -> Tag | None:
        selectors = [
            "#js_content",
            ".rich_media_content",
            "#img-content",
            ".rich_media_area_primary_inner",
            "main .rich_media_content",
            "#js_video_page",
            "#js_mp_video_container",
            "#js_video_container",
            "[class*='rich_media_content']",
        ]
        for selector in selectors:
            node = soup.select_one(selector)
            if isinstance(node, Tag) and (node.get_text(" ", strip=True) or node.select_one(f"img,{MEDIA}")):
                return node

        best_node: Tag | None = None
        best_score = 0
        for node in soup.select("article, main, section, div"):
            if not isinstance(node, Tag) or not isinstance(node.attrs, dict):
                continue
            text = node.get_text(" ", strip=True)
            identity = f"{' '.join(node.get('class', []))} {node.get('id', '')}".lower()
            if len(text) < 80 or not re.search(
                r"content|article|rich_media|post|detail|body",
                identity,
            ):
                continue
            score = (
                len(text)
                + len(node.select("p")) * 120
                + len(node.select("img")) * 80
                + len(node.select("h1, h2, h3, h4, h5, h6")) * 60
            )
            if score > best_score:
                best_node = node
                best_score = score
        return best_node

    def _convert_article(self, soup: BeautifulSoup, root: Tag, media: ArticleMedia) -> str:
        for comment in root.find_all(string=lambda value: isinstance(value, Comment)):
            comment.extract()

        # A lazy wrapper may still be display:none and contain the only usable URL.
        resources = f"img, image, {MEDIA}"
        for node in self._usable_nodes(root, ", ".join(self._noise_selectors) + ", template, form, object"):
            if not self._is_usable_tag(node):
                continue
            if node.name in {"img", "image"} or (
                node.name not in {"script", "style", "template", "form", "object"}
                and (node.css.match(MEDIA) or node.select_one(resources))
            ):
                continue
            node.decompose()

        for node in self._usable_nodes(root, "*"):
            if not self._is_usable_tag(node):
                continue
            style = str(node.get("style") or "")
            hidden = (node.has_attr("hidden") or node.get("aria-hidden") == "true"
                      or re.search(r"display\s*:\s*none|visibility\s*:\s*hidden", style, re.I))
            backgrounds = re.findall(r"""url\(\s*['"]?([^'")\s]+)""", style, re.I)
            if hidden and not backgrounds and not node.select_one(resources) and node.name in (
                "div", "p", "span", "section"
            ) and not node.css.match(MEDIA):
                node.decompose()
                continue
            for value in backgrounds:
                node.insert_before(soup.new_tag("img", src=value, alt="背景图"))

        # Rendered markup can move the ID and poster onto an outer wrapper.
        # Prefer the inner player, but retain metadata when its src is a blob.
        for node in self._usable_nodes(root, MEDIA):
            if not self._is_usable_tag(node) or not any(p is root for p in node.parents):
                continue
            if node.name in {"div", "span", "section"}:
                if nested := node.select_one(MEDIA):
                    for key in ("data-mpvid", "data-vid", "data-cover", "data-coverurl", "poster",
                                "data-voiceid", "data-mediaid", "data-voice_encode_fileid",
                                "voice_encode_fileid", "data-audio-url", "data-video-url"):
                        if node.get(key) and not nested.get(key):
                            nested[key] = node[key]
                    continue
            media.replace_player(node, soup)

        for image in self._usable_nodes(root, "img, image, picture source"):
            if not self._is_usable_tag(image):
                continue
            srcset = str(image.get("data-srcset") or image.get("srcset") or "")
            sources = [image.get(k) for k in ("data-original", "data-src", "data-backsrc", "src", "href", "xlink:href")]
            sources += [part.split()[0] for part in reversed(srcset.split(",")) if part.strip()]
            urls = list(dict.fromkeys(u for val in sources if (u := absolute(val, media.page))))
            alt = str(image.get("alt") or image.get("data-alt") or "").strip()
            if not urls:
                image.replace_with(f"[{alt}]") if alt else image.decompose()
                continue
            asset = media.image(urls[0])
            asset["alternatives"] += [u for u in urls[1:] if u not in [asset["url"], *asset["alternatives"]]]
            image.name = "img"
            image.attrs = {"src": asset["placeholder"], "alt": alt or asset["label"]}

        self._normalize_code_blocks(root)
        allowed = {
            "p", "section", "article", "div", "span", "blockquote", "ul", "ol", "li", "hr", "br",
            "table", "thead", "tbody", "tfoot", "tr", "th", "td", "caption", "figcaption", "figure",
            "h1", "h2", "h3", "h4", "h5", "h6", "pre", "code", "em", "strong", "b", "i", "del",
            "sub", "sup", "u", "s", "mark", "img", "a",
        }
        for node in self._usable_nodes(root, "*"):
            if node.name not in allowed:
                node.unwrap()
            elif node.name == "a":
                href = str(node.get("href") or node.get("data-href") or node.get("data-link") or "")
                if not re.fullmatch(r"__WX_(AUDIO|VIDEO)_\d+__", href):
                    href = absolute(href, media.page)
                node.attrs = {"href": href} if href else {}
            elif node.name != "img":
                node.attrs = {}
        root.attrs = {}
        return self._post_process(markdownify(str(root), heading_style="ATX", bullets="-"))

    @staticmethod
    def _is_usable_tag(node: Any) -> bool:
        """BeautifulSoup can expose malformed tags with ``attrs=None``.

        Large, browser-rendered WeChat pages contain more framework markup than
        the small HTTP response.  Filtering those nodes keeps the adapter from
        crashing while still preserving every normal article element.
        """

        return isinstance(node, Tag) and isinstance(node.attrs, dict)

    @classmethod
    def _usable_nodes(cls, root: Tag, selector: str) -> list[Tag]:
        return [
            node
            for node in root.select(selector)
            if cls._is_usable_tag(node)
        ]

    @staticmethod
    def _normalize_code_blocks(root: Tag) -> None:
        selectors = (
            "pre, [class*='code-snippet'], [class*='highlight'], "
            "[class*='hljs'], [class*='language-'], [data-language], [data-lang]"
        )
        for candidate in list(root.select(selectors)):
            if candidate.name == "pre" or candidate.find_parent("pre"):
                continue
            text = candidate.get_text("\n", strip=False).strip("\n")
            if not text:
                continue
            fragment = BeautifulSoup("<pre><code></code></pre>", "html.parser")
            fragment.code.string = text
            candidate.replace_with(fragment.pre)

    @staticmethod
    def _post_process(markdown: str) -> str:
        output = str(markdown or "")
        output = re.sub(r"^[，,\s]*时长\s*\d{1,2}:\d{2}\s*$", "", output, flags=re.MULTILINE)
        output = re.sub(r"^▲上下滑动查看全文\s*$", "", output, flags=re.MULTILINE)
        output = re.sub(r"^\\\*\s+", "- ", output, flags=re.MULTILINE)
        output = re.sub(r"^【([^】]+)】\s*(.+)$", r"### 【\1】\n\2", output, flags=re.MULTILINE)
        output = re.sub(r"^【([^】]+)】$", r"### 【\1】", output, flags=re.MULTILINE)
        output = WechatAdapter._remove_empty_tables(output)
        output = re.sub(r"\n{3,}", "\n\n", output).strip()
        return output + "\n"

    @staticmethod
    def _remove_empty_tables(markdown: str) -> str:
        """Drop layout-only tables whose cells contain no readable content."""

        lines = str(markdown or "").splitlines()
        cleaned: list[str] = []
        index = 0
        while index < len(lines):
            if not lines[index].lstrip().startswith("|"):
                cleaned.append(lines[index])
                index += 1
                continue
            end = index
            while end < len(lines) and lines[end].lstrip().startswith("|"):
                end += 1
            table = lines[index:end]
            visible = re.sub(r"[\s|:\-]", "", "\n".join(table))
            if visible:
                cleaned.extend(table)
            index = end
        return "\n".join(cleaned)

    def download(
        self,
        parsed: dict[str, Any],
        output_dir: Path,
        options: dict[str, Any],
        task: TaskContext,
    ) -> Path:
        configure_proxy(self.session, {"proxy": getattr(getattr(task, "settings", None), "proxy", options.get("proxy"))})
        return save_archive(self.session, parsed, output_dir, task)

    @staticmethod
    def _find_meta(soup: BeautifulSoup, property_name: str) -> str:
        node = soup.select_one(f'meta[property="{property_name}"]')
        return str(node.get("content") or "").strip() if isinstance(node, Tag) else ""

    def _find_text(
        self,
        soup: BeautifulSoup,
        selectors: list[str],
        meta_property: str,
    ) -> str:
        for selector in selectors:
            node = soup.select_one(selector)
            if isinstance(node, Tag):
                value = re.sub(r"\s+", " ", node.get_text(" ", strip=True)).strip()
                if value:
                    return value
        return self._find_meta(soup, meta_property)

    @staticmethod
    def _article_id(url: str) -> str:
        parsed = urlparse(url)
        if parsed.path.startswith("/s/"):
            return parsed.path.rstrip("/").rsplit("/", 1)[-1]
        query = parse_qs(parsed.query)
        if query.get("mid"):
            return "-".join(query[key][0] for key in ("__biz", "mid", "idx") if query.get(key))
        return hashlib.sha256(url.encode()).hexdigest()[:20]
