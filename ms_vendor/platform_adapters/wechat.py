"""WeChat Official Account article to Markdown adapter."""

from __future__ import annotations

import html
import re
import time
from copy import copy
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup, Tag
from markdownify import markdownify

from ms_vendor.core.browser import BrowserRenderError, RenderedPage, render_page_html
from ms_vendor.core.files import guess_extension, platform_output_dir, safe_filename, unique_path
from ms_vendor.core.tasks import TaskContext
from ms_vendor.platform_adapters.base import PlatformAdapter


class WechatAdapter(PlatformAdapter):
    platform_id = "wechat"
    name = "微信公众号"
    short_name = "公众号"
    description = (
        "直接粘贴公众号文章链接，默认用 Edge 真实页面抽取正文；"
        "遇到登录/验证可在弹窗中完成，图片随后保存到本地。"
    )
    placeholder = "粘贴微信公众号文章链接，例如：https://mp.weixin.qq.com/s/..."
    folder_name = "微信公众号"
    accent = "#07c160"
    download_label = "保存 Markdown 文章"
    options: list[dict[str, Any]] = [
        {
            "id": "source_mode",
            "type": "select",
            "label": "文章抓取方式",
            "default": "browser",
            "choices": [
                {"value": "browser", "label": "浏览器真实页面（推荐）"},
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
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/143.0.0.0 Safari/537.36"
                ),
                "Accept": (
                    "text/html,application/xhtml+xml,application/xml;q=0.9,"
                    "image/avif,image/webp,*/*;q=0.8"
                ),
                "Accept-Language": "zh-CN,zh;q=0.9",
            }
        )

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
        # Keep the direct adapter API backwards compatible for scripts/tests
        # that do not pass UI options.  The desktop UI sends the recommended
        # browser mode explicitly.
        source_mode = str(options.get("source_mode") or "http").lower()
        browser_error: Exception | None = None

        if source_mode != "http":
            try:
                rendered = render_page_html(source_url)
                self._merge_browser_cookies(rendered)
                result = self._parse_html(
                    rendered.html,
                    source_url=source_url,
                    final_url=rendered.final_url,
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
                timeout=(10, 40),
                allow_redirects=True,
            )
            response.raise_for_status()
        except requests.RequestException as exc:
            raise ValueError(f"公众号文章加载失败：{exc}") from exc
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
    ) -> dict[str, Any]:
        soup = BeautifulSoup(page_html, "html.parser")
        root = self._find_content_root(soup)
        if root is None:
            page_text = soup.get_text(" ", strip=True)
            if "环境异常" in page_text or "访问过于频繁" in page_text:
                raise ValueError("微信限制了本次访问，请稍后重试或换一条文章链接")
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
        cover = self._find_meta(soup, "og:image")
        markdown_template, images, warnings = self._convert_article(
            copy(root),
            final_url,
        )
        if not markdown_template.strip():
            raise ValueError("正文转换结果为空，请确认链接是可公开访问的公众号文章")

        assets = []
        for index, image in enumerate(images, start=1):
            assets.append(
                {
                    "type": "image",
                    "index": index,
                    "url": image["url"],
                    "preview_url": image["url"],
                    "filename": image["filename"],
                    "source": "wechat_article",
                    "is_original": True,
                }
            )

        return {
            "success": True,
            "platform": self.platform_id,
            "content_type": "article",
            "work_id": self._article_id(final_url),
            "title": title,
            "author": author,
            "cover": cover or (images[0]["url"] if images else None),
            "asset_count": len(assets),
            "assets": assets,
            "source_url": source_url,
            "final_url": final_url,
            "warnings": warnings,
            "_article": {
                "markdown": markdown_template,
                "images": images,
            },
        }

    def _merge_browser_cookies(self, rendered: RenderedPage) -> None:
        for cookie in rendered.cookies:
            name = str(cookie.get("name") or "")
            value = str(cookie.get("value") or "")
            if not name:
                continue
            kwargs: dict[str, Any] = {}
            if cookie.get("domain"):
                kwargs["domain"] = cookie["domain"]
            if cookie.get("path"):
                kwargs["path"] = cookie["path"]
            self.session.cookies.set(name, value, **kwargs)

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
            "[class*='rich_media_content']",
        ]
        for selector in selectors:
            node = soup.select_one(selector)
            if isinstance(node, Tag) and node.get_text(" ", strip=True):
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

    def _convert_article(
        self,
        root: Tag,
        page_url: str,
    ) -> tuple[str, list[dict[str, str]], list[str]]:
        warnings: list[str] = []
        for selector in self._noise_selectors:
            for node in self._usable_nodes(root, selector):
                if node.name in {"img", "source"} and self._first_node_url(
                    node,
                    ["data-src", "data-original", "data-backsrc", "src"],
                    page_url,
                ):
                    continue
                node.decompose()

        for node in self._usable_nodes(root, "*"):
            if not self._is_usable_tag(node):
                continue
            style = str(node.get("style") or "").lower()
            hidden = (
                node.has_attr("hidden")
                or node.get("aria-hidden") == "true"
                or re.search(r"display\s*:\s*none|visibility\s*:\s*hidden", style)
            )
            # Some WeChat article templates keep a lazy image hidden until
            # their own script swaps the CDN URL.  Do not discard a sourced
            # image merely because its wrapper is currently hidden.
            if hidden and node.name in {"img", "source"}:
                if self._first_node_url(
                    node,
                    ["data-src", "data-original", "data-backsrc", "src"],
                    page_url,
                ):
                    continue
            if hidden:
                node.decompose()

        media_count = 0
        for node in self._usable_nodes(
            root, "iframe, video, audio, mpvoice, qqmusic, embed"
        ):
            if not self._is_usable_tag(node):
                continue
            source_url = self._first_node_url(
                node,
                ["src", "data-src", "data-mpvid", "data-url"],
                page_url,
            )
            if source_url:
                replacement = BeautifulSoup(
                    f'<p><a href="{html.escape(source_url)}">'
                    f"媒体内容：{html.escape(source_url)}</a></p>",
                    "html.parser",
                ).p
                node.replace_with(replacement)
            else:
                node.decompose()
            media_count += 1
        if media_count:
            warnings.append(f"检测到 {media_count} 个音视频内容，已降级为链接或忽略。")

        for anchor in self._usable_nodes(root, "a"):
            if not self._is_usable_tag(anchor):
                continue
            raw_href = (
                anchor.get("href")
                or anchor.get("data-href")
                or anchor.get("data-link")
                or ""
            )
            absolute = self._absolute_url(raw_href, page_url)
            if absolute:
                anchor["href"] = absolute
            elif anchor.get_text(strip=True):
                anchor.attrs.pop("href", None)
            else:
                anchor.decompose()

        self._normalize_code_blocks(root)
        images: list[dict[str, str]] = []
        for index, image in enumerate(self._usable_nodes(root, "img"), start=1):
            if not self._is_usable_tag(image):
                continue
            source_url = self._first_node_url(
                image,
                ["data-src", "data-original", "data-backsrc", "src"],
                page_url,
            )
            if not source_url or source_url.startswith("data:"):
                alt = str(image.get("alt") or "").strip()
                image.replace_with(f"[{alt}]") if alt else image.decompose()
                continue

            placeholder = f"__WX_IMG_{index:03d}__"
            extension = self._image_extension(source_url, str(image.get("data-type") or ""))
            filename = f"img-{index:03d}{extension}"
            image["src"] = placeholder
            image["alt"] = str(image.get("alt") or image.get("data-alt") or "").strip()
            for attribute in ["data-src", "data-original", "data-backsrc"]:
                image.attrs.pop(attribute, None)
            images.append(
                {
                    "placeholder": placeholder,
                    "url": source_url,
                    "filename": filename,
                }
            )

        converted = markdownify(
            str(root),
            heading_style="ATX",
            bullets="-",
            strip=["font"],
        )
        return self._post_process(converted), images, warnings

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

    @staticmethod
    def _ensure_image_references(
        markdown: str,
        relative_paths: list[str],
    ) -> tuple[str, list[str]]:
        """Keep downloaded images reachable when table conversion drops them."""

        output = str(markdown or "")
        missing = [path for path in relative_paths if path not in output]
        if not missing:
            return output, []
        lines = ["", "", "## 图片资源", ""]
        lines.extend(f"![图片]({path})" for path in missing)
        return output.rstrip() + "\n" + "\n".join(lines) + "\n", missing

    def download(
        self,
        parsed: dict[str, Any],
        output_dir: Path,
        options: dict[str, Any],
        task: TaskContext,
    ) -> Path:
        del options
        article = parsed.get("_article") or {}
        markdown_template = str(article.get("markdown") or "")
        images = article.get("images") or []
        if not markdown_template:
            raise ValueError("文章解析缓存已失效，请重新解析")

        target_root = platform_output_dir(output_dir, self.folder_name)
        date_dir = target_root / time.strftime("%Y-%m-%d")
        date_dir.mkdir(parents=True, exist_ok=True)
        base_name = safe_filename(parsed.get("title") or "wechat-article")
        markdown_path = unique_path(date_dir / f"{base_name}.md")
        asset_dir = date_dir / f"{markdown_path.stem}-assets"
        if images:
            asset_dir.mkdir(parents=True, exist_ok=True)

        replacements: dict[str, str] = {}
        relative_paths: list[str] = []
        source_url = parsed.get("final_url") or parsed.get("source_url") or ""
        task.update(open_path=str(date_dir), total_items=len(images) + 1)

        for position, image in enumerate(images, start=1):
            task.update(
                current=image["filename"],
                current_index=position,
                percent=int((position - 1) / max(len(images) + 1, 1) * 100),
            )
            try:
                response = self.session.get(
                    image["url"],
                    headers={"Referer": source_url},
                    timeout=(10, 50),
                )
                response.raise_for_status()
                extension = guess_extension(
                    str(response.url),
                    response.headers.get("Content-Type"),
                    Path(image["filename"]).suffix or ".jpg",
                )
                image_path = unique_path(
                    (asset_dir / image["filename"]).with_suffix(extension)
                )
                image_path.write_bytes(response.content)
                relative = f"{asset_dir.name}/{image_path.name}"
                replacements[image["placeholder"]] = relative
                relative_paths.append(relative)
                task.add_file(image_path)
            except Exception as exc:
                replacements[image["placeholder"]] = image["url"]
                task.add_warning(f"{image['filename']} 下载失败，Markdown 保留原图链接：{exc}")

        markdown = markdown_template
        for placeholder, replacement in replacements.items():
            markdown = markdown.replace(placeholder, replacement)
        title = str(parsed.get("title") or markdown_path.stem).strip()
        author = str(parsed.get("author") or "微信公众号").strip()
        source_link = str(parsed.get("final_url") or parsed.get("source_url") or "").strip()
        metadata = [
            f"# {title}",
            "",
            f"> 公众号：{author}  ",
        ]
        if source_link:
            metadata.append(f"> 原文：[{source_link}]({source_link})")
        metadata.extend(["", "---", ""])
        markdown = "\n".join(metadata) + markdown.lstrip()
        markdown, missing = self._ensure_image_references(markdown, relative_paths)
        if missing:
            task.add_warning(
                f"{len(missing)} 张图片原排版未保留图片节点，已追加到文末的“图片资源”小节。"
            )
        markdown_path.write_text(markdown, encoding="utf-8")
        task.add_file(markdown_path)
        task.update(percent=100, current=markdown_path.name)
        return date_dir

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
    def _absolute_url(raw_url: str, base_url: str) -> str:
        value = html.unescape(str(raw_url or "")).strip()
        if not value or value.startswith(("javascript:", "data:")):
            return ""
        return urljoin(base_url, value)

    def _first_node_url(
        self,
        node: Tag,
        attributes: list[str],
        page_url: str,
    ) -> str:
        for attribute in attributes:
            absolute = self._absolute_url(str(node.get(attribute) or ""), page_url)
            if absolute:
                return absolute
        return ""

    @staticmethod
    def _image_extension(url: str, data_type: str) -> str:
        media_type = data_type.lower()
        for candidate in ["png", "gif", "webp", "bmp", "svg", "jpeg", "jpg"]:
            if candidate in media_type:
                return ".jpg" if candidate == "jpeg" else f".{candidate}"
        return guess_extension(url, fallback=".jpg")

    @staticmethod
    def _article_id(url: str) -> str:
        parsed = urlparse(url)
        if parsed.path.startswith("/s/"):
            return parsed.path.rstrip("/").rsplit("/", 1)[-1]
        query = parse_qs_compat(parsed.query)
        return query.get("__biz") or query.get("mid") or "article"


def parse_qs_compat(query: str) -> dict[str, str]:
    from urllib.parse import parse_qs

    return {key: values[0] for key, values in parse_qs(query).items() if values}
