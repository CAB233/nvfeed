"""Server-side i18n dictionary and Accept-Language negotiation for the nvfeed dashboard."""

from __future__ import annotations

DASHBOARD_I18N: dict[str, dict[str, str]] = {
    "en": {
        "html_lang": "en",
        "locale": "en-US",
        "subtitle": "Software release tracker powered by nvchecker",
        "nav_json_all": "JSON All",
        "nav_json_index": "JSON Index",
        "nav_atom": "Atom Feed",
        "docs_toggle_title": "Usage & API Reference",
        "docs_close_title": "Close",
        "theme_to_dark": "Switch to dark mode",
        "theme_to_light": "Switch to light mode",
        "recent_title": "Recent Updates",
        "range_since_yesterday": "Since Yesterday",
        "range_today": "Today",
        "range_yesterday": "Yesterday",
        "range_3d": "Last 3 Days",
        "range_7d": "Last 7 Days",
        "range_30d": "Last 30 Days",
        "recent_tabs_label": "Filter recent updates by time range",
        "recent_empty_range": "No updates in this period.",
        "recent_collapse": "Collapse recent updates",
        "recent_expand": "Expand recent updates",
        "all_title": "All Packages",
        "col_package": "Package",
        "col_change": "Version",
        "col_version": "Version",
        "col_source": "Source",
        "col_tags": "Tags",
        "col_status": "Status",
        "col_detected": "Detected At",
        "col_checked": "Checked At",
        "col_endpoints": "Endpoints",
        "initial_tag": "(initial)",
        "empty_recent": "No release events recorded yet.",
        "empty_packages": "No packages tracked yet. Add packages to nvchecker.toml and run a check.",
        "no_match": "No packages match the current filters.",
        "search_placeholder": "Search packages by name, id, source, or tag...",
        "clear_search": "Clear search",
        "format_select_label": "Format",
        "format_json": "JSON",
        "format_rss": "RSS",
        "all_statuses": "All statuses",
        "status_ok": "ok",
        "status_stale": "stale",
        "status_error": "error",
        "status_pending": "pending",
        "copy_endpoint_json": "Copy JSON URL",
        "copy_endpoint_rss": "Copy RSS URL",
        "clear": "Clear",
        "copied": "Copied!",
        "copy_prompt": "Copy URL:",
        "tag_json_title": "Tag JSON subscription",
        "tag_feed_title": "Tag Atom feed",
        "docs_title": "Usage & API Reference",
        "docs_web_heading": "Web Buttons",
        "docs_btn_all": "Open the full JSON map of all tracked packages.",
        "docs_btn_index": "Open site metadata, package status stats, tags, and per-package endpoint URLs.",
        "docs_btn_atom": "Subscribe to the latest 50 release events across all packages.",
        "docs_btn_row": "Copy the single-package JSON or Atom feed URL.",
        "docs_api_heading": "HTTP API",
        "docs_col_endpoint": "Endpoint",
        "docs_col_desc": "Description",
        "docs_api_pkg": "JSON info for a single package.",
        "docs_api_all": "All packages keyed by ID.",
        "docs_api_index": "Site info, package status statistics, tags, and directory.",
        "docs_api_sub": "Filtered JSON via ?ids=, ?tag=, ?status=.",
        "docs_api_atom": "Atom feed of the latest 50 release events.",
        "docs_api_tag_feed": "Atom feed filtered by tag.",
        "docs_api_sub_feed": "Atom feed filtered via ?ids= (comma-separated IDs).",
        "footer_prefix": "Powered by",
        "footer_and": "&",
        "footer_suffix": "",
    },
    "zh": {
        "html_lang": "zh-CN",
        "locale": "zh-CN",
        "subtitle": "基于 nvchecker 的软件版本追踪服务",
        "nav_json_all": "全部 JSON",
        "nav_json_index": "索引 JSON",
        "nav_atom": "Atom 订阅",
        "docs_toggle_title": "使用说明与 API 文档",
        "docs_close_title": "关闭",
        "theme_to_dark": "切换到深色模式",
        "theme_to_light": "切换到浅色模式",
        "recent_title": "最近更新",
        "range_since_yesterday": "昨天至今",
        "range_today": "今天",
        "range_yesterday": "昨天",
        "range_3d": "近 3 天",
        "range_7d": "近 7 天",
        "range_30d": "近 30 天",
        "recent_tabs_label": "按时间筛选最近更新",
        "recent_empty_range": "该时间段暂无更新。",
        "recent_collapse": "收起最近更新",
        "recent_expand": "展开最近更新",
        "all_title": "全部软件包",
        "col_package": "软件包",
        "col_change": "版本变更",
        "col_version": "当前版本",
        "col_source": "来源",
        "col_tags": "标签",
        "col_status": "状态",
        "col_detected": "检测时间",
        "col_checked": "检查时间",
        "col_endpoints": "订阅接口",
        "initial_tag": "（初始）",
        "empty_recent": "暂无版本更新记录。",
        "empty_packages": "暂未追踪任何软件包，请在 nvchecker.toml 中添加并执行检查。",
        "no_match": "没有符合当前筛选条件的软件包。",
        "search_placeholder": "按名称、ID、来源或标签搜索...",
        "clear_search": "清空搜索",
        "format_select_label": "订阅形式",
        "format_json": "JSON",
        "format_rss": "RSS",
        "all_statuses": "全部状态",
        "status_ok": "正常",
        "status_stale": "陈旧",
        "status_error": "异常",
        "status_pending": "待检查",
        "copy_endpoint_json": "复制 JSON 链接",
        "copy_endpoint_rss": "复制 RSS 链接",
        "clear": "清空",
        "copied": "已复制",
        "copy_prompt": "复制链接：",
        "tag_json_title": "标签 JSON 订阅",
        "tag_feed_title": "标签 Atom 订阅",
        "docs_title": "使用说明与 API 文档",
        "docs_web_heading": "页面按钮说明",
        "docs_btn_all": "查看所有软件包的完整 JSON 字典。",
        "docs_btn_index": "查看站点信息、软件包状态统计、标签列表及各包接口地址。",
        "docs_btn_atom": "订阅全部软件包最近 50 条版本更新。",
        "docs_btn_row": "一键复制单个软件包的 JSON 或 Atom 订阅地址。",
        "docs_api_heading": "HTTP API 文档",
        "docs_col_endpoint": "路径",
        "docs_col_desc": "说明",
        "docs_api_pkg": "单个软件包信息的 JSON。",
        "docs_api_all": "按软件 ID 组织的全部软件包字典。",
        "docs_api_index": "站点信息、包状态统计、标签与包目录。",
        "docs_api_sub": "按 ?ids=、?tag=、?status= 条件筛选订阅。",
        "docs_api_atom": "全部软件包最近 50 条发布事件的 Atom 订阅源。",
        "docs_api_tag_feed": "按标签过滤的 Atom 订阅源。",
        "docs_api_sub_feed": "按 ?ids= 条件筛选的 Atom 订阅源（多个 ID 用逗号分隔）。",
        "footer_prefix": "由",
        "footer_and": "与",
        "footer_suffix": "驱动",
    },
}


def negotiate_language(accept_language: str | None) -> str:
    """Pick 'zh' or 'en' from an HTTP Accept-Language header using q-values."""
    if not accept_language:
        return "en"

    best_lang: str | None = None
    best_q = 0.0
    for item in accept_language.split(","):
        parts = [part.strip() for part in item.split(";") if part.strip()]
        if not parts:
            continue
        tag = parts[0].lower()
        q = 1.0
        for param in parts[1:]:
            if param.lower().startswith("q="):
                try:
                    q = float(param[2:].strip())
                except ValueError:
                    q = 0.0
                break
        if q <= 0.0:
            continue

        candidate: str | None = None
        if tag == "zh" or tag.startswith("zh-"):
            candidate = "zh"
        elif tag == "en" or tag.startswith("en-"):
            candidate = "en"

        if candidate is not None and q > best_q:
            best_lang = candidate
            best_q = q

    return best_lang or "en"


def format_pkg_count(lang: str, count: int) -> str:
    """Format the site-wide tracked project count label for the active language."""
    if lang == "zh":
        return f"正在追踪 {count} 个项目的版本更新"
    unit = "project" if count == 1 else "projects"
    return f"Tracking releases for {count} {unit}"
