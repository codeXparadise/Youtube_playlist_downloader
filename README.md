# YouTube Playlist Downloader

![Version](https://img.shields.io/badge/version-1.0.0-blue)

A command-line tool that fetches metadata through the YouTube Data API and downloads every video from a playlist using `yt-dlp`, complete with Rich-powered progress visuals and resumable state tracking.

## Features
- Sequentially download entire playlists with progress bars and speed estimates.
- Automatically resume partially completed downloads using a state file.
- Generates a timestamped playlist log containing video titles and URLs.
- Stores your YouTube Data API key securely in `config.json` (or read from the `YOUTUBE_API_KEY` environment variable).
- Provides FFmpeg checks to ensure muxing support before downloads begin.

## Requirements
- Python 3.10 or newer
- FFmpeg available on your system `PATH`
- YouTube Data API v3 key

## Installation
1. Clone the repository:
   ```powershell
   git clone https://github.com/codeXparadise/Youtube_playlist_downloader.git
   cd Youtube_playlist_downloader
   ```
2. Create and activate a virtual environment (recommended):
   ```powershell
   python -m venv .venv
   .venv\Scripts\Activate.ps1
   ```
3. Install dependencies:
   ```powershell
   pip install -r requirements.txt
   ```
   Alternatively, run the helper script to install requirements and store your API key interactively:
   ```powershell
   python setup.py
   ```

## Configuration
- The downloader needs a YouTube Data API key.
- Provide it via the `YOUTUBE_API_KEY` environment variable **or** allow the CLI/tooling to store it inside `config.json` (added to `.gitignore`).
- To obtain a key, visit the [Google Cloud Console](https://console.cloud.google.com/), enable the YouTube Data API v3, and generate a credential.

## Usage
```powershell
python playlist_downloader.py
```
1. Enter your API key when prompted (first run only, unless using the environment variable).
2. Provide the playlist URL or ID.
3. Confirm the summary and choose whether to download the entire playlist.
4. Monitor progress and find results in the `downloads/` directory and logs in `logs/`.

## Output Structure
- `downloads/<playlist-name>/` — video files saved with index prefixes.
- `logs/` — summary files containing playlist metadata and URLs.
- `.download_state.json` — per-playlist state file that tracks completed videos (enables resume).

## Versioning
- Current release: **v1.0.0**
- See `CHANGELOG.md` for release history and planned enhancements.

## Roadmap Ideas
- Add single-video mode with format selection.
- Provide batch playlist processing through a manifest file.
- Extend to support audio-only extraction workflows.

## License
This project is released under the MIT License. See `LICENSE` for details.
