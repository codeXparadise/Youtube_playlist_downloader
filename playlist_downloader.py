import importlib.util
import json
import math
import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from shutil import which
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, cast
from urllib.parse import parse_qs, urlparse

REQUIRED_PACKAGES: Dict[str, str] = {
    "rich": "rich>=13.5.0",
    "yt_dlp": "yt-dlp>=2023.11.15",
    "requests": "requests>=2.32.0",
}

YOUTUBE_API_BASE = "https://www.googleapis.com/youtube/v3"
STATE_FILENAME = ".download_state.json"
OUTPUT_ROOT = "downloads"
VIDEO_DETAILS_BATCH = 50  # API maximum per request
LOG_DIR = "logs"
CONFIG_FILENAME = "config.json"
API_ENV_VAR = "YOUTUBE_API_KEY"

__version__ = "1.0.0"


def ensure_dependencies() -> None:
    missing: List[str] = []
    for module_name, package_spec in REQUIRED_PACKAGES.items():
        if importlib.util.find_spec(module_name) is None:
            missing.append(package_spec)
    if not missing:
        return

    print(f"Installing missing packages: {', '.join(missing)}")
    try:
        subprocess.check_call([sys.executable, "-m", "pip", "install", *missing])
    except subprocess.CalledProcessError as exc:
        print(
            "Failed to install required packages automatically. "
            "Install them manually and rerun the downloader."
        )
        raise SystemExit(exc.returncode) from exc


ensure_dependencies()

import requests  # type: ignore  # noqa: E402
from rich.console import Console  # noqa: E402
from rich.live import Live  # noqa: E402
from rich.panel import Panel  # noqa: E402
from rich.progress import (  # noqa: E402
    BarColumn,
    DownloadColumn,
    Progress,
    SpinnerColumn,
    TextColumn,
    TimeElapsedColumn,
    TimeRemainingColumn,
    TransferSpeedColumn,
    TaskID,
)
from rich.prompt import Prompt  # noqa: E402
from rich.table import Table  # noqa: E402

try:
    from yt_dlp import YoutubeDL  # type: ignore[import]
    from yt_dlp.utils import DownloadError  # type: ignore[import]
except ImportError as exc:  # pragma: no cover - safeguards startup
    raise SystemExit(
        "yt-dlp failed to import even after automatic installation."
    ) from exc


console = Console()


_api_key_cache: Optional[str] = None


def load_config() -> Dict[str, Any]:
    config_path = Path(CONFIG_FILENAME)
    if not config_path.exists():
        return {}
    try:
        with config_path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return {}
    if isinstance(data, dict):
        return cast(Dict[str, Any], data)
    return {}


def save_config(config: Dict[str, Any]) -> None:
    config_path = Path(CONFIG_FILENAME)
    config_path.write_text(json.dumps(config, indent=2), encoding="utf-8")


def ensure_api_key() -> Optional[str]:
    global _api_key_cache
    if _api_key_cache:
        return _api_key_cache

    env_value = os.getenv(API_ENV_VAR)
    if env_value and env_value.strip():
        _api_key_cache = env_value.strip()
        return _api_key_cache

    config = load_config()
    raw_value = config.get("api_key")
    if isinstance(raw_value, str) and raw_value.strip():
        _api_key_cache = raw_value.strip()
        return _api_key_cache

    return None


def set_api_key(value: str) -> None:
    global _api_key_cache
    _api_key_cache = value.strip()


def ensure_ffmpeg_available() -> None:
    if which("ffmpeg") is not None:
        return
    console.print(
        Panel(
            "[red]FFmpeg is required for merging audio and video streams.[/]\n"
            "Install FFmpeg and ensure it is available in your PATH.",
            title="Missing FFmpeg",
            border_style="red",
        )
    )
    raise SystemExit(1)


@dataclass
class PlaylistStats:
    title: str
    total_videos: int
    average_duration: Optional[float]
    total_size_bytes: Optional[int]


@dataclass
class VideoEntry:
    index: int
    video_id: str
    title: str
    description: Optional[str]
    duration_seconds: Optional[float]

    @property
    def url(self) -> str:
        return f"https://www.youtube.com/watch?v={self.video_id}"


