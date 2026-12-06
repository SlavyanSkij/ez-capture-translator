import json
import re
from http.client import HTTPException
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


PROJECT = 'SlavyanSkij/ez-capture-translator'
RELEASES_URL = f'https://github.com/{PROJECT}/releases'
API_URL = f'https://api.github.com/repos/{PROJECT}/releases/latest'
CHECK_INTERVAL_MS = 24 * 60 * 60 * 1000
VERSION_PATTERN = re.compile(r'[0-9]{1,6}(?:\.[0-9]{1,6}){1,2}')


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
            return latest_version(json.loads(response.read(256 * 1024)), installed)
    except (OSError, HTTPException, ValueError):
        pass  # The public release link still works when the anonymous API is rate-limited.
    try:
        request = Request(f'{RELEASES_URL}/latest', headers=headers, method='HEAD')
        with urlopen(request, timeout=6) as response:
            actual = urlsplit(response.geturl())
        prefix = f'/{PROJECT}/releases/tag/'
        if actual.scheme == 'https' and actual.netloc == 'github.com' and actual.path.startswith(prefix):
            return latest_version({'tag_name': actual.path.removeprefix(prefix)}, installed)
    except (OSError, HTTPException, ValueError):
        pass
    return None
