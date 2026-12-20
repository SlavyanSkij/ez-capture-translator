import json
import re
from dataclasses import dataclass
from http.client import HTTPException
from urllib.parse import urlsplit
from urllib.request import Request, build_opener, urlopen


PROJECT = 'SlavyanSkij/ez-capture-translator'
RELEASES_URL = f'https://github.com/{PROJECT}/releases'
API_URL = f'https://api.github.com/repos/{PROJECT}/releases/latest'
CHECK_INTERVAL_MS = 24 * 60 * 60 * 1000
VERSION_PATTERN = re.compile(r'[0-9]{1,6}(?:\.[0-9]{1,6}){1,2}')
MAX_PATCH_BYTES = 16 * 1024 * 1024
HEADERS = {'User-Agent': 'EZ Capture Translator'}
# Pin the publisher's BCRYPT_RSAPUBLIC_BLOB in a trusted build before distributing
# component updates. Once pinned, unsigned legacy ZIPs must never be offered.
PUBLISHER_KEY = None


@dataclass(frozen=True)
class UpdatePackage:
    url: str
    size: int
    sha256: str
    components: tuple = ()
    signed: bool = False
    base: str | None = None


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


def release_asset(url, *, method='GET'):
    from app_update import ReleaseRedirect, trusted_download

    if not trusted_download(url):
        raise ValueError('Недопустимый адрес файла обновления.')
    opener = build_opener(ReleaseRedirect())
    return opener.open(Request(url, headers=HEADERS, method=method), timeout=8)


def small_asset(url, limit):
    with release_asset(url) as response:
        data = response.read(limit + 1)
    if not data or len(data) > limit:
        raise ValueError('Неверный размер метаданных обновления.')
    return data


def available_package(offer, installed, *, fallback=False):
    if offer is None:
        return None
    version = offer.version
    base = f'{RELEASES_URL}/download/v{version}/'
    try:
        if PUBLISHER_KEY:
            from update_components import signed_package

            url = base + f'EZ-Capture-Translator-{version}-from-{installed}.json'
            return UpdateOffer(version, signed_package(
                small_asset(url, 8192), small_asset(url + '.sig', 1024),
                PUBLISHER_KEY, installed, version))
        if not fallback:
            return offer
        # Older releases publish the checksum alongside the ZIP. A successful
        # tag lookup alone is insufficient to offer an unattended download.
        name = patch_name(version)
        url = base + name
        checksum = small_asset(url + '.sha256', 1024).decode('ascii').strip()
        match = re.fullmatch(r'([a-f0-9]{64})  ' + re.escape(name), checksum)
        if match:
            with release_asset(url, method='HEAD') as response:
                size = int(response.headers.get('Content-Length', '0'))
            if 0 < size <= MAX_PATCH_BYTES:
                return UpdateOffer(version, UpdatePackage(url, size, match[1]))
    except (HTTPException, OSError, ValueError):
        pass  # The release page is still usable even without compatible assets.
    return UpdateOffer(version)


def check_for_update(installed):
    try:
        request = Request(API_URL, headers={**HEADERS, 'Accept': 'application/vnd.github+json'})
        with urlopen(request, timeout=6) as response:
            release = json.loads(response.read(256 * 1024))
        tag = release.get('tag_name') if isinstance(release, dict) else None
        if isinstance(tag, str) and tag.startswith('v') and version_key(tag[1:]) is not None:
            return available_package(update_offer(release, installed), installed)
    except (OSError, HTTPException, ValueError):
        pass  # The public release link still works when the anonymous API is rate-limited.
    try:
        with release_asset(f'{RELEASES_URL}/latest', method='HEAD') as response:
            actual = urlsplit(response.geturl())
        prefix = f'/{PROJECT}/releases/tag/'
        if actual.scheme == 'https' and actual.netloc == 'github.com' and actual.path.startswith(prefix):
            tag = actual.path.removeprefix(prefix)
            if tag.startswith('v') and version_key(tag[1:]) is not None:
                return available_package(update_offer({'tag_name': tag}, installed), installed, fallback=True)
    except (OSError, HTTPException, ValueError):
        pass
    raise RuntimeError('Не удалось проверить обновления.')
