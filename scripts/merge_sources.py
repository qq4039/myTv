#!/usr/bin/env python3
"""每日拉取中国区 IPTV 播放列表，合并去重后生成 mytv.txt / mytv.m3u8。"""

from __future__ import annotations

import re
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parent.parent

# 每个元素 = (来源名称, 候选地址列表)；依次尝试，取第一个拉取成功的地址。
# best-fan 的 README 写 master，仓库页面显示 main，因此两个分支都试。
PLAYLISTS = [
    (
        "best-fan/iptv-sources (央视)",
        [
            "https://raw.githubusercontent.com/best-fan/iptv-sources/master/cn_cctv.m3u8",
            "https://raw.githubusercontent.com/best-fan/iptv-sources/main/cn_cctv.m3u8",
        ],
    ),
    (
        "best-fan/iptv-sources (卫视)",
        [
            "https://raw.githubusercontent.com/best-fan/iptv-sources/master/cn_province.m3u8",
            "https://raw.githubusercontent.com/best-fan/iptv-sources/main/cn_province.m3u8",
        ],
    ),
    (
        "hujingguang/ChinaIPTV",
        [
            "https://raw.githubusercontent.com/hujingguang/ChinaIPTV/main/cnTV_AutoUpdate.m3u8",
        ],
    ),
    (
        "ssili126/tv (m3u)",
        [
            "https://raw.githubusercontent.com/ssili126/tv/main/itvlist.m3u",
        ],
    ),
    (
        "ssili126/tv (txt)",
        [
            "https://raw.githubusercontent.com/ssili126/tv/main/itvlist.txt",
        ],
    ),
]

URL_RE = re.compile(r"^(https?|rtmp|rtsp|udp)://", re.IGNORECASE)
TIMEOUT = 20
USER_AGENT = "Mozilla/5.0 (compatible; myTv-daily/1.0)"


def fetch(url: str) -> bytes:
    """拉取单个地址，失败重试一次。"""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    last_error: Exception | None = None
    for _ in range(2):
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                return response.read()
        except Exception as exc:  # noqa: BLE001 - 网络错误统一重试
            last_error = exc
    raise RuntimeError(f"拉取失败: {url} ({last_error})")


def fetch_first(candidates: list[str]) -> tuple[str, str]:
    errors: list[str] = []
    for url in candidates:
        try:
            raw = fetch(url)
        except RuntimeError as exc:
            errors.append(str(exc))
            continue
        for encoding in ("utf-8-sig", "utf-8", "gb18030"):
            try:
                return raw.decode(encoding), url
            except UnicodeDecodeError:
                continue
        return raw.decode("utf-8", errors="replace"), url
    raise RuntimeError("; ".join(errors))


def derive_name(url: str) -> str:
    parts = urlsplit(url)
    tail = unquote(parts.path.rstrip("/").split("/")[-1])
    if tail.lower().endswith((".m3u8", ".m3u", ".ts", ".flv", ".mp4")):
        tail = tail.rsplit(".", 1)[0]
    return tail or parts.hostname or "channel"


def sanitize_name(name: str, url: str) -> str:
    cleaned = re.sub(r"\s+", " ", name.replace(",", " ").replace("#", " ")).strip()
    return cleaned[:60] or derive_name(url)


def parse_txt_line(line: str) -> tuple[str, str]:
    """兼容 DIYP/TVBox 的 name,url 与 name#url 两种纯文本格式。"""
    candidates: list[tuple[str, str]] = []
    for separator in (",", "#"):
        if separator not in line:
            continue
        parts = [part.strip() for part in line.split(separator)]
        for index in range(len(parts) - 1, -1, -1):
            if URL_RE.match(parts[index]):
                name = separator.join(parts[:index]).strip()
                candidates.append((name, parts[index]))
                break
    if URL_RE.match(line):
        candidates.append(("", line.strip()))
    if not candidates:
        return "", ""
    name, url = candidates[0]
    return name or derive_name(url), url


def parse_entries(text: str) -> list[tuple[str, str]]:
    lines = [line.strip() for line in text.splitlines()]
    is_m3u = any(line.upper().startswith("#EXTM3U") for line in lines[:5])
    entries: list[tuple[str, str]] = []
    pending_name = ""

    if is_m3u:
        for line in lines:
            if not line:
                continue
            if line.upper().startswith("#EXTINF"):
                _, separator, tail = line.partition(",")
                pending_name = tail.strip() if separator else ""
                continue
            if line.startswith("#"):
                continue
            url = line.strip().strip("\"'")
            if URL_RE.match(url):
                entries.append((pending_name or derive_name(url), url))
                pending_name = ""
    else:
        for line in lines:
            if not line or line.startswith("#"):
                continue
            name, url = parse_txt_line(line)
            if url:
                entries.append((name, url))
    return entries


def normalize_url(url: str) -> str:
    """统一 protocol/host 大小写，作为去重键；保留 query。"""
    cleaned = url.strip().strip("\"'")
    parts = urlsplit(cleaned)
    if parts.scheme and parts.netloc:
        query = f"?{parts.query}" if parts.query else ""
        return f"{parts.scheme.lower()}://{parts.netloc.lower()}{parts.path or '/'}{query}"
    return cleaned


def main() -> int:
    entries: list[tuple[str, str]] = []
    seen: set[str] = set()

    for source, candidates in PLAYLISTS:
        try:
            text, used_url = fetch_first(candidates)
        except RuntimeError as exc:
            print(f"[WARN] {source}: {exc}", file=sys.stderr)
            continue
        parsed = parse_entries(text)
        added = 0
        for name, url in parsed:
            key = normalize_url(url)
            if not key or key in seen:
                continue
            seen.add(key)
            entries.append((sanitize_name(name, url), url.strip()))
            added += 1
        print(f"[OK] {source}: 解析 {len(parsed)} 条，新增 {added} 条 <- {used_url}")

    if not entries:
        print("[ERROR] 三个来源均未拿到有效频道，终止以免覆盖旧文件。", file=sys.stderr)
        return 1

    stamp = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S %z")
    m3u_lines = ["#EXTM3U", f"# 生成时间: {stamp}"]
    for name, url in entries:
        m3u_lines.append(f"#EXTINF:-1,{name}")
        m3u_lines.append(url)
    txt_lines = [f"{name},{url}" for name, url in entries]

    (ROOT / "mytv.m3u8").write_text("\n".join(m3u_lines) + "\n", encoding="utf-8")
    (ROOT / "mytv.txt").write_text("\n".join(txt_lines) + "\n", encoding="utf-8")
    print(f"[DONE] 合并去重后共 {len(entries)} 条 -> mytv.m3u8 / mytv.txt")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
