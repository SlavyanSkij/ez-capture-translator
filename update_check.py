import json
import re
from dataclasses import dataclass
from http.client import HTTPException
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


PROJECT = 'SlavyanSkij/ez-capture-translator'
RELEASES_URL = f'https://github.com/{PROJECT}/releases'
API_URL = f'https://api.github.com/repos/{PROJECT}/releases/latest'
CHECK_INTERVAL_MS = 24 * 60 * 60 * 1000
VERSION_PATTERN = re.compile(r'[0-9]{1,6}(?:\.[0-9]{1,6}){1,2}')
MAX_PATCH_BYTES = 16 * 1024 * 1024


@dataclass(frozen=True)
class UpdatePackage:
    url: str
    size: int
    sha256: str


@dataclass(frozen=True)
class UpdateOffer:
    version: str
    package: UpdatePackage | None = None


def patch_name(version):
    return f'EZ-Capture-Translator-{version}-code-update.zip'


def update_offer(release, installed):
    version = latest_version(release, installed)
    if version is None:
        return None
    name = patch_name(version)
    url = f'https://github.com/{PROJECT}/releases/download/v{version}/{name}'
    assets = release.get('assets')
    matches = [asset for asset in assets if isinstance(asset, dict) and asset.get('name') == name
               ] if isinstance(assets, list) else []
    if len(matches) == 1:
        asset = matches[0]
        size = asset.get('size')
        digest = asset.get('digest')
        if (asset.get('state') == 'uploaded' and asset.get('browser_download_url') == url
                and type(size) is int and 0 < size <= MAX_PATCH_BYTES
                and isinstance(digest, str) and re.fullmatch(r'sha256:[a-f0-9]{64}', digest)):
            return UpdateOffer(version, UpdatePackage(url, size, digest[7:]))
    return UpdateOffer(version)


def version_key(version):
    if not isinstance(version, str) or not VERSION_PATTERN.fullmatch(version):
        return None
    parts = tuple(map(int, version.split('.')))
    return parts + (0,) * (3 - len(parts))


def latest_version(release, installed):
    if not isinstance(release, dict) or release.get('draft') or release.get('prerelease'):
        return None
    tag = release.get('tag_name')
    if isinstance(tag, str) and tag.startswith('v'):
        version = tag[1:]
        key, current = version_key(version), version_key(installed)
        if key is not None and current is not None and key > current:
            return version
    return None


def release_url(version):
    if version_key(version) is not None:
        return f'{RELEASES_URL}/tag/v{version}'
    return None


def check_for_update(installed):
    headers = {'User-Agent': 'EZ Capture Translator'}
    try:
        request = Request(API_URL, headers={**headers, 'Accept': 'application/vnd.github+json'})
        with urlopen(request, timeout=6) as response:
            release = json.loads(response.read(256 * 1024))
        tag = release.get('tag_name') if isinstance(release, dict) else None
        if isinstance(tag, str) and tag.startswith('v') and version_key(tag[1:]) is not None:
            return update_offer(release, installed)
    except (OSError, HTTPException, ValueError):
        pass  # The public release link still works when the anonymous API is rate-limited.
    try:
        request = Request(f'{RELEASES_URL}/latest', headers=headers, method='HEAD')
        with urlopen(request, timeout=6) as response:
            actual = urlsplit(response.geturl())
        prefix = f'/{PROJECT}/releases/tag/'
        if actual.scheme == 'https' and actual.netloc == 'github.com' and actual.path.startswith(prefix):
            tag = actual.path.removeprefix(prefix)
            if tag.startswith('v') and version_key(tag[1:]) is not None:
                return update_offer({'tag_name': tag}, installed)
    except (OSError, HTTPException, ValueError):
        pass
    raise RuntimeError('Не удалось проверить обновления.')