def slugify(name: str) -> str:
    sanitized = re.sub(r"[^0-9A-Za-z\- _]", "", name).strip()
    return re.sub(r"[\s]+", " ", sanitized) or "video"


def resolve_playlist_id(raw_input: str) -> str:
    if "list=" in raw_input:
        parsed = urlparse(raw_input)
        query = parse_qs(parsed.query)
        playlist_id = query.get("list", [""])[0]
        if playlist_id:
            return playlist_id
    return raw_input.strip()


def load_state(state_path: Path) -> Set[str]:
    if not state_path.exists():
        return set()
    try:
        with state_path.open("r", encoding="utf-8") as handle:
            data = cast(Dict[str, Any], json.load(handle))
        completed = data.get("completed_ids", [])
        if isinstance(completed, list):
            completed_list = cast(List[Any], completed)
            sanitized: Set[str] = set()
            for item in completed_list:
                if item is None:
                    continue
                sanitized.add(str(item))
            return sanitized
    except (json.JSONDecodeError, OSError):
        pass
    return set()


def save_state(state_path: Path, completed_ids: Set[str]) -> None:
    state_path.write_text(
        json.dumps({"completed_ids": sorted(completed_ids)}, indent=2),
        encoding="utf-8",
    )


def format_duration(seconds: Optional[float]) -> str:
    if seconds is None:
        return "Unknown"
    seconds = int(seconds)
    hours, remainder = divmod(seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def format_size(num_bytes: Optional[int]) -> str:
    if not num_bytes:
        return "Unknown"
    units = ["B", "KB", "MB", "GB", "TB"]
    size = float(num_bytes)
    for unit in units:
        if size < 1024 or unit == units[-1]:
            return f"{size:.2f} {unit}"
        size /= 1024
    return f"{size:.2f} TB"


ISO8601_DURATION_RE = re.compile(
    r"^P(?:(?P<days>\d+)D)?(?:T(?:(?P<hours>\d+)H)?(?:(?P<minutes>\d+)M)?(?:(?P<seconds>\d+)S)?)?$"
)


def parse_iso8601_duration(value: Optional[str]) -> Optional[float]:
    if not value:
        return None
    match = ISO8601_DURATION_RE.match(value)
    if not match:
        return None
    days = int(match.group("days") or 0)
    hours = int(match.group("hours") or 0)
    minutes = int(match.group("minutes") or 0)
    seconds = int(match.group("seconds") or 0)
    total_seconds = seconds + minutes * 60 + hours * 3600 + days * 86400
    return float(total_seconds)


class YouTubeAPIError(RuntimeError):
    pass


def youtube_api_get(endpoint: str, params: Dict[str, Any]) -> Dict[str, Any]:
    if not _api_key_cache:
        raise RuntimeError("YouTube API key is not configured.")
    params_with_key: Dict[str, Any] = {**params, "key": _api_key_cache}
    response = requests.get(
        f"{YOUTUBE_API_BASE}/{endpoint}", params=params_with_key, timeout=20
    )
    if response.status_code != 200:
        try:
            payload = response.json()
            message = payload.get("error", {}).get("message")
        except ValueError:
            message = response.text[:200]
        raise YouTubeAPIError(f"YouTube API error: {message or response.status_code}")
    return response.json()


@dataclass
class PlaylistData:
    title: str
    videos: List[VideoEntry]


def fetch_playlist_data(playlist_id: str) -> PlaylistData:
    playlist_meta = youtube_api_get(
        "playlists",
        {
            "part": "snippet,contentDetails",
            "id": playlist_id,
            "maxResults": 1,
        },
    )
    items = playlist_meta.get("items", [])
    if not items:
        raise YouTubeAPIError("Playlist not found or inaccessible.")

    playlist_title = items[0]["snippet"].get("title", playlist_id)

    playlist_items: List[Dict[str, Any]] = []
    page_token: Optional[str] = None
    while True:
        data = youtube_api_get(
            "playlistItems",
            {
                "part": "snippet,contentDetails",
                "playlistId": playlist_id,
                "maxResults": 50,
                "pageToken": page_token or "",
            },
        )
        playlist_items.extend(data.get("items", []))
        page_token = data.get("nextPageToken")
        if not page_token:
            break
        time.sleep(0.05)

    video_ids: List[str] = []
    indexed_items: List[Dict[str, Any]] = []
    for entry in playlist_items:
        snippet = cast(Dict[str, Any], entry.get("snippet") or {})
        resource = cast(Dict[str, Any], snippet.get("resourceId") or {})
        raw_video_id = resource.get("videoId")
        video_id = str(raw_video_id) if raw_video_id is not None else None
        raw_title = snippet.get("title")
        title = str(raw_title) if raw_title else "Untitled video"
        raw_description = snippet.get("description")
        description = str(raw_description) if raw_description else None
        raw_position = snippet.get("position")
        if isinstance(raw_position, int):
            position = raw_position
        elif isinstance(raw_position, str) and raw_position.isdigit():
            position = int(raw_position)
        else:
            position = None
        if video_id:
            indexed_items.append(
                {
                    "video_id": video_id,
                    "title": title,
                    "description": description,
                    "position": position,
                }
            )
            video_ids.append(video_id)

    if not indexed_items:
        raise YouTubeAPIError("No accessible videos found in this playlist.")

    details_map = fetch_video_details(video_ids)

    videos: List[VideoEntry] = []
    for idx, item in enumerate(
        sorted(
            indexed_items,
            key=lambda x: (x["position"] is None, x["position"] or math.inf, x["video_id"]),
        ),
        start=1,
    ):
        info = details_map.get(item["video_id"], {})
        duration_seconds = parse_iso8601_duration(info.get("duration"))
        videos.append(
            VideoEntry(
                index=idx,
                video_id=item["video_id"],
                title=item["title"],
                description=item.get("description"),
                duration_seconds=duration_seconds,
            )
        )

    return PlaylistData(title=playlist_title, videos=videos)


def chunked(sequence: Sequence[str], size: int) -> Iterable[List[str]]:
    for i in range(0, len(sequence), size):
        yield list(sequence[i : i + size])


def fetch_video_details(video_ids: Sequence[str]) -> Dict[str, Dict[str, Any]]:
    details: Dict[str, Dict[str, Any]] = {}
    for batch in chunked(video_ids, VIDEO_DETAILS_BATCH):
        data = youtube_api_get(
            "videos",
            {
                "part": "contentDetails,snippet",
                "id": ",".join(batch),
                "maxResults": len(batch),
            },
        )
        for item in data.get("items", []):
            video_id = item.get("id")
            if not video_id:
                continue
            details[video_id] = {
                "duration": item.get("contentDetails", {}).get("duration"),
                "title": item.get("snippet", {}).get("title"),
            }
        time.sleep(0.05)
    return details


def compute_stats(videos: Sequence[VideoEntry], playlist_title: str) -> PlaylistStats:
    durations = [video.duration_seconds for video in videos if video.duration_seconds]
    average_duration = sum(durations) / len(durations) if durations else None
    return PlaylistStats(
        title=playlist_title,
        total_videos=len(videos),
        average_duration=average_duration,
        total_size_bytes=None,
    )


def print_playlist_summary(stats: PlaylistStats, videos: Sequence[VideoEntry]) -> None:
    table = Table(expand=True, show_header=False, box=None)
    table.add_row("[bold cyan]Playlist[/]", stats.title)
    table.add_row("[bold cyan]Total videos[/]", str(stats.total_videos))
    table.add_row(
        "[bold cyan]Average duration[/]", format_duration(stats.average_duration)
    )
    table.add_row(
        "[bold cyan]Estimated download size[/]",
        format_size(stats.total_size_bytes),
    )
    console.print(Panel(table, title="Playlist Overview", border_style="bright_blue"))

    if videos:
        preview = Table(show_header=True, header_style="bold magenta")
        preview.add_column("#", justify="right")
        preview.add_column("Title")
        preview.add_column("Duration")
        for video in videos[:5]:
            preview.add_row(
                str(video.index),
                video.title,
                format_duration(video.duration_seconds),
            )
        console.print(preview)


def write_playlist_log(
    playlist_reference: str,
    stats: PlaylistStats,
    videos: Sequence[VideoEntry],
) -> Path:
    log_dir = Path.cwd() / LOG_DIR
    log_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now()
    filename = f"{timestamp.strftime('%Y-%m-%d_%H-%M-%S')} - {slugify(stats.title)}.txt"
    log_path = log_dir / filename

    header_lines = [
        f"playlist link : {playlist_reference}",
        f"total videos : {stats.total_videos}",
        f"average time : {format_duration(stats.average_duration)}",
        f"downloaded at : {timestamp.isoformat(timespec='seconds')}",
        "here are the links",
    ]
    link_lines = [
        f"{video.index:03d}. {video.title} - {video.url}" for video in videos
    ]

    dev_links = [f"{video.index:03d}. {video.url}" for video in videos]
    log_content = "\n".join((*header_lines, *link_lines, *dev_links,""))
    log_path.write_text(log_content, encoding="utf-8")
    return log_path


def ensure_output_folder(playlist_title: str) -> Path:
    root = Path.cwd() / OUTPUT_ROOT
    root.mkdir(parents=True, exist_ok=True)
    folder = root / slugify(playlist_title)
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def build_download_opts(output_dir: Path, video: VideoEntry, task_id: TaskID, progress: Progress) -> Dict[str, Any]:
    filename = f"{video.index:03d} - {slugify(video.title)}.%(ext)s"

    def hook(status: Dict[str, Any]) -> None:
        state = status.get("status")
        downloaded_raw = status.get("downloaded_bytes", 0)
        downloaded = (
            int(downloaded_raw)
            if isinstance(downloaded_raw, (int, float))
            else 0
        )
        total_candidate = status.get("total_bytes") or status.get("total_bytes_estimate")
        total_bytes = (
            int(total_candidate)
            if isinstance(total_candidate, (int, float))
            else None
        )
        if state == "downloading" and total_bytes is not None:
            progress.update(task_id, total=total_bytes, completed=downloaded)
        elif state == "finished":
            total = total_bytes if total_bytes is not None else downloaded
            progress.update(task_id, total=total, completed=total)

    return {
        "quiet": True,
        "no_warnings": True,
        "outtmpl": str(output_dir / filename),
        "restrictfilenames": False,
        "continuedl": True,
        "noplaylist": True,
        "nopart": True,
        "format": (
            "bestvideo[ext=mp4][height<=1080]+bestaudio[ext=m4a]/"
            "bestvideo[height<=1080]+bestaudio/"
            "best[height<=1080]"
        ),
        "prefer_ffmpeg": True,
        "merge_output_format": "mp4",
        "postprocessors": [
            {
                "key": "FFmpegVideoConvertor",
                "preferedformat": "mp4",
            }
        ],
        "progress_hooks": [hook],
    }


def download_single_video(
    video: VideoEntry,
    output_dir: Path,
    progress: Progress,
    task_id: TaskID,
    state_path: Path,
    completed_ids: Set[str],
    state_lock: threading.Lock,
    errors: List[str],
    total_videos: int,
) -> None:
    opts = build_download_opts(output_dir, video, task_id, progress)
    try:
        with YoutubeDL(opts) as ydl:  # type: ignore[arg-type]
            ydl.download([video.url])
    except DownloadError as err:
        message = str(getattr(err, "exc_info", (None, err, None))[1])
        errors.append(f"{video.title}: {message or err}")
    except Exception as exc:  # pragma: no cover - safety net
        errors.append(f"{video.title}: {exc}")
    else:
        with state_lock:
            completed_ids.add(video.video_id)
            save_state(state_path, completed_ids)
        progress.console.print(
            f"[green]:white_check_mark: Video {video.index}/{total_videos} — {video.title} downloaded[/]"
        )
    finally:
        progress.remove_task(task_id)


def download_videos_sequential(
    videos: Sequence[VideoEntry],
    output_dir: Path,
    completed_ids: Set[str],
    state_path: Path,
) -> None:
    remaining = [video for video in videos if video.video_id not in completed_ids]
    if not remaining:
        console.print("[green]All videos already downloaded.[/]")
        return

    progress = Progress(
        SpinnerColumn(style="bright_blue"),
        TextColumn("[progress.description]{task.fields[header]}", justify="left"),
        BarColumn(bar_width=None),
        DownloadColumn(),
        TransferSpeedColumn(),
        TimeRemainingColumn(),
        TimeElapsedColumn(),
        console=console,
        transient=False,
    )

    errors: List[str] = []
    state_lock = threading.Lock()

    with Live(progress, console=console, refresh_per_second=10):
        for video in remaining:
            header = f"{video.index}/{len(videos)} • {video.title}"[:120]
            task_id: TaskID = progress.add_task("download", header=header, total=0)
            try:
                download_single_video(
                    video,
                    output_dir,
                    progress,
                    task_id,
                    state_path,
                    completed_ids,
                    state_lock,
                    errors,
                    len(videos),
                )
            except Exception as exc:  # pragma: no cover - sequential safety
                errors.append(f"{video.title}: {exc}")

    if errors:
        console.print(Panel("\n".join(errors), title="Failed downloads", border_style="red"))
    else:
        console.print("[green]All downloads completed successfully.[/]")


def main() -> None:
    console.print(
        Panel(
            "[bold magenta]Playlist Downloader[/]\n"
            "[white]YouTube Data API powered fetching with sequential downloads.[/]",
            title="Gemini Inspired CLI",
            border_style="magenta",
        )
    )

    api_key = ensure_api_key()
    if api_key:
        set_api_key(api_key)
    else:
        console.print(
            "[yellow]No YouTube API key found in environment or config.json.[/]"
        )
        provided_key = Prompt.ask(
            "[bold cyan]Enter your YouTube Data API key[/]", default=""
        ).strip()
        if not provided_key:
            console.print("[red]Cannot continue without an API key.[/]")
            return
        set_api_key(provided_key)
        config = load_config()
        config["api_key"] = provided_key
        save_config(config)
        console.print("[green]API key saved to config.json.[/]")

    raw_input = Prompt.ask("[bold cyan]Enter the playlist URL or ID[/]").strip()
    if not raw_input:
        console.print("[red]No playlist reference provided. Exiting.[/]")
        return

    playlist_id = resolve_playlist_id(raw_input)

    try:
        with console.status("[cyan]Contacting YouTube API...[/]", spinner="dots"):
            playlist_data = fetch_playlist_data(playlist_id)
    except YouTubeAPIError as err:
        console.print(f"[red]{err}[/]")
        return
    except requests.RequestException as exc:
        console.print(f"[red]Network error while contacting YouTube: {exc}[/]")
        return

    stats = compute_stats(playlist_data.videos, playlist_data.title)
    print_playlist_summary(stats, playlist_data.videos)

    log_path: Optional[Path] = None

    start_download = Prompt.ask(
        "[bold cyan]Download entire playlist now?[/]",
        choices=["y", "n", "yes", "no"],
        default="y",
    ).strip().lower()

    if start_download not in {"y", "yes"}:
        console.print("[yellow]Download skipped by user choice.[/]")
        return

    ensure_ffmpeg_available()
    try:
        log_path = write_playlist_log(raw_input, stats, playlist_data.videos)
    except OSError as exc:
        console.print(f"[yellow]Could not write playlist log: {exc}[/]")
    console.clear()
    console.print(
        Panel(
            f"[bold magenta]Downloading[/] {len(playlist_data.videos)} videos from\n[b]{stats.title}[/]",
            border_style="magenta",
        )
    )
    if log_path:
        console.print(f"[cyan]Playlist log saved to:[/] {log_path}")

    output_dir = ensure_output_folder(stats.title)
    state_path = output_dir / STATE_FILENAME
    completed_ids = load_state(state_path)
    if completed_ids:
        console.print(
            f"[yellow]Resuming — {len(completed_ids)} videos already downloaded.[/]"
        )

    download_videos_sequential(
        playlist_data.videos, output_dir, completed_ids, state_path
    )

    console.print(
        Panel(
            "[bold green]All done![/]\nEnjoy your downloaded playlist.",
            border_style="green",
        )
    )
    if log_path:
        console.print(f"[blue]Review log:[/] {log_path}")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        console.print("\n[bold red]Aborted by user.[/]")
        sys.exit(1)
