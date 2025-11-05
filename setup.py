import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from typing import Dict, List

REQUIRED_PACKAGES: Dict[str, str] = {
    "rich": "rich>=13.5.0",
    "yt_dlp": "yt-dlp>=2023.11.15",
    "requests": "requests>=2.32.0",
}

CONFIG_FILENAME = "config.json"
API_ENV_VAR = "YOUTUBE_API_KEY"


def ensure_dependencies() -> None:
    missing: List[str] = []
    for module_name, package_spec in REQUIRED_PACKAGES.items():
        if importlib.util.find_spec(module_name) is None:
            missing.append(package_spec)
    if not missing:
        print("All required packages are already installed.")
        return

    print(f"Installing missing packages: {', '.join(missing)}")
    subprocess.check_call([sys.executable, "-m", "pip", "install", *missing])


def prompt_api_key() -> None:
    config_path = Path(CONFIG_FILENAME)
    existing_key = ""
    if config_path.exists():
        try:
            existing_key = str(json.loads(config_path.read_text("utf-8")).get("api_key", ""))
        except (json.JSONDecodeError, OSError):
            existing_key = ""

    print("Configure YouTube Data API key")
    if existing_key:
        print("Press Enter to keep the current value or provide a new key to overwrite it.")

    while True:
        user_input = input("Enter API key: ").strip()
        if user_input:
            key_to_store = user_input
            break
        if existing_key:
            key_to_store = existing_key
            print("Keeping existing API key.")
            break
        print("API key cannot be empty. Please try again.")

    data = {"api_key": key_to_store}
    config_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    print(f"Saved API key to {CONFIG_FILENAME}. Consider exporting {API_ENV_VAR} for CI/CD use.")


def main() -> None:
    ensure_dependencies()
    prompt_api_key()
    print("Setup complete. You can now run `python playlist_downloader.py`.")


if __name__ == "__main__":
    main()
