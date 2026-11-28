"""Pruebas del buscador de actualizaciones."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def test_version_compare():
    from karaoke_app.updater import is_newer, parse_version

    assert parse_version("v0.10.1") == (0, 10, 1)
    assert is_newer("0.2.0", "0.1.9")
    assert is_newer("0.10.0", "0.9.0")
    assert not is_newer("0.2.0", "0.2.0")
    assert not is_newer("0.1.0", "0.2.0")


def test_release_from_github_json():
    from karaoke_app.updater import release_from_json

    data = {
        "tag_name": "v0.3.0",
        "body": "Novedades",
        "assets": [
            {"name": "notas.txt", "browser_download_url": "https://x/notas.txt", "size": 1},
            {"name": "KaraokeIA-Setup-0.3.0.exe", "browser_download_url": "https://x/setup.exe", "size": 80},
        ],
    }
    r = release_from_json(data)
    assert (r.version, r.installer_url, r.size) == ("0.3.0", "https://x/setup.exe", 80)
    assert release_from_json({"tag_name": "v1", "assets": []}) is None
