from dataclasses import asdict, dataclass, replace
from html import unescape
import json
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
from threading import Event
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, urlopen

from .pipeline import Options
from .progress import Measure, Report, emit, measure, parse_measure
from .runtime import StudyError, command, json_bytes, key
from .workspace import Workspace

LIMIT = 100
MEDIA = {".mp4", ".m4v", ".mkv", ".mov", ".webm", ".wav", ".mp3",
         ".flac", ".m4a", ".aac", ".ogg", ".ts", ".avi", ".opus"}


@dataclass(frozen=True)
class Entry:
    locator: str
    title: str


@dataclass(frozen=True)
class Collection:
    id: str
    title: str
    entries: tuple[Entry, ...]


@dataclass(frozen=True)
class LinkPreview:
    title: str
    entries: tuple[Entry, ...]
    default: Entry | None = None
    current_part: int | None = None
    collection: Collection | None = None
    warning: str = ""


def web_url(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        url = urlsplit(value)
        return url.scheme in {"http", "https"} and bool(url.hostname) and url.username is None \
            and url.password is None and not any(char.isspace() for char in value)
    except ValueError:
        return False


def local_entries(paths: list[str]) -> list[Entry]:
    entries = {}
    for value in paths:
        path = Path(value).resolve()
        if not path.exists():
            raise StudyError(f"找不到本地路径：{path}")
        if path.is_file() and path.suffix.lower() not in MEDIA:
            raise StudyError(f"不支持的本地媒体格式：{path.name}")
        candidates = sorted(path.rglob("*")) if path.is_dir() else [path]
        for item in candidates:
            if item.suffix.lower() in MEDIA and item.is_file():
                entries[item.resolve()] = Entry(str(item.resolve()), item.name)
    return list(entries.values())


def sidecar(path: Path, language: str, *, source: bool) -> Path | None:
    stems = [f"{path.stem}.{language}"]
    if source:
        stems.append(path.stem)
    return next((candidate for stem in stems for suffix in (".srt", ".vtt")
                 if (candidate := path.with_name(stem + suffix)).is_file()), None)


def invoke(action: str, url: str, folder: Path, cancel: Event, source: str = "auto",
           target: str = "zh-Hans", progress: Measure | None = None) -> dict:
    args = [sys.executable]
    if not getattr(sys, "frozen", False):
        args += ["-m", "video2corpus"]
    command([*args, "_online", action, url, str(folder), source, target], cancel, "网络媒体处理失败",
            on_line=parse_measure(progress))
    return json.loads((folder / "online.json").read_bytes())


def inspect_link(url: str, cancel: Event) -> list[Entry]:
    if not web_url(url):
        raise StudyError("请输入有效的 HTTP 或 HTTPS 链接")
    with TemporaryDirectory(prefix="videostudy-links-") as temp:
        info = invoke("inspect", url, Path(temp), cancel)
    return [Entry(**item) for item in info["entries"]]


def bilibili_video(url: str) -> tuple[str, str | None] | None:
    parts = urlsplit(url)
    if parts.hostname in {"www.bilibili.com", "m.bilibili.com", "bilibili.com"}:
        match = re.fullmatch(r"/video/((?i:BV)[a-zA-Z0-9]+|av[0-9]+)/?", parts.path)
        if match:
            return match[1], parse_qs(parts.query, keep_blank_values=True).get("p", [None])[-1]
    return None


def canonical_link(url: str) -> str:
    ref = bilibili_video(url)
    if ref:
        video, page = ref
        page = page.lstrip("0") if page and page.isascii() and page.isdecimal() else ""
        return f"https://www.bilibili.com/video/{video}" + (f"?p={page}" if page else "")
    parts = urlsplit(url)
    return parts._replace(fragment="").geturl()


def entry_key(entry: Entry) -> str:
    url = entry.locator
    if not web_url(url):
        return url
    return canonical_link(url).removesuffix("?p=1") if bilibili_video(url) else canonical_link(url)


def preview_link(url: str, cancel: Event) -> LinkPreview:
    if not web_url(url):
        raise StudyError("请输入有效的 HTTP 或 HTTPS 链接")
    with TemporaryDirectory(prefix="videostudy-preview-") as temp:
        data = invoke("preview", url, Path(temp), cancel)
    collection = data["collection"]
    return LinkPreview(
        title=data["title"], entries=tuple(Entry(**item) for item in data["entries"]),
        default=Entry(**data["default"]) if data["default"] else None, current_part=data["current_part"],
        collection=(Collection(collection["id"], collection["title"],
                               tuple(Entry(**item) for item in collection["entries"])) if collection else None),
        warning=data["warning"],
    )


def bilibili_metadata(video: str) -> dict:
    query = {"aid": video[2:]} if video.startswith("av") else {"bvid": video}
    request = Request("https://api.bilibili.com/x/web-interface/view?" + urlencode(query),
                      headers={"Referer": "https://www.bilibili.com/", "User-Agent": "Mozilla/5.0"})
    try:
        with urlopen(request, timeout=10) as response:
            data = json.loads(response.read(4 * 1024 * 1024))
    except (OSError, ValueError) as error:
        raise StudyError("Bilibili 元数据查询失败") from error
    if not isinstance(data, dict) or data.get("code") != 0 or not isinstance(data.get("data"), dict):
        raise StudyError("Bilibili 未返回可用的视频元数据")
    return data["data"]


def requested_part(requested: str | None) -> int:
    if requested is None:
        return 1
    digits = requested.lstrip("0")
    if not re.fullmatch(r"[0-9]{1,6}", digits):
        raise StudyError("无效的分 P 参数；请指定正整数")
    return int(digits)


def preview_from_bilibili(data: dict, requested: str | None) -> LinkPreview:
    title, bvid, pages = data.get("title"), data.get("bvid"), data.get("pages")
    if (not isinstance(title, str) or not valid_bvid(bvid) or not isinstance(pages, list) or not pages
            or any(not isinstance(page, dict) or page.get("page") != i for i, page in enumerate(pages, 1))):
        raise StudyError("Bilibili 未返回完整的分 P 信息")
    part = requested_part(requested)
    if part > len(pages):
        raise StudyError(f"指定的 P{part} 不存在；当前视频共 {len(pages)} P")
    base = f"https://www.bilibili.com/video/{bvid}"
    parts = tuple(Entry(f"{base}?p={i}" if len(pages) > 1 else base,
                        f'{title} · P{i} {page.get("part") or ""}'.strip() if len(pages) > 1 else title)
                  for i, page in enumerate(pages, 1))
    collection = None
    warning = ""
    season = data.get("ugc_season")
    if season is not None:
        if isinstance(season, dict) and season.get("id") and isinstance(season.get("title"), str):
            episodes = {}
            sections = season.get("sections")
            for section in sections if isinstance(sections, list) else []:
                listing = section.get("episodes") if isinstance(section, dict) else None
                for episode in listing if isinstance(listing, list) else []:
                    if not isinstance(episode, dict) or not valid_bvid(episode.get("bvid")):
                        continue
                    video = episode["bvid"]
                    episodes.setdefault(video, Entry(f"https://www.bilibili.com/video/{video}",
                                                    str(episode.get("title") or video)))
            if episodes:
                collection = Collection(str(season["id"]), season["title"], tuple(episodes.values()))
                if isinstance(season.get("ep_count"), int) and season["ep_count"] > len(episodes):
                    warning = "平台只返回了部分合集条目"
        if collection is None:
            warning = "合集信息未确认"
    return LinkPreview(title, parts, parts[part - 1], part, collection, warning)


def valid_bvid(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"BV[0-9A-Za-z]+", value) is not None


def materialize(entry: Entry, defaults: Options, root: Path, cancel: Event, report: Report | None = None) -> Options:
    if not web_url(entry.locator):
        path = Path(entry.locator)
        target = defaults.target_subtitle or sidecar(path, defaults.target_language, source=False)
        source = defaults.subtitle or sidecar(path, defaults.source_language, source=True)
        return replace(defaults, input=path, subtitle=source if source != target else None, target_subtitle=target)
    with Workspace.open(root.resolve(), cancel) as workspace:
        from importlib.metadata import PackageNotFoundError, version
        try:
            downloader = version("yt-dlp")
        except PackageNotFoundError as error:
            raise StudyError('网络功能需要安装 Video2Corpus 的 [online] 扩展。') from error
        signature = key("network-v2", downloader, entry.locator, defaults.source_language,
                        defaults.target_language)

        def acquire(folder: Path) -> None:
            invoke("download", entry.locator, folder, cancel, defaults.source_language, defaults.target_language,
                   measure(report, "download"))

        folder, _ = workspace.stage(signature, ("online.json", "media", "source.srt", "target.srt"), acquire)
        info = json.loads((folder / "online.json").read_bytes())
        return replace(defaults, input=folder / "media", display_title=info["title"],
                       source_language=defaults.source_language if defaults.source_language != "auto"
                       else info["source_language"],
                       subtitle=defaults.subtitle or (folder / "source.srt" if info["source"] else None),
                       target_subtitle=defaults.target_subtitle or (folder / "target.srt" if info["target"] else None))


def entries_from_info(info: dict, url: str) -> list[dict[str, str]]:
    entries = {}
    records = info.get("entries")
    for record in ([info] if records is None else records):
        if not record:
            continue
        locator = (record.get("webpage_url") or url) if records is None else (
            record.get("webpage_url") or record.get("url")
        )
        if isinstance(locator, str) and web_url(locator):
            locator = canonical_link(locator)
            page = parse_qs(urlsplit(locator).query).get("p", [""])[-1]
            fallback = f'{info.get("title") or "Bilibili"} · P{page}' if page and records is not None else locator
            title = record.get("title")
            entries.setdefault(locator, {"locator": locator,
                                         "title": title if isinstance(title, str) and title
                                         and not web_url(title) else fallback})
    if not entries:
        raise StudyError("该链接没有可处理的视频，或平台未返回可用条目")
    if len(entries) > LIMIT:
        raise StudyError(f"该合集超过 {LIMIT} 个条目；请分批粘贴视频链接")
    return list(entries.values())


def matching_track(tracks: dict, language: str) -> str | None:
    def normalize(tag: str) -> str:
        tag = tag.lower().replace("_", "-").removeprefix("ai-")
        return {"jp": "ja", "zh-cn": "zh-hans", "zh": "zh-hans", "zh-tw": "zh-hant"}.get(tag, tag)
    requested = normalize(language)
    ranked = [(normalize(tag) != requested, tag) for tag in tracks
              if normalize(tag) == requested or ("-" not in requested and normalize(tag).startswith(requested + "-"))]
    return min(ranked)[1] if ranked else None


def subtitle_file(downloader, info: dict, language: str, path: Path) -> bool:
    from .export import srt
    from yt_dlp.utils import YoutubeDLError
    for tracks in (info.get("subtitles") or {}, info.get("automatic_captions") or {}):
        selected = matching_track(tracks, language)
        if selected is None:
            continue
        formats = {item.get("ext"): item for item in tracks[selected]}
        item = next((formats[ext] for ext in ("srt", "vtt", "json") if ext in formats), None)
        if not item:
            continue
        try:
            text = item.get("data")
            if text is None:
                from yt_dlp.networking import Request
                with downloader.urlopen(Request(item["url"], headers=item.get("http_headers"))) as response:
                    text = response.read(8 * 1024 * 1024 + 1).decode("utf-8-sig")
            if len(text) > 8 * 1024 * 1024:
                continue
            if item["ext"] == "json":
                rows = [(round(cue["from"] * 1000), round(cue["to"] * 1000),
                         " ".join(str(cue["content"]).splitlines())) for cue in json.loads(text)["body"]]
            else:
                from .subtitles import parse
                cues, _ = parse(text, vtt=item["ext"] == "vtt")
                rows = [(cue.start_ms, cue.end_ms, cue.text if item["ext"] == "vtt" else unescape(cue.text))
                        for cue in cues]
        except (YoutubeDLError, ValueError, TypeError, KeyError, OSError):
            continue
        if rows:
            path.write_text(srt(rows), encoding="utf-8")
            return True
    return False


def worker(action: str, url: str, directory: str, source: str, target: str) -> None:
    try:
        from yt_dlp import YoutubeDL
    except ImportError as error:
        raise StudyError("网络功能需要安装 Video2Corpus 的 [online] 扩展。") from error
    from yt_dlp.utils import DownloadError
    folder = Path(directory)
    if not web_url(url):
        raise StudyError("Invalid online media URL")
    if action not in {"inspect", "download", "preview"}:
        raise StudyError("Invalid online media action")
    reference = bilibili_video(url) if action == "preview" else None
    warning = ""
    if action == "preview" and urlsplit(url).hostname == "b23.tv":
        warning = "合集信息未确认"
        try:
            with urlopen(Request(url, method="HEAD"), timeout=10) as response:
                resolved = response.geturl()
                if web_url(resolved):
                    reference = bilibili_video(resolved)
                    if reference:
                        url = resolved
        except (OSError, ValueError):
            pass  # The extractor below can still resolve the short link.
    if reference:
        requested_part(reference[1])
        try:
            data = bilibili_metadata(reference[0])
        except StudyError as error:
            warning = f"合集信息未确认：{error}"
        else:
            output = asdict(preview_from_bilibili(data, reference[1]))
            (folder / "online.json").write_bytes(json_bytes(output))
            return

    def download_progress(status: dict) -> None:
        if status["status"] in {"downloading", "finished"}:
            done = status.get("downloaded_bytes") or 0
            total = status.get("total_bytes") or status.get("total_bytes_estimate")
            emit(done, total)

    settings = {"quiet": True, "socket_timeout": 20, "retries": 1, "noprogress": True,
                "progress_hooks": [download_progress],
                "noplaylist": action == "download" or reference is not None,
                "extract_flat": "in_playlist" if action != "download" else False,
                "playlistend": LIMIT + 1 if action != "download" else 1,
                "format": "bestaudio[protocol^=http]/best[protocol=https]/best[protocol=http]",
                "outtmpl": str(folder / "payload.%(ext)s"), "fixup": "never",
                "writesubtitles": action == "download", "writeautomaticsub": action == "download",
                "subtitleslangs": ["-all"]}
    try:
        with YoutubeDL(settings) as downloader:
            info = downloader.extract_info(url, download=action == "download")
            if action == "inspect":
                output = {"entries": entries_from_info(info, url)}
            elif action == "preview":
                entries = tuple(Entry(**item) for item in entries_from_info(info, url))
                is_playlist = info.get("entries") is not None
                if reference and reference[1] is not None:
                    part = requested_part(reference[1])
                    match = re.fullmatch(r"(BV[0-9A-Za-z]+)(?:_p([0-9]+))?", str(info.get("id")))
                    if is_playlist or not match or int(match[2] or "1") != part:
                        raise StudyError(f"无法确认链接指定的 P{part}；未改用其他分 P")
                    entries = (Entry(f"https://www.bilibili.com/video/{match[1]}?p={part}", entries[0].title),)
                elif not is_playlist and (reference or urlsplit(url).hostname == "b23.tv"):
                    match = re.fullmatch(r"(BV[0-9A-Za-z]+)(?:_p([0-9]+))?", str(info.get("id")))
                    if match:
                        suffix = f"?p={match[2]}" if match[2] else ""
                        entries = (Entry(f"https://www.bilibili.com/video/{match[1]}{suffix}", entries[0].title),)
                output = asdict(LinkPreview(str(info.get("title") or entries[0].title), entries,
                                            None if is_playlist else entries[0], warning=warning))
            else:
                if info.get("entries") is not None:
                    raise StudyError("请先解析合集，再将单个视频加入队列")
                payloads = [path for path in folder.glob("payload.*") if path.suffix.lower() in MEDIA]
                if len(payloads) != 1:
                    raise StudyError("下载未生成可处理的媒体文件")
                payloads[0].rename(folder / "media")
                language = source if source != "auto" else info.get("language") or "und"
                for role in ("source", "target"):
                    (folder / f"{role}.srt").touch()
                output = {"title": info.get("title") or url,
                          "source_language": "auto" if language == "und" else language,
                          "source": language != "und" and language != target
                          and subtitle_file(downloader, info, language, folder / "source.srt"),
                          "target": subtitle_file(downloader, info, target, folder / "target.srt")}
    except DownloadError as error:
        message = re.sub(r"https?://\S+", "[URL]", str(error))
        raise StudyError(message) from error
    (folder / "online.json").write_bytes(json_bytes(output))
