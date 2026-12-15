# SphereDock catalog updater (executed from the catalog branch working tree).
import json
import os
import re
from pathlib import Path
from urllib.parse import urlparse, unquote, quote
from urllib.request import Request, urlopen
import sys

def fetch_github_json(repo, suffix=''):
    request = Request(
        f'https://api.github.com/repos/{repo}{suffix}',
        headers={
            'Authorization': 'Bearer ' + os.environ['GH_TOKEN'],
            'Accept': 'application/vnd.github+json',
            'X-GitHub-Api-Version': '2022-11-28',
            'User-Agent': 'ASAP-NX-Catalog',
        },
    )
    with urlopen(request, timeout=30) as response:
        return json.load(response)


def fetch_release_json(repo, suffix):
    return fetch_github_json(repo, '/releases' + suffix)


def fetch_warehouse_metadata():
    repo = 'masagrator/FPSLocker-Warehouse'
    metadata = fetch_github_json(repo)
    branch = metadata['default_branch']
    if not isinstance(branch, str) or not branch or len(branch) > 255:
        raise ValueError('Invalid Warehouse default branch')
    commit = fetch_github_json(repo, '/commits/' + quote(branch, safe=''))
    sha = commit['sha']
    updated = commit['commit']['committer']['date']
    if not isinstance(sha, str) or not re.fullmatch(r'[0-9a-f]{40}', sha):
        raise ValueError('Invalid Warehouse commit SHA')
    if not isinstance(updated, str) or not updated:
        raise ValueError('Missing Warehouse commit date')
    return dict(
        branch=branch,
        commit=sha,
        updated=updated,
        download=f'https://api.github.com/repos/{repo}/zipball/{sha}',
    )


def select_firmware_versions(entries):
    newest = {}
    for entry in entries:
        if entry['prerelease']:
            continue
        version = entry['version']
        previous = newest.get(version)
        key = lambda e: (
            e['rebootless'],
            e['rebootless_revision'],
            e['updated'],
            e['download'],
        )
        if previous is None or key(entry) > key(previous):
            newest[version] = entry
    return sorted(
        newest.values(),
        key=lambda e: (
            tuple(map(int, e['version'].split('.'))),
            e['rebootless_revision'],
            e['updated'],
            e['download'],
        ),
        reverse=True,
    )


def firmware_catalog(repo, pattern, releases):
    entries = {}
    for release in releases:
        if release['draft'] or release['prerelease']:
            continue
        tag = release['tag_name']
        for asset in release['assets']:
            name = asset['name']
            if asset.get('state') != 'uploaded' or not pattern.fullmatch(name):
                continue
            match = re.fullmatch(
                r'Firmware[. _]+(\d+\.\d+\.\d+)(.*)\.zip',
                name,
                re.I,
            )
            if not match:
                raise ValueError(f'Unrecognized firmware filename: {name}')
            version, suffix = match.groups()
            suffix = suffix.casefold()
            rebootless = re.fullmatch(
                r'(?:r|[. _-]+rebootless(?:[. _-]+update)?)(?:[. _-]*(\d+))?',
                suffix,
            )
            pre = re.fullmatch(
                r'(?:-\d+(?:\.pr)?|[. _-]+(?:pr|pre[. _-]?release))',
                suffix,
            )
            if pre:
                continue
            if suffix and not rebootless:
                raise ValueError(f'Unrecognized firmware suffix: {name}')

            url = asset['browser_download_url']
            parsed = urlparse(url)
            expected = f'/{repo}/releases/download/{tag}/{name}'
            if (
                parsed.scheme != 'https'
                or parsed.netloc != 'github.com'
                or parsed.query
                or parsed.fragment
                or unquote(parsed.path).casefold() != expected.casefold()
            ):
                raise ValueError(f'Invalid firmware asset URL: {url}')

            size = asset['size']
            if type(size) is not int or size <= 0:
                raise ValueError(f'Invalid firmware asset size: {name}')
            updated = asset.get('updated_at') or asset.get('created_at') or release['published_at']
            if not updated:
                raise ValueError(f'Missing firmware date: {name}')

            entry = dict(
                version=version,
                tag=tag,
                asset=name,
                download=url,
                size=size,
                updated=updated,
                prerelease=bool(release['prerelease'] or pre),
                rebootless=bool(rebootless),
                rebootless_revision=int(rebootless.group(1) or 1) if rebootless else 0,
            )
            digest = asset.get('digest')
            if digest and re.fullmatch(r'sha256:[0-9a-fA-F]{64}', digest):
                entry['sha256'] = digest[7:].lower()
            if url in entries and entries[url] != entry:
                raise ValueError(f'Conflicting firmware asset: {url}')
            entries[url] = entry

    versions = select_firmware_versions(entries.values())
    if not versions:
        raise ValueError('No firmware releases found')
    latest = versions[0]
    return dict(
        version=latest['version'],
        download=latest['download'],
        size=latest['size'],
        updated=latest['updated'],
        versions=versions,
    )


def fetch_firmware_catalog(repo, pattern):
    releases = []
    seen = set()
    for page in range(1, 101):
        batch = fetch_release_json(repo, f'?per_page=100&page={page}')
        if not isinstance(batch, list) or len(batch) > 100:
            raise ValueError('Invalid firmware release page')
        for release in batch:
            identity = release['id']
            if identity in seen:
                raise ValueError('Duplicate firmware release across pages; retry later')
            seen.add(identity)
            releases.append(release)
        if len(batch) < 100:
            return firmware_catalog(repo, pattern, releases)
    raise ValueError('Firmware pagination limit reached; refusing incomplete catalog')


def release_history(repo, fetch_page):
    releases, seen_releases, seen_assets = [], set(), set()
    total = 0
    for page in range(1, 101):
        batch = fetch_page(repo, page)
        if not isinstance(batch, list) or len(batch) > 100:
            raise ValueError('Invalid release page')
        for release in batch:
            if not isinstance(release, dict) or type(release.get('id')) is not int or release['id'] in seen_releases:
                raise ValueError('Invalid or duplicate release; refusing incomplete count')
            seen_releases.add(release['id'])
            if release.get('draft') is True:
                continue
            assets = release.get('assets')
            if not isinstance(assets, list):
                raise ValueError('Invalid release assets')
            for asset in assets:
                if not isinstance(asset, dict):
                    raise ValueError('Invalid asset')
                if asset.get('state') != 'uploaded':
                    continue
                identity, count = asset.get('id'), asset.get('download_count')
                if type(identity) is not int or type(count) is not int or count < 0:
                    raise ValueError('Invalid asset download count')
                if identity in seen_assets:
                    raise ValueError('Duplicate asset; refusing incomplete count')
                seen_assets.add(identity)
                total += count
            releases.append(release)
        if len(batch) < 100:
            return releases, total
    raise ValueError('Release pagination limit reached; refusing incomplete count')

def fetch_total_download_count(repo):
    return release_history(repo, lambda r, page: fetch_release_json(r, f'?per_page=100&page={page}'))[1]


def release_asset_metadata(asset, repo, tag):
    name = asset['name']
    url = asset['browser_download_url']
    parsed = urlparse(url)
    parts = parsed.path.split('/', 5)
    tail = parts[5].rsplit('/', 1) if len(parts) == 6 else []
    if (parsed.scheme != 'https' or parsed.netloc != 'github.com' or parsed.query or parsed.fragment
            or len(parts) != 6 or parts[0] != ''
            or '/'.join(parts[1:3]).casefold() != repo.casefold()
            or parts[3:5] != ['releases', 'download']
            or len(tail) != 2 or unquote(tail[0]) != tag or unquote(tail[1]) != name):
        raise ValueError(f'Invalid asset URL: {name}; repository={repo}, tag={tag}, url={url}')
    if type(asset['size']) is not int or asset['size'] <= 0:
        raise ValueError(f'Invalid asset size: {name}')
    fields = dict(download=url, size=asset['size'])
    digest = asset.get('digest')
    if digest and re.fullmatch(r'sha256:[0-9a-fA-F]{64}', digest):
        fields['sha256'] = digest[7:].lower()
    return fields

def update_component(key, component):
    repo = component['repository']
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repo):
        raise ValueError(f'{key}: invalid repository')

    scope = component.get('release_scope', 'latest')
    if scope == 'all':
        pattern = re.compile(component['asset_pattern'])
        fields = fetch_firmware_catalog(repo, pattern)
        print(f'{key}: {fields["version"]} ({len(fields["versions"])} firmware assets)')
        return fields
    if scope != 'latest':
        raise ValueError(f'{key}: invalid release scope')

    fixed_url = None
    if 'asset_pattern' in component:
        pattern = re.compile(component['asset_pattern'])
        matches = pattern.fullmatch
    else:
        fixed_url = component['download']
        prefix = f'https://github.com/{repo}/releases/latest/download/'
        if not fixed_url.startswith(prefix):
            raise ValueError(f'{key}: expected a fixed latest/download URL')
        filename = fixed_url[len(prefix):]
        if not re.fullmatch(r'[A-Za-z0-9_.-]+\.zip', filename):
            raise ValueError(f'{key}: invalid fixed asset filename')
        matches = lambda name: name == filename

    release = fetch_release_json(repo, '/latest')
    if release['draft'] or release['prerelease']:
        raise ValueError(f'{key}: expected a stable release')

    tag = release['tag_name']
    version = re.sub(r'^[vV](?=\d)', '', tag)
    if not version or not release['published_at']:
        raise ValueError(f'{key}: missing release metadata')

    assets = [
        asset for asset in release['assets']
        if asset.get('state') == 'uploaded' and matches(asset['name'])
    ]
    extra = {}
    if repo.casefold() == 'yorunokyujitsu/dbipatcher':
        variants = {}
        for candidate in release['assets']:
            match = re.fullmatch(r'dbi_([a-z0-9]+)\.zip', candidate['name'])
            if candidate.get('state') != 'uploaded' or not match:
                continue
            language = match[1]
            if language in variants:
                raise ValueError('Duplicate DBI language asset')
            variants[language] = release_asset_metadata(candidate, repo, tag)
        if 'en' not in variants:
            raise ValueError('Missing DBI English fallback')
        extra['localized_assets'] = dict(sorted(variants.items()))
        assets = [a for a in release['assets'] if a.get('state') == 'uploaded' and a['name'] == 'dbi_en.zip']
        fixed_url = None
    if len(assets) != 1:
        raise ValueError(f'{key}: expected one matching asset, found {len(assets)}')

    asset = assets[0]
    url = asset['browser_download_url']
    parsed = urlparse(url)
    expected_path = f'/{repo}/releases/download/{tag}/{asset["name"]}'
    if (
        parsed.scheme != 'https'
        or parsed.netloc != 'github.com'
        or parsed.query
        or parsed.fragment
        or unquote(parsed.path).casefold() != expected_path.casefold()
    ):
        raise ValueError(f'{key}: invalid asset URL')
    if type(asset['size']) is not int or asset['size'] <= 0:
        raise ValueError(f'{key}: invalid asset size')

    if repo.casefold() == 'atmosphere-nx/atmosphere':
        prefix = 'atmosphere-' + version
        if not (asset['name'] == prefix + '.zip' or asset['name'].startswith(prefix + '-')):
            raise ValueError(f'{key}: Atmosphere tag and asset mismatch')

    if repo.casefold() == 'ctcaer/hekate' and key == 'hekate':
        pair = re.fullmatch(r'hekate_ctcaer_(\d+\.\d+\.\d+)_Nyx_(\d+\.\d+\.\d+)\.zip', asset['name'])
        if not pair or pair[1] != version:
            raise ValueError(f'{key}: Hekate tag and asset mismatch')
        version = f'{pair[1]} & {pair[2]}'

    payload_names = {}
    if repo.casefold() == 'ctcaer/hekate' and key == 'hekate':
        payload_names = {'ram4': f'hekate_ctcaer_{pair[1]}.bin', 'ram8': f'hekate_ctcaer_{pair[1]}__ram8GB.bin'}
    elif repo.casefold() == 'atmosphere-nx/atmosphere':
        payload_names = {'fusee': 'fusee.bin'}
    if payload_names:
        payloads = {}
        for kind, filename in payload_names.items():
            found = [a for a in release['assets'] if a.get('state') == 'uploaded' and a['name'] == filename]
            if len(found) != 1:
                raise ValueError(f'Missing or duplicate required payload: {filename}')
            previous = component.get('payloads', {}).get(kind, {})
            metadata = release_asset_metadata(found[0], repo, tag)
            payloads[kind] = {k: v for k, v in previous.items()
                              if k not in ('download', 'size', 'sha256')}
            payloads[kind].update(metadata)
        if key == 'hekate' and repo.casefold() == 'ctcaer/hekate':
            for kind, source, filename in (
                ('tegraexplorer', 'suchmememanyskill/TegraExplorer', 'TegraExplorer.bin'),
                ('lockpick_rcm', 'THZoria/Lockpick_RCMaster', 'Lockpick_RCM.bin'),
            ):
                try:
                    auxiliary = fetch_release_json(source, '/latest')
                    if auxiliary['draft'] or auxiliary['prerelease']:
                        raise ValueError('Expected stable auxiliary release')
                    candidates = [a for a in auxiliary['assets'] if a.get('state') == 'uploaded' and a['name'] == filename]
                    if len(candidates) != 1:
                        raise ValueError(f'Missing or duplicate {filename}')
                    payloads[kind] = dict(version=auxiliary['tag_name'], **release_asset_metadata(candidates[0], source, auxiliary['tag_name']))
                except Exception as error:
                    previous = component.get('payloads', {}).get(kind)
                    if not previous:
                        raise
                    payloads[kind] = previous
                    print(f'::warning::{kind}: existing metadata preserved: {error}')
        extra['payloads'] = payloads
    print(f'{key}: {version} ({asset["name"]})')
    return dict(
        version=version,
        download=fixed_url or url,
        size=asset['size'],
        updated=release['published_at'],
        **extra,
    )


class GeneralMetadataPause(Exception):
    pass

def general_version_key(value):
    if not isinstance(value, str):
        return ''
    value = value.strip().casefold()
    value = re.sub(r'^v(?=\d)', '', value)
    if re.fullmatch(r'\d+(?:\.\d+)*', value):
        parts = [int(x) for x in value.split('.')]
        while len(parts) > 1 and parts[-1] == 0:
            parts.pop()
        return '.'.join(map(str, parts))
    return value

def switch2_asset(name):
    # A separated 2.x version is not an NX2/Switch 2 platform marker.
    # SRB2's switch22 denotes game version 2.2, not Switch 2.
    # Remove only that known component prefix; still reject other platform markers.
    name = re.sub(r'(?i)(^|/)srb2switch22(?=[_./]|$)', r'\1', name)
    return bool(re.search(r'(?i)(?:nx2|switch2|(?:nx|switch)[-_ ]2(?!\.\d)|ounce)', name))

def external_archive_files(path, seven=False, binary_digests=None, client_zip=False, game=False):
    import stat, struct, zipfile, hashlib, ctypes as C, ctypes.util
    files = {}
    seen = set()
    total = 0
    count = 0
    # Archive limits match the existing 7z and ZIP inspection limits.
    max_count = 32768 if seven or game else 4096
    max_total = (16384 if seven else 1536)*1024**2
    def member(name, size, kind):
        nonlocal total, count
        name = name.replace('\\', '/').removesuffix('/')
        low = name.casefold()
        if (not name or len(name.encode('utf-8')) >= 768 or ':' in name or
            any(ord(c)<32 or ord(c)==127 for c in name) or
            any(part in ('', '.', '..') for part in name.split('/')) or
            low in seen or low == 'switch/spheredock.nro' or
            any(low == r or low.startswith(r+'/') for r in ('switch/spheredock','config/spheredock'))):
            raise ValueError('Unsafe or duplicate archive member: '+repr(name))
        seen.add(low); count += 1
        if count>max_count or kind not in (stat.S_IFREG,stat.S_IFDIR):
            raise ValueError(f'Archive member count/type exceeds installer limits: {count}/{max_count}, {name}')
        if kind==stat.S_IFDIR: return name
        if not 0<=size<=512*1024**2 or total+size>max_total:
            raise ValueError(f'Archive exceeds installer size limits: member={name}, bytes={size}, total={total+size}, limit={max_total}')
        total+=size
        return name
    if not seven:
        with zipfile.ZipFile(path) as z:
            for i in z.infolist():
                kind=stat.S_IFDIR if i.is_dir() else stat.S_IFREG
                mode=stat.S_IFMT(i.external_attr>>16)
                if mode and mode!=kind: raise ValueError('Non-regular ZIP member')
                name=member(i.filename,i.file_size,kind)
                if i.is_dir(): continue
                # The client uses minizip for ZIP: only Store and Deflate are safe.
                if i.flag_bits & 1:
                    raise ValueError('Encrypted ZIP member: '+repr(name))
                if client_zip and i.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    raise NotImplementedError(f'ZIP method {i.compress_type} not supported by SphereDock: {name!r}')
                with z.open(i) as f:
                    head=f.read(128)
                    while f.read(1024*1024): pass
                files[name]=(i.file_size,head)
        return files
    lib=C.CDLL(ctypes.util.find_library('archive') or 'libarchive.so.13')
    P=C.c_void_p
    def bind(name, result, *args):
        f=getattr(lib,name); f.restype=result; f.argtypes=args; return f
    new=bind('archive_read_new',P)
    support=bind('archive_read_support_format_7zip',C.c_int,P)
    filters=bind('archive_read_support_filter_none',C.c_int,P)
    op=bind('archive_read_open_filename',C.c_int,P,C.c_char_p,C.c_size_t)
    nxt=bind('archive_read_next_header',C.c_int,P,C.POINTER(P))
    pathname=bind('archive_entry_pathname',C.c_char_p,P)
    filetype=bind('archive_entry_filetype',C.c_uint,P)
    sizefn=bind('archive_entry_size',C.c_int64,P)
    is_set=bind('archive_entry_size_is_set',C.c_int,P)
    symlink=bind('archive_entry_symlink',C.c_char_p,P)
    hardlink=bind('archive_entry_hardlink',C.c_char_p,P)
    read=bind('archive_read_data',C.c_ssize_t,P,P,C.c_size_t)
    skip=bind('archive_read_data_skip',C.c_int,P)
    free=bind('archive_read_free',C.c_int,P)
    a=new()
    if not a: raise MemoryError('libarchive')
    try:
        if filters(a)!=0 or support(a)!=0 or op(a,os.fsencode(path),65536)!=0:
            raise ValueError('Cannot open 7z')
        buf=C.create_string_buffer(1024*1024); e=P()
        while True:
            rc=nxt(a,C.byref(e))
            if rc==1: break
            if rc!=0 or not pathname(e) or symlink(e) or hardlink(e): raise ValueError('Invalid 7z header/link')
            kind=filetype(e); size=sizefn(e)
            name=member(pathname(e).decode('utf-8'),size,kind)
            if kind==stat.S_IFDIR:
                if skip(a)!=0: raise ValueError('Invalid 7z directory')
                continue
            if not is_set(e): raise ValueError('Unknown 7z member size')
            head=b''; written=0
            member_hash = (hashlib.sha256() if binary_digests is not None and
                           name.casefold().startswith('switch/') and name.casefold().endswith('.nro') else None)
            while True:
                n=read(a,buf,len(buf))
                if n<0: raise ValueError('7z decompression/CRC failure')
                if not n: break
                if len(head)<128: head+=(buf.raw[:min(n,128-len(head))])
                if member_hash is not None: member_hash.update(buf.raw[:n])
                written+=n
                if written>size: raise ValueError('7z member overrun')
            if written!=size: raise ValueError('7z truncated member')
            files[name]=(size,head)
            if member_hash is not None: binary_digests[name]=member_hash.hexdigest()
    finally:
        free(a)
    print(f'7z: {count} members, {total} unpacked bytes')
    return files

def external_nro_valid(info):
    import struct
    size,h=info
    if len(h)<128 or h[16:20]!=b'NRO0': return False
    u=lambda off: struct.unpack_from('<I',h,off)[0]
    image=u(24)
    return 128<=image<=size and u(36)>=128 and all(u(p)<=image and u(p+4)<=image-u(p) for p in (32,40,48))

def safe_install_path(path, directory=False):
    if not isinstance(path, str):
        return False
    if directory and path.endswith('/'):
        path = path[:-1]
    low = path.casefold()
    return (bool(path) and len(path.encode('utf-8')) < 768 and
            not any(c in path for c in ':\\') and
            not any(ord(c) < 32 or ord(c) == 127 for c in path) and
            not any(p in ('', '.', '..') for p in path.split('/')) and
            low != 'switch/spheredock.nro' and
            not any(low == p or low.startswith(p + '/') for p in
                    ('switch/spheredock', 'config/spheredock')))

def archive_rules(install):
    base = install.get('extract_dir', '')
    if not isinstance(base, str):
        raise ValueError('Invalid extraction directory')
    base = base.rstrip('/')
    if base and not safe_install_path(base):
        raise ValueError('Invalid extraction directory')
    rules = install.get('archive', {})
    if not isinstance(rules, dict) or set(rules) - {'include', 'exclude', 'rename'}:
        raise ValueError('Unsupported archive options')
    for field in ('include', 'exclude'):
        values = rules.get(field, [])
        if not isinstance(values, list) or len(values) > 128 or not all(safe_install_path(p, True) for p in values):
            raise ValueError('Invalid archive ' + field)
    renames = rules.get('rename', [])
    if not isinstance(renames, list) or len(renames) > 128:
        raise ValueError('Invalid archive rename')
    seen = set()
    for rule in renames:
        if not isinstance(rule, dict):
            raise ValueError('Invalid rename rule')
        a, b = rule.get('from'), rule.get('to')
        if (not safe_install_path(a, True) or not safe_install_path(b, True) or
                a.endswith('/') != b.endswith('/') or a.casefold() in seen):
            raise ValueError('Invalid or duplicate rename rule')
        seen.add(a.casefold())
    return base, rules

def archive_target(name, base, rules):
    # The current client applies include/exclude/rename to the SD-relative
    # path AFTER prepending extract_dir (not to the raw ZIP member).
    target = f'{base}/{name}' if base else name
    low = target.casefold()
    def matches(pattern):
        p = pattern.casefold()
        return low == p or (p.endswith('/') and low.startswith(p))
    if ((rules.get('include') and not any(matches(p) for p in rules['include'])) or
            any(matches(p) for p in rules.get('exclude', []))):
        return None
    renames = [r for r in rules.get('rename', []) if matches(r['from'])]
    if renames:
        best = max(renames, key=lambda r: (not r['from'].endswith('/'), len(r['from'])))
        target = best['to'] + target[len(best['from']):]
    return target

# General apps: category-independent metadata, validated release path migration.
import hashlib
import tempfile
import time
from urllib.error import HTTPError
from urllib.request import build_opener, HTTPRedirectHandler
from datetime import timezone
from email.utils import parsedate_to_datetime

SPECIAL_GROUPS = {'CFW', 'ASAP', 'L4T', 'Firmware', 'RetroArch Cores'}
SHA = re.compile(r'[0-9a-fA-F]{64}')
CDN = 'https://switch.cdn.fortheusers.org/'


def apply_fields(entry, fields):
    if all(entry.get(k) == v for k, v in fields.items()):
        return False
    entry.update(fields)
    return True


def general_module_root(path):
    m = re.match(r'atmosphere/contents/[0-9a-f]{16}/', path)
    return m.group(0) if m else ''


def general_destination_syntax(path):
    return (safe_install_path(path) and not any(c in path for c in '*?<>|"') and
            not any(p.endswith(('.', ' ')) for p in path.split('/')))


def general_allowed_paths(install):
    if 'allowed_paths' not in install:
        return []
    paths = install['allowed_paths']
    if (not isinstance(paths, list) or not 1 <= len(paths) <= 128 or
            not all(isinstance(p, str) and general_destination_syntax(p.removesuffix('/')) for p in paths)):
        raise ValueError('Invalid install.allowed_paths')
    return [p.casefold() for p in paths]


def general_target_allowed(install, target, paths=None):
    if not general_destination_syntax(target):
        return False
    path = target.casefold()
    binary = install.get('binary', '').casefold()
    paths = general_allowed_paths(install) if paths is None else paths
    def under(root):
        return path == root or path.startswith(root + '/')
    def explicitly(exact=False, scope=''):
        return any(p.startswith(scope) and (path == p or (not exact and p.endswith('/') and path.startswith(p))) for p in paths)
    if under('switch/appstore') or under('retroarch/cores'):
        return False
    if path.startswith('switch/.overlays/ovlmenu.'):
        return path == 'switch/.overlays/ovlmenu.ovl' and explicitly(True)
    if path.startswith(('switch/', 'config/')):
        return not paths or explicitly()
    module = general_module_root(path)
    if module and len(path) > len(module):
        return explicitly(scope=module) if paths else binary.endswith('/exefs.nsp') and general_module_root(binary) == module
    if path.startswith('atmosphere/exefs_patches/'):
        return path.endswith('.ips') and explicitly(scope='atmosphere/exefs_patches/')
    if path.startswith('atmosphere/kips/'):
        return path.endswith('.kip') and explicitly(True)
    if path == 'atmosphere/exosphere.bin':
        return explicitly(True)
    # DinoRunNX uses the offline web applet; only its own HTML subtree is writable.
    dino = 'atmosphere/hbl_html/html-document/.htdocs/dino_run/'
    if path.startswith(dino) and len(path) > len(dino):
        return (binary == 'switch/dino.nro' and not paths and
                any(r.get('from') == 'sd/' + dino and r.get('to') == dino
                    for r in install.get('archive', {}).get('rename', [])))
    if under('atmosphere'):
        return False
    if path.startswith('bootloader/ini/'):
        return path.endswith('.ini') and '/' not in path[len('bootloader/ini/'):] and explicitly(True)
    if path == 'hbmenu.nro':
        return explicitly(True)
    if any(under(root) for root in ('bootloader', 'firmware', 'nintendo', 'emummc', 'system', 'backup', 'sept', 'warmboot_mariko')):
        return False
    return '/' in path and explicitly()


def general_primary_target(install, paths):
    binary = install.get('binary', '')
    if not isinstance(binary, str) or not general_target_allowed(install, binary, paths):
        return False
    path = binary.casefold()
    return (path.endswith(('.nro', '.ovl')) or
            (bool(general_module_root(path)) and path.endswith('/exefs.nsp')) or
            (path.startswith('bootloader/ini/') and path.endswith('.ini')))


def verify_install(component, files):
    install = component.get('install', {})
    if (not isinstance(install, dict) or install.get('uninstall_allowed') is not True or
            type(install.get('reboot_required', False)) is not bool or
            install.get('ini_patches') or any(install.get(k) is not False for k in
                ('overlay_runtime', 'optional_saltynx', 'cleanup_emuiibo', 'cleanup_missioncontrol',
                 'missioncontrol_controllers', 'saltynx_nologo') if k in install)):
        raise ValueError('Invalid general install policy')
    base, rules = archive_rules(install)
    paths = general_allowed_paths(install)
    if not general_primary_target(install, paths):
        raise ValueError('Invalid or unauthorized primary destination')
    targets = {}
    for name, info in files.items():
        target = archive_target(name, base, rules)
        if target is None:
            continue
        low = target.casefold()
        if not safe_install_path(target) or low in targets:
            raise ValueError('Unsafe or duplicate destination: ' + target)
        if not general_target_allowed(install, target, paths):
            raise ValueError('Destination not permitted by install policy: ' + target)
        if low.endswith(('.nro', '.ovl')):
            if switch2_asset(name) or switch2_asset(target):
                raise ValueError('Switch 2 executable rejected: ' + target)
            if not external_nro_valid(info):
                size, head = info
                raise ValueError(f'Invalid executable: {target}; size={size}, magic={head[16:20].hex()}, image={int.from_bytes(head[24:28], "little")}')
        if general_module_root(low) and low.endswith('/exefs.nsp') and (info[0] < 16 or info[1][:4] != b'PFS0'):
            raise ValueError('Invalid system module: ' + target)
        targets[low] = info
    if not targets:
        raise ValueError('No selected files; include/exclude apply after extract_dir; archive members: ' + ', '.join(sorted(files)[:12]))
    for target in targets:
        if any('/'.join(target.split('/')[:i]) in targets for i in range(1, len(target.split('/')))):
            raise ValueError('File/directory destination collision: ' + target)
    binary = install.get('binary')
    if binary and (binary.casefold() not in targets or not targets[binary.casefold()][0]):
        raise ValueError('Configured binary not selected: ' + binary + '; selected executables: ' + (', '.join(p for p in sorted(targets) if p.endswith(('.nro', '.ovl', '.nsp'))) or '(none)') + '; archive members: ' + ', '.join(sorted(files)[:12]))
    return targets


def resolve_release_archive(component, files, new_version, path_migrate=None):
    install = component.get('install', {})
    base, rules = archive_rules(install)
    old_version = str(component.get('version', '')).strip().lstrip('vV')
    new_version = str(new_version).strip().lstrip('vV')
    version_pattern = r'[0-9]+(?:\.[0-9]+)+(?:[-+][A-Za-z0-9]+(?:[.-][A-Za-z0-9]+)*)?'
    if old_version == new_version:
        return component
    if path_migrate is None:
        if not re.fullmatch(version_pattern, old_version) or not re.fullmatch(version_pattern, new_version):
            return component
        # Match complete version tokens, not e.g. 1.0 inside 11.0 or 1.0.1.
        token = re.compile(r'(?<![0-9])(?<![0-9]\.)' + re.escape(old_version)
                           + r'(?![0-9]|\.[0-9])', re.I)
        def migrate(path):
            return token.sub(lambda _: new_version, path)
    else:
        migrate = path_migrate
    def matches(path, pattern):
        low, p = path.casefold(), pattern.casefold()
        return low == p or (p.endswith('/') and low.startswith(p))
    members = [f'{base}/{name}' if base else name for name in files]
    required = [*rules.get('include', []), *(r['from'] for r in rules.get('rename', []))]
    excluded = rules.get('exclude', [])
    pairs = [(p, migrate(p)) for p in required if migrate(p) != p]
    exclusions = [(p, migrate(p)) for p in excluded if migrate(p) != p]
    if not pairs and not exclusions:
        return component
    def present(pattern):
        return any(matches(path, pattern) for path in members)
    if any(present(a) and present(b) for a, b in pairs + exclusions):
        raise ValueError('Ambiguous old/new versioned archive paths; manual review required')
    if not any(present(b) for _, b in pairs + exclusions):
        # Some projects retain their old archive layout even in a new release.
        if all(present(a) for a, _ in pairs):
            return component
        raise ValueError('Versioned archive source paths not found; manual review required')
    if any(present(a) or not present(b) for a, b in pairs):
        raise ValueError('Incomplete versioned archive migration; manual review required')
    if any(present(a) for a, _ in exclusions):
        raise ValueError('Mixed old/new exclusion paths; manual review required')
    migrated = dict(rules)
    for field in ('include', 'exclude'):
        if field in rules:
            migrated[field] = [migrate(p) for p in rules[field]]
    if 'rename' in rules:
        migrated['rename'] = [{**r, 'from': migrate(r['from'])} for r in rules['rename']]
    candidate = {**component, 'install': {**install, 'archive': migrated}}
    new_base, new_rules = archive_rules(candidate['install'])
    # Ensure a migrated archive prefix does not silently move the SD destination.
    # Reconstruct each corresponding old source using the longest matching rule.
    # Optional exclusions migrate too, even if the excluded member is absent.
    for name in files:
        target = archive_target(name, new_base, new_rules)
        path = f'{base}/{name}' if base else name
        relevant = [(a, b) for a, b in pairs + exclusions if matches(path, b)]
        if not relevant:
            if target != archive_target(name, base, rules):
                raise ValueError('Unexpected archive selection change')
            continue
        a, b = max(relevant, key=lambda pair: len(pair[1]))
        old_path = a + path[len(b):]
        if base and not old_path.casefold().startswith(base.casefold() + '/'):
            raise ValueError('Version migration would change extraction directory')
        old_name = old_path[len(base)+1:] if base else old_path
        previous_target = archive_target(old_name, base, rules)
        if (target is None) != (previous_target is None) or (
                target is not None and target.casefold() != previous_target.casefold()):
            raise ValueError('Version migration would change installation destination')
    return candidate


def resolve_release_binary(component, files, new_version, new_url):
    install = component.get('install', {})
    old = install.get('binary')
    if not old or not safe_install_path(old) or not old.casefold().endswith(('.nro', '.ovl')):
        return component
    base, rules = archive_rules(install)
    selected = [archive_target(name, base, rules) for name in files]
    selected = [target for target in selected if target is not None]
    if any(target.casefold() == old.casefold() for target in selected):
        return component
    old_path = Path(old)
    # For a single binary, the curated install path must match the old
    # asset's original filename. The release selector already chose
    # exactly one new asset; do not infer or move a renamed directory.
    old_asset = unquote(urlparse(component.get('download', '')).path.rsplit('/', 1)[-1])
    new_asset = unquote(urlparse(new_url).path.rsplit('/', 1)[-1])
    if (len(files) == 1 and old_path.name.casefold() == old_asset.casefold()
            and Path(old_asset).suffix.casefold() == Path(new_asset).suffix.casefold() == old_path.suffix.casefold()):
        matches = [target for target in selected
                   if Path(target).parent.as_posix().casefold() == old_path.parent.as_posix().casefold()
                   and Path(target).name.casefold() == new_asset.casefold()]
        if len(matches) == 1:
            return {**component, 'install': {**install, 'binary': matches[0]}}
    old_version = str(component.get('version', '')).strip()
    new_version = str(new_version).strip()
    # Keep the install directory and extension. Only accept the exact release
    # version substitution, not arbitrary alternative executables in a ZIP.
    if not old_version or not new_version or old_version == new_version:
        return component
    token = re.compile(r'(?<![0-9])' + re.escape(old_version.lstrip('vV')) + r'(?![0-9]|\.[0-9])', re.I)
    expected, replacements = token.subn(lambda _: new_version.lstrip('vV'), old_path.name)
    if replacements != 1 or expected == old_path.name:
        return component
    matches = [target for target in selected
               if Path(target).parent.as_posix().casefold() == old_path.parent.as_posix().casefold()
               and Path(target).name.casefold() == expected.casefold()
               and Path(target).suffix.casefold() == old_path.suffix.casefold()]
    if len(matches) != 1:
        return component
    return {**component, 'install': {**install, 'binary': matches[0]}}


def resolve_game_archive_layout(component, files, new_version, new_url):
    """Resolve one versioned directory using actual members, never guessed paths.

    Keep the existing extraction base and SD destination. Project the existing
    filters and renames onto the new source directory, then verify every mapping.
    Only Games use this fallback; all other categories keep the original rules.
    """
    install = component.get('install', {})
    base, rules = archive_rules(install)
    binary = install.get('binary', '')
    if not binary.casefold().endswith(('.nro', '.ovl')):
        raise ValueError('Game archive requires a configured executable')
    old_version = str(component.get('version', ''))
    version = new_version if new_version is not None else old_version

    def prefix(path, pattern):
        return path.casefold().startswith(pattern.casefold())

    def matches(path, pattern):
        return path.casefold() == pattern.casefold() or (pattern.endswith('/') and prefix(path, pattern))

    def version_tokens(value):
        # Only numeric version/tag spellings, never arbitrary words like latest.
        value = value.strip()
        if not re.fullmatch(r'(?i)(?:v?\d+(?:[._+-][a-z0-9]+)*|(?:beta|alpha|rc|r|build)[._-]?\d+(?:[._+-][a-z0-9]+)*)', value):
            return []
        raw = re.sub(r'^[vV](?=\d)', '', value)
        variants = {raw, raw.replace('.', '_'), raw.replace('.', '-'),
                    raw.replace('-', '_'), re.sub(r'[._-]', '_', raw)}
        # Prefer full tokens over shorter spellings; do not match 1.2 in 1.2.3.
        return sorted(variants, key=lambda s: (-len(s), s))

    def version_signature(folder, value, url):
        for token in version_tokens(value):
            mark = re.search(r'(?<![A-Za-z0-9])(?:v(?=\d))?' + re.escape(token) +
                             r'(?![A-Za-z0-9]|[._-]\d)', folder, re.I)
            if mark:
                return re.sub(r'[._ -]+', '', folder[:mark.start()] + folder[mark.end():]).casefold(), True
        # Fallback for tags such as 'latest': only the exact archive stem may
        # supply a version token, and only if it has an explicit version shape.
        stem = Path(unquote(urlparse(url).path.rsplit('/', 1)[-1])).stem
        if folder.casefold() == stem.casefold():
            mark = re.search(r'(?<![A-Za-z0-9])(?:v?\d+(?:[._-]\d+)+|(?:beta|alpha|rc|r|build)[._-]?\d+)(?![A-Za-z0-9]|[._-]\d)', folder, re.I)
            if mark:
                return re.sub(r'[._ -]+', '', folder[:mark.start()] + folder[mark.end():]).casefold(), True
        return re.sub(r'[._ -]+', '', folder).casefold(), False

    # Also retain the existing migration of all explicitly versioned include,
    # exclude and rename sources, even when the primary executable does not
    # move. Preserve the original separators in dotted/underscore/beta tags.
    explicit_error = None
    if new_version is not None and version_tokens(old_version) and version_tokens(version):
        old_raw = re.sub(r'^[vV](?=\d)', '', old_version.strip())
        new_raw = re.sub(r'^[vV](?=\d)', '', version.strip())
        transforms = (lambda v: v, lambda v: v.replace('.', '_'),
                      lambda v: v.replace('.', '-'), lambda v: v.replace('-', '_'),
                      lambda v: re.sub(r'[._-]', '_', v))
        pairs = {}
        for transform in transforms:
            pairs.setdefault(transform(old_raw).casefold(), transform(new_raw))
        token = re.compile(r'(?<![A-Za-z0-9])(?P<v>v(?=\d))?(?P<version>' +
                           '|'.join(re.escape(k) for k in sorted(pairs, key=lambda k: (-len(k), k))) +
                           r')(?![A-Za-z0-9]|[._-]\d)', re.I)
        def migrate(path):
            return token.sub(lambda m: (m['v'] or '') + pairs[m['version'].casefold()], path)
        try:
            migrated = resolve_release_archive(component, files, version, path_migrate=migrate)
            if migrated is not component:
                targets = verify_install(migrated, files)
                print(f'Game archive: migrated explicit versioned source rules; fixed destination {binary}')
                return migrated, targets
        except ValueError as error:
            # Do not override evidence of two conflicting versions. A single
            # missing path may instead be a newly inserted versioned wrapper.
            if str(error).startswith(('Ambiguous old/new', 'Mixed old/new')):
                raise
            explicit_error = error

    def raw_name(path):
        if not base:
            return path
        return path[len(base)+1:] if prefix(path, base + '/') else None

    # Reverse the curated rename rules to recover the original source path(s).
    # Check the forward mapping, including include/exclude, before trusting one.
    sources = set()
    for rule in rules.get('rename', []):
        if matches(binary, rule['to']):
            sources.add(rule['from'] + binary[len(rule['to']):])
    sources = sorted(s for s in sources if raw_name(s) is not None and
                     (archive_target(raw_name(s), base, rules) or '').casefold() == binary.casefold())
    # Explicitly curated sources take priority over an implicit identity path.
    # Otherwise a previously resolved wrapper would produce two equivalent
    # candidates on every subsequent release.
    if not sources and raw_name(binary) is not None and (archive_target(raw_name(binary), base, rules) or '').casefold() == binary.casefold():
        sources = [binary]
    if not sources:
        raise ValueError('Cannot infer original game archive source')

    actual = {f'{base}/{name}' if base else name: name for name in files}
    base_depth = len(base.split('/')) if base else 0
    candidates = set()
    for source in sources:
        old = source.split('/')
        for path, name in actual.items():
            cur = path.split('/')
            if cur[-1].casefold() != old[-1].casefold() or not external_nro_valid(files[name]):
                continue
            for pos in range(base_depth, len(cur)-1):
                # One added enclosing directory, or one renamed directory.
                for inserted in (True, False):
                    if len(cur) != len(old) + int(inserted):
                        continue
                    if [s.casefold() for s in cur[:pos]] != [s.casefold() for s in old[:pos]]:
                        continue
                    if [s.casefold() for s in cur[pos+1:]] != [s.casefold() for s in old[pos+int(not inserted):]]:
                        continue
                    signature, marked = version_signature(cur[pos], version, new_url)
                    if not marked:
                        continue
                    if not inserted:
                        old_signature, _ = version_signature(old[pos], old_version, component.get('download', ''))
                        if cur[pos].casefold() == old[pos].casefold() or signature != old_signature:
                            continue
                    source_prefix = '/'.join(cur[:pos+1]) + '/'
                    virtual_parts = old[:pos+int(not inserted)]
                    virtual_prefix = '/'.join(virtual_parts) + '/' if virtual_parts else ''
                    # A member already mapped to the configured primary is not
                    # an alternative layout (e.g. repeated verification).
                    if (archive_target(name, base, rules) or '').casefold() != binary.casefold():
                        candidates.add((source_prefix, virtual_prefix))

    # An exact, already curated layout is preferred. If a second versioned
    # primary is also present, do not choose between the two silently.
    direct_error = None
    try:
        direct = component
        targets = verify_install(direct, files)
    except ValueError as error:
        direct_error = error
    else:
        if candidates:
            raise ValueError('Ambiguous direct and versioned game archive layouts')
        if explicit_error is not None:
            raise explicit_error
        return direct, targets
    if len(candidates) != 1:
        if candidates:
            raise ValueError('Ambiguous versioned game archive source directories')
        # Retain the pre-existing exact-token migration for cases involving
        # multiple curated source rules or a simultaneously versioned filename.
        if new_version is not None:
            migrated = resolve_release_archive(component, files, new_version)
            if migrated is not component:
                return migrated, verify_install(migrated, files)
        raise direct_error
    source_prefix, virtual_prefix = next(iter(candidates))
    if virtual_prefix and any(prefix(p, virtual_prefix) and not prefix(p, source_prefix) for p in actual):
        # For a wrapper inserted underneath the original directory, other
        # existing files may be intentional, but mixing both layouts is unsafe.
        raise ValueError('Mixed original and versioned game archive directories')

    def projected(pattern):
        if prefix(pattern, virtual_prefix):
            return [(source_prefix + pattern[len(virtual_prefix):], '')]
        if pattern.endswith('/') and prefix(virtual_prefix, pattern):
            return [(pattern, ''), (source_prefix, virtual_prefix[len(pattern):])]
        return [(pattern, '')]

    mapped = dict(rules)
    for field in ('include', 'exclude'):
        if field in rules:
            mapped[field] = list(dict.fromkeys(p for old in rules[field] for p, _ in projected(old)))
    renames = {}
    def add_rename(a, b):
        key = a.casefold()
        if key in renames and renames[key]['to'].casefold() != b.casefold():
            raise ValueError('Conflicting projected archive rename')
        renames[key] = {'from': a, 'to': b}
    for rule in rules.get('rename', []):
        for p, tail in projected(rule['from']):
            add_rename(p, rule['to'] + tail)

    # Supply a non-recursive mapping for paths not covered by explicit renames.
    # The client does not allow an empty rename destination; for a root wrapper
    # map its immediate children instead of renaming the wrapper to SD root.
    if virtual_prefix:
        # Do not add a broad fallback pointing into an old versioned
        # wrapper when the projected rules already map every selected file.
        if source_prefix.casefold() not in renames:
            uncovered = any(prefix(path, source_prefix) and
                            not any(matches(path, r['from']) for r in renames.values()) and
                            archive_target(raw_name(virtual_prefix + path[len(source_prefix):]), base, rules) is not None
                            for path in actual)
            if uncovered:
                add_rename(source_prefix, virtual_prefix)
    else:
        for path in actual:
            if not prefix(path, source_prefix):
                continue
            tail = path[len(source_prefix):]
            child = tail.split('/', 1)[0] + ('/' if '/' in tail else '')
            # Do not add a rename for excluded files or directories.
            if archive_target(tail, base, rules) is None:
                continue
            a = source_prefix + child
            if a.casefold() not in renames:
                add_rename(a, child)
    mapped['rename'] = list(renames.values())
    candidate = {**component, 'install': {**install, 'archive': mapped}}
    new_base, new_rules = archive_rules(candidate['install'])
    for path, name in actual.items():
        virtual = virtual_prefix + path[len(source_prefix):] if prefix(path, source_prefix) else path
        old_name = raw_name(virtual)
        if old_name is None:
            raise ValueError('Versioned folder mapping escapes extraction base')
        expected = archive_target(old_name, base, rules)
        result = archive_target(name, new_base, new_rules)
        if (expected is None) != (result is None) or (expected is not None and expected.casefold() != result.casefold()):
            raise ValueError('Versioned folder mapping changes selection or SD destination')
    targets = verify_install(candidate, files)
    print(f'Game archive: {source_prefix} -> {virtual_prefix or "(SD root)"}; fixed destination {binary}')
    return candidate, targets


def versionless_executable(name):
    """Strip only an explicit, delimited release version, not a game's number."""
    stem, ext = os.path.splitext(name)
    if ext.casefold() not in ('.nro', '.ovl'):
        return name
    # A dotted/underscored numeric version, or an explicitly marked v/beta/rc.
    # Preserve platform and edition suffixes (e.g. -Switch, -the-question).
    pattern = re.compile(r'(?i)[ _.-]+(?:v\d+(?:[._]\d+)*|\d+(?:[._]\d+)+|(?:beta|alpha|rc)[._-]?\d+)(?:pa|pb|[ab])?(?:[._-](?:alpha|beta|rc|pre|r|build)[._-]?\d*)?(?=$|[ _.-]+[A-Za-z])')
    return pattern.sub('', stem, count=1) + ext


def verify_raw_binary(component, files):
    # The client saves a standalone NRO/OVL directly to install.binary; archive
    # filters/renames are intentionally invalid for a raw asset in the client.
    if len(files) != 1:
        raise ValueError('Expected one standalone executable')
    install = component.get('install', {})
    base, rules = archive_rules(install)
    if any(rules.get(k) for k in ('include', 'exclude', 'rename')):
        raise ValueError('Standalone executable cannot use archive rules')
    binary = install.get('binary', '')
    name, info = next(iter(files.items()))
    if (not general_primary_target(install, general_allowed_paths(install)) or
            Path(binary).suffix.casefold() not in ('.nro', '.ovl') or
            Path(name).suffix.casefold() != Path(binary).suffix.casefold() or
            switch2_asset(name) or switch2_asset(binary) or not external_nro_valid(info)):
        raise ValueError('Invalid standalone executable destination or header')
    if (versionless_executable(name).casefold() != versionless_executable(Path(binary).name).casefold()):
        # A deliberately different fixed filename is allowed only for the exact
        # already-curated download, not an unrelated asset in a later release.
        old = unquote(urlparse(component.get('download', '')).path.rsplit('/', 1)[-1])
        if name.casefold() != old.casefold():
            raise ValueError('Standalone executable name changed unexpectedly')
    # Reuse all general install-policy checks with the actual client destination.
    virtual = {**component, 'install': {**install, 'extract_dir': '', 'archive': {}}}
    return verify_install(virtual, {binary: info})


def resolve_game_archive(component, files, new_version, new_url):
    """Resolve versioned primary filenames as well as folders, using exact renames.

    Virtualize only the primary executable name for the existing folder resolver.
    Then translate its rules back to real archive member names and verify again.
    Never rename arbitrary game data based only on a numeric-looking filename.
    """
    install = component['install']
    base, rules = archive_rules(install)
    binary = install['binary']
    expected = Path(binary).name
    # Recover the curated source filename, including an existing exact rename.
    explicit = [Path(r['from']).name for r in rules.get('rename', [])
                if not r['from'].endswith('/') and r['to'].casefold() == binary.casefold()]
    if len({p.casefold() for p in explicit}) > 1:
        raise ValueError('Ambiguous primary rename sources')
    source = explicit[0] if explicit else expected
    signature = versionless_executable(source).casefold()
    # Work with actual member names, never fabricate a download or a binary.
    # If no different filename matches, retain the existing directory resolver.
    aliases = {}
    virtual_files = {}
    seen = set()
    for name, info in files.items():
        leaf = Path(name).name
        virtual = name
        if (leaf.casefold() != source.casefold() and
                versionless_executable(leaf).casefold() == signature and
                external_nro_valid(info) and not switch2_asset(name)):
            virtual = name[:-len(leaf)] + source
            aliases[virtual] = name
        if virtual.casefold() in seen:
            raise ValueError('Ambiguous versioned game executable names')
        seen.add(virtual.casefold())
        virtual_files[virtual] = info
    if not aliases:
        return resolve_game_archive_layout(component, files, new_version, new_url)
    candidate, targets = resolve_game_archive_layout(component, virtual_files, new_version, new_url)
    candidate_install = candidate['install']
    candidate_base, candidate_rules = archive_rules(candidate_install)
    def full(name):
        return f'{candidate_base}/{name}' if candidate_base else name
    source_map = {full(v).casefold(): full(a) for v, a in aliases.items()}
    mapped = dict(candidate_rules)
    for field in ('include', 'exclude'):
        if field in mapped:
            mapped[field] = [source_map.get(p.casefold(), p) for p in mapped[field]]
    renames = {}
    def add(a, b):
        key = a.casefold()
        if key in renames and renames[key]['to'].casefold() != b.casefold():
            raise ValueError('Conflicting exact executable rename')
        renames[key] = {'from': a, 'to': b}
    for rule in candidate_rules.get('rename', []):
        add(source_map.get(rule['from'].casefold(), rule['from']), rule['to'])
    for virtual, actual in aliases.items():
        target = archive_target(virtual, candidate_base, candidate_rules)
        if target is None:
            continue
        if target.casefold() != binary.casefold():
            raise ValueError('Version-like executable outside primary destination; manual review required')
        if full(actual).casefold() != target.casefold():
            add(full(actual), target)
    mapped['rename'] = list(renames.values())
    result = {**candidate, 'install': {**candidate_install, 'archive': mapped}}
    result_base, result_rules = archive_rules(result['install'])
    for virtual in virtual_files:
        actual = aliases.get(virtual, virtual)
        if archive_target(virtual, candidate_base, candidate_rules) != archive_target(actual, result_base, result_rules):
            raise ValueError('Executable rename changes archive selection or destination')
    verified = verify_install(result, files)
    if verified != targets:
        raise ValueError('Executable rename changes verified output set')
    return result, verified


def download_verify(component, url, size=None, digest=None, md5=None, deadline=None, nightly=False, new_version=None):
    parsed = urlparse(url)
    name = unquote(parsed.path.rsplit('/', 1)[-1])
    ext = Path(name).suffix.lower()
    if parsed.scheme != 'https' or parsed.username or parsed.password or parsed.port or parsed.query or parsed.fragment:
        raise ValueError('Invalid asset URL')
    if ext not in ('.nro', '.ovl', '.zip', '.7z') or not safe_install_path(name) or '/' in name or switch2_asset(name):
        raise ValueError('Unsupported asset: ' + name)
    allowed = {parsed.hostname}
    if parsed.hostname == 'github.com':
        allowed.update(('release-assets.githubusercontent.com', 'objects.githubusercontent.com', 'github-releases.githubusercontent.com'))
    def trusted(value):
        p = urlparse(value)
        return p.scheme == 'https' and p.hostname in allowed and not p.username and not p.password and not p.port
    class Redirect(HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            if not trusted(newurl):
                raise ValueError('Unexpected asset redirect')
            return super().redirect_request(req, fp, code, msg, headers, newurl)
    deadline = min(deadline or float('inf'), time.monotonic() + (600 if nightly else 180))
    hashes = hashlib.sha256(), hashlib.md5()
    count = 0
    with tempfile.TemporaryDirectory() as tmp:
        package = Path(tmp) / ('asset' + ext)
        request = Request(url, headers={'User-Agent': 'ASAP-NX-Catalog', 'Accept-Encoding': 'identity'})
        with build_opener(Redirect()).open(request, timeout=30) as response, package.open('wb') as output:
            if not trusted(response.geturl()):
                raise ValueError('Unexpected asset response')
            length = response.headers.get('Content-Length')
            modified = response.headers.get('Last-Modified')
            if length and not 0 < int(length) <= 768*1024**2:
                raise ValueError('Invalid asset length')
            while True:
                if time.monotonic() > deadline:
                    raise TimeoutError('Asset download budget')
                block = response.read(1024*1024)
                if not block:
                    break
                count += len(block)
                if count > 768*1024**2:
                    raise ValueError('Asset too large')
                output.write(block)
                for h in hashes:
                    h.update(block)
        sha = hashes[0].hexdigest()
        if not count or (length and count != int(length)) or (size and count != size):
            raise ValueError('Asset size mismatch')
        if (digest and sha != digest.lower()) or (md5 and hashes[1].hexdigest() != md5.lower()):
            raise ValueError('Asset hash mismatch')
        binary_digests = {} if nightly else None
        if ext in ('.zip', '.7z'):
            files = external_archive_files(package, seven=ext == '.7z', binary_digests=binary_digests, client_zip=True,
                                              game=component.get('category') == 'game' and not nightly)
        else:
            with package.open('rb') as stream:
                header = stream.read(128)
            if not external_nro_valid((count, header)):
                raise ValueError('Invalid NRO/OVL header')
            files = {name: (count, header)}
        validated = component
        if ext in ('.nro', '.ovl') and not nightly:
            targets = verify_raw_binary(component, files)
        elif ext in ('.zip', '.7z') and component.get('category') == 'game' and not nightly:
            validated, targets = resolve_game_archive(component, files, new_version, url)
        else:
            if new_version is not None and not nightly:
                validated = resolve_release_archive(component, files, new_version)
                validated = resolve_release_binary(validated, files, new_version, url)
            targets = verify_install(validated, files)
    fields = dict(size=count, sha256=sha)
    if validated is not component:
        fields["install"] = validated["install"]
    if nightly:
        binary = component['install']['binary']
        fields['binary_sha256'] = binary_digests[binary]
    return fields, modified


def general_entries(catalog):
    for group, entries in catalog.items():
        if group not in SPECIAL_GROUPS:
            for key, entry in entries.items():
                if isinstance(entry, dict) and not is_retroarch_nightly(entry):
                    yield group, key, entry


def is_retroarch_nightly(entry):
    return entry.get('download', '').startswith('https://buildbot.libretro.com/nightly/nintendo/switch/libnx/') and bool(re.search(r'/\d{4}-\d{2}-\d{2}_RetroArch\.7z$', entry['download']))


def same_url(a, b):
    if not isinstance(a, str) or not isinstance(b, str):
        return False
    left, right = urlparse(a), urlparse(b)
    if left.hostname == right.hostname == 'github.com':
        def key(p):
            parts = unquote(p.path).split('/')
            return p.scheme, p.netloc.lower(), '/'.join(parts[1:3]).casefold(), parts[3:], p.query, p.fragment
        return key(left) == key(right)
    return unquote(a) == unquote(b)


def general_release_tag_valid(tag):
    return (isinstance(tag, str) and 0 < len(tag.encode('utf-8')) <= 160 and
            all(re.fullmatch(r'[A-Za-z0-9_.+-]{1,160}', p) and not p.startswith('.') and
                '..' not in p and not p.endswith(('.', '.lock')) for p in tag.split('/')))


def update_general_release(entry, releases, total, deadline, label):
    changed = apply_fields(entry, {'download_count': total})
    old_url = entry.get('download', '')
    auto = entry.get('auto_update') is True
    pinned = [(r, a) for r in releases for a in r.get('assets', [])
              if a.get('state') == 'uploaded' and same_url(a.get('browser_download_url'), old_url)]
    if auto:
        scope = entry.get('release_scope', 'latest')
        if scope not in ('latest', 'all', 'prerelease'):
            raise ValueError('Unsupported general release scope: ' + str(scope))
        pattern = re.compile(entry['asset_pattern'])
        eligible = [r for r in releases if scope == 'all' or bool(r.get('prerelease')) == (scope == 'prerelease')]
        matches = []
        for r in eligible:
            assets = [a for a in r.get('assets', []) if a.get('state') == 'uploaded' and pattern.fullmatch(a['name']) and not switch2_asset(a['name'])]
            if assets:
                matches = [(r, a) for a in assets]
                break
        selection = entry.get('asset_selection', 'unique')
        if selection not in ('unique', 'latest_created'):
            raise ValueError('Unsupported asset selection: ' + str(selection))
        if selection == 'latest_created' and len(matches) > 1:
            from datetime import datetime
            try:
                dated = [(datetime.strptime(a['created_at'], '%Y-%m-%dT%H:%M:%SZ'), r, a)
                         for r, a in matches]
            except (KeyError, ValueError, TypeError):
                print(f'::warning::{label}: Missing or invalid asset creation date; existing release retained')
                return changed
            newest = max(t for t, _, _ in dated)
            matches = [(r, a) for t, r, a in dated if t == newest]
    else:
        matches = pinned
    if len(matches) != 1:
        if auto:
            scope_info = f'scope={scope}, pattern={entry["asset_pattern"]}'
            if matches:
                reason = 'Multiple matching assets: ' + ', '.join(
                    f'{r["tag_name"]}/{a["name"]}' for r, a in matches[:12])
            else:
                other = [(r, a) for r in releases for a in r.get('assets', [])
                         if a.get('state') == 'uploaded' and pattern.fullmatch(a['name'])]
                if other:
                    reason = 'Matching assets excluded by scope or Switch 2 filter: ' + ', '.join(
                        f'{r["tag_name"]}/{a["name"]} '
                        f'(prerelease={bool(r.get("prerelease"))}, switch2={switch2_asset(a["name"])})'
                        for r, a in other[:8])
                else:
                    candidates = [f'{r["tag_name"]}/{a["name"]}'
                                  for r in eligible[:3] for a in r.get('assets', [])
                                  if a.get('state') == 'uploaded']
                    reason = 'No matching asset; recent eligible assets: ' + (', '.join(candidates[:12]) or '(none)')
        else:
            scope_info = 'pinned release'
            reason = f'{len(matches)} exact URL matches for {old_url}'
        print(f'::warning::{label}: {reason}; {scope_info}; existing release retained')
        if not auto and not pinned and entry.get('install_ready') is True:
            changed |= apply_fields(entry, dict(install_ready=False, status='release_asset_changed_needs_review'))
        return changed
    release, asset = matches[0]
    if not general_release_tag_valid(release['tag_name']):
        raise ValueError('Invalid general release tag')
    metadata = release_asset_metadata(asset, entry['repository'], release['tag_name'])
    new_url, size = metadata['download'], metadata['size']
    same = same_url(old_url, new_url)
    published = release.get('published_at')
    old_sha = entry.get('sha256', '')
    publisher = metadata.get('sha256')
    if same and ((entry.get('size') and entry['size'] != size) or (publisher and old_sha and publisher != old_sha.lower())):
        print(f'::warning::{label}: Pinned asset content changed; manual review required')
        return changed | apply_fields(entry, dict(install_ready=False, status='release_asset_changed_needs_review'))
    if entry.get('status') == 'release_asset_changed_needs_review':
        return changed
    pending = (entry.get('install_ready') is False
               and entry.get('status') == 'pending_release_validation')
    if not same and (not auto or (entry.get('install_ready') is not True and not pending)):
        return changed
    if pending or not same or not SHA.fullmatch(str(old_sha)) or not entry.get('size'):
        # Validate the package before publishing any changed metadata or installation rules.
        next_version = re.sub(r"^[vV](?=\d)", "", release["tag_name"]) if not same else None
        verified, _ = download_verify(entry, new_url, size, publisher or (old_sha if same else None), deadline=deadline, new_version=next_version)
        metadata.update(verified)
        if label.startswith('Games/') and 'install' in verified:
            old_binary = entry.get('install', {}).get('binary', '')
            new_binary = verified['install'].get('binary', '')
            if old_binary and new_binary and old_binary != new_binary:
                for field in ('description', 'details'):
                    localized = entry.get(field)
                    if isinstance(localized, dict):
                        metadata[field] = {lang: text.replace('`sdmc:/' + old_binary + '`',
                                                            '`sdmc:/' + new_binary + '`')
                                           if isinstance(text, str) else text
                                           for lang, text in localized.items()}
        if pending:
            metadata.update(install_ready=True, status='archive_verified' if
                            Path(unquote(urlparse(new_url).path)).suffix.lower() in ('.zip', '.7z')
                            else 'raw_binary_verified')
    if not same:
        metadata['version'] = re.sub(r'^[vV](?=\d)', '', release['tag_name'])
    else:
        metadata.pop('download', None)  # Preserve the exact curated URL spelling.
    if published:
        metadata['updated'] = published
    return changed | apply_fields(entry, metadata)


def external_packages():
    with urlopen(Request(CDN + 'repo.json', headers={'User-Agent': 'ASAP-NX-Catalog'}), timeout=45) as response:
        if response.geturl() != CDN + 'repo.json':
            raise ValueError('Unexpected catalog redirect')
        data = response.read(32*1024**2 + 1)
    if len(data) > 32*1024**2:
        raise ValueError('External catalog too large')
    packages = json.loads(data)['packages']
    by_name = {}
    for item in packages:
        key = item['name'].casefold()
        if key in by_name:
            by_name[key] = None
        else:
            by_name[key] = item
    return by_name


def external_metadata(entry, packages, deadline):
    url = entry.get('download', '')
    parsed = urlparse(url)
    filename = unquote(parsed.path.rsplit('/', 1)[-1])
    package_id = filename.removesuffix('.zip') if url.startswith(CDN + 'zips/') else (
        'scummvm' if parsed.hostname == 'downloads.scummvm.org' else None)
    package = packages.get(package_id.casefold()) if package_id else None
    changed = False
    if package and type(package.get('app_dls')) is int and package['app_dls'] > 0:
        changed = apply_fields(entry, {'download_count': package['app_dls']})
    # Fill missing release dates without changing the pinned CDN version.
    if (url.startswith(CDN + 'zips/') and package and not entry.get('updated')
            and general_version_key(package.get('version')) == general_version_key(entry.get('version'))
            and general_version_key(entry.get('version'))):
        from datetime import datetime
        date = package.get('updated')
        if isinstance(date, str):
            date = date.strip()
            for fmt in ('%Y-%m-%d', '%d/%m/%Y', '%Y-%m-%dT%H:%M:%SZ'):
                try:
                    normalized = datetime.strptime(date, fmt).date().isoformat()
                except ValueError:
                    continue
                changed |= apply_fields(entry, {'updated': normalized})
                break
    if entry.get('status') == 'release_asset_changed_needs_review':
        return changed
    # A manually reviewed invalid external executable remains blocked.
    # Reset status to pending_release_validation after replacing the package.
    if entry.get('install_ready') is False and entry.get('status') == 'invalid_executable_needs_review':
        print(f'::notice::External package held for invalid executable review: {url}')
        return changed
    pending = (entry.get('install_ready') is False
               and entry.get('status') == 'pending_release_validation')
    if pending or not SHA.fullmatch(str(entry.get('sha256', ''))) or not entry.get('size'):
        # The CDN's hash is only authoritative for the matching package version.
        md5 = None
        if url.startswith(CDN + 'zips/'):
            if not package or general_version_key(package.get('version')) != general_version_key(entry.get('version')):
                raise ValueError('CDN package version not confirmed')
            md5 = package.get('md5')
            if not re.fullmatch(r'[0-9a-fA-F]{32}', str(md5)):
                raise ValueError('CDN package hash missing')
        fields, _ = download_verify(entry, url, entry.get('size'), entry.get('sha256'), md5, deadline)
        if pending:
            fields.update(install_ready=True, status='archive_verified' if
                          Path(unquote(parsed.path)).suffix.lower() in ('.zip', '.7z')
                          else 'raw_binary_verified')
        changed |= apply_fields(entry, fields)
    return changed


def refresh_general(catalog):
    deadline = time.monotonic() + 900
    requests = 0
    grouped = {}
    external = []
    for group, key, entry in general_entries(catalog):
        repo = entry.get('repository', '')
        url = entry.get('download', '')
        # New catalog-only entries may omit the pinned URL until the
        # first successful release/asset validation. Do not treat an
        # explicitly configured external download as a GitHub release.
        pending_github = (not url and entry.get('auto_update') is True and
                          entry.get('install_ready') is False and
                          entry.get('status') == 'pending_release_validation' and
                          isinstance(entry.get('asset_pattern'), str))
        if urlparse(url).hostname != 'github.com' and not pending_github:
            external.append((group, key, entry))
            continue
        if re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repo):
            grouped.setdefault(repo.casefold(), (repo, []))[1].append((group, key, entry))
    def page(repo, number):
        nonlocal requests
        if requests >= 500 or time.monotonic() >= deadline:
            raise GeneralMetadataPause('General request/time budget reached')
        requests += 1
        request = Request(f'https://api.github.com/repos/{repo}/releases?per_page=100&page={number}', headers={
            'Authorization': 'Bearer ' + os.environ['GH_TOKEN'], 'Accept': 'application/vnd.github+json',
            'X-GitHub-Api-Version': '2022-11-28', 'User-Agent': 'ASAP-NX-Catalog'})
        try:
            with urlopen(request, timeout=20) as response:
                if int(response.headers.get('X-RateLimit-Remaining', '1000')) < 100:
                    raise GeneralMetadataPause('GitHub API reserve reached')
                return json.load(response)
        except HTTPError as error:
            if error.code in (403, 429):
                raise GeneralMetadataPause(f'GitHub rate limit ({error.code})') from error
            raise
    changed = False
    try:
        packages = external_packages()
    except Exception as error:
        print(f'::warning::External counts retained: {error}')
        packages = {}
    # RetroArch's download count uses its published HB App Store package ID.
    retro = catalog.get('Emulators', {}).get('RetroArch', {})
    retro_count = (packages.get('retronx') or {}).get('app_dls')
    if retro and type(retro_count) is int and retro_count > 0:
        changed |= apply_fields(retro, {'download_count': retro_count})
    for group, key, entry in external:
        if time.monotonic() >= deadline:
            break
        before = dict(entry)
        try:
            changed |= external_metadata(entry, packages, deadline)
        except Exception as error:
            print(f'::warning::{group}/{key}: {error}')
        changed |= before != entry
    for repo, entries in grouped.values():
        try:
            releases, total = release_history(repo, page)
        except GeneralMetadataPause as error:
            print(f'::warning::{error}; remaining entries retained')
            break
        except Exception as error:
            print(f'::warning::{repo}: {error}')
            continue
        for group, key, entry in entries:
            before = dict(entry)
            try:
                changed |= update_general_release(entry, releases, total, deadline, f'{group}/{key}')
            except Exception as error:
                print(f'::warning::{group}/{key}: {error}')
            changed |= before != entry
    return changed


def validate_external_package(key, component, url, version=None):
    import tempfile, hashlib, time
    from datetime import timezone
    from email.utils import parsedate_to_datetime
    parsed=urlparse(url)
    host='buildbot.libretro.com'
    if parsed.scheme!='https' or parsed.netloc!=host or parsed.query or parsed.fragment:
        raise ValueError('Unexpected external source')
    digest=hashlib.sha256(); size=0; deadline=time.monotonic()+600
    with tempfile.TemporaryDirectory() as tmp:
        package=Path(tmp)/('package.7z' if key=='RetroArch' else 'package.zip')
        with urlopen(Request(url,headers={'User-Agent':'ASAP-NX-Catalog','Accept-Encoding':'identity'}),timeout=45) as r, package.open('wb') as f:
            if r.geturl()!=url: raise ValueError('Unexpected external redirect')
            expected=int(r.headers['Content-Length']) if r.headers.get('Content-Length') else None
            modified=r.headers.get('Last-Modified')
            if expected is not None and not 128<=expected<=768*1024**2: raise ValueError('Invalid external size')
            while True:
                if time.monotonic()>deadline: raise TimeoutError('External download budget')
                b=r.read(1024*1024)
                if not b: break
                size+=len(b)
                if size>768*1024**2: raise ValueError('External size limit')
                digest.update(b); f.write(b)
        if size<128 or (expected is not None and size!=expected): raise ValueError('Truncated download')
        sha=digest.hexdigest()
        previous=component.get('sha256') if component.get('download')==url else None
        if previous and previous.lower()!=sha: raise ValueError('Published SHA256 mismatch')
        binary_digests={}
        policy=external_install_policy(key,external_archive_files(package,key=='RetroArch',binary_digests))
    fields=dict(download=url,size=size,sha256=sha,install_ready=True)
    if key=='RetroArch':
        fields['binary_sha256']=binary_digests[policy['binary']]
    if version: fields['version']=version
    if modified: fields['updated']=parsedate_to_datetime(modified).astimezone(timezone.utc).isoformat().replace('+00:00','Z')
    component.update(fields); component.pop('status',None)
    print(f'{key}: verified {size} bytes, SHA256 {sha}, {policy["binary"]}')
    return True

def refresh_retroarch_nightly(catalog):
    from datetime import date
    from html.parser import HTMLParser
    from urllib.parse import urljoin

    base = 'https://buildbot.libretro.com/nightly/nintendo/switch/libnx/'
    component = catalog.get('Emulators', {}).get('RetroArch')
    if not isinstance(component, dict) or component.get('auto_update') is not True:
        return False

    class Links(HTMLParser):
        def __init__(self):
            super().__init__()
            self.names = set()
        def handle_starttag(self, tag, attrs):
            if tag != 'a':
                return
            href = dict(attrs).get('href') or ''
            url = urljoin(base, href)
            if not url.startswith(base):
                return
            name = url[len(base):]
            if not re.fullmatch(r'\d{4}-\d{2}-\d{2}_RetroArch\.7z', name):
                return
            try:
                date.fromisoformat(name[:10])
            except ValueError:
                return
            self.names.add(name)

    def fetch(url):
        response = urlopen(Request(url, headers={'User-Agent': 'ASAP-NX-Catalog', 'Accept-Encoding': 'identity'}), timeout=45)
        if response.geturl() != url:
            response.close()
            raise ValueError('Unexpected Buildbot redirect')
        return response

    try:
        with fetch(base) as response:
            page = response.read(2 * 1024 * 1024 + 1)
        if len(page) > 2 * 1024 * 1024:
            raise ValueError('Buildbot listing too large')
        links = Links()
        links.feed(page.decode('utf-8'))
        if not links.names:
            raise ValueError('No dated Switch Nightly assets found')
        name = max(links.names)
        version, url = name[:10], base + name
        previous = str(component.get('version', ''))
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}', previous) and version < previous:
            return False
        if (component.get('download') == url and component.get('version') == version
            and component.get('install_ready') is True
            and re.fullmatch(r'[0-9a-f]{64}', str(component.get('sha256', '')))
            and re.fullmatch(r'[0-9a-f]{64}', str(component.get('binary_sha256', '')))
            and type(component.get('size')) is int and component['size'] > 0):
            print('RetroArch Nightly: unchanged ' + version)
            return False
        fields, modified = download_verify(component, url,
            component.get('size') if component.get('download') == url else None,
            component.get('sha256') if component.get('download') == url else None,
            nightly=True)
        fields.update(download=url, version=version, install_ready=True)
        if modified:
            fields['updated'] = parsedate_to_datetime(modified).astimezone(timezone.utc).isoformat().replace('+00:00', 'Z')
        return apply_fields(component, fields)
    except Exception as error:
        print(f'::warning::RetroArch Nightly unchanged: {type(error).__name__}: {error}')
        return False

def refresh_libretro_cores(catalog):
    import hashlib, io, time, zipfile, stat
    from datetime import timezone
    from email.utils import parsedate_to_datetime
    from html.parser import HTMLParser
    from urllib.parse import urljoin
    base = 'https://buildbot.libretro.com/nightly/nintendo/switch/libnx/latest/'
    pattern = re.compile(r'[A-Za-z0-9_-]+_libretro_libnx\.nro\.zip')
    class Links(HTMLParser):
        def __init__(self):
            super().__init__(); self.names = set()
        def handle_starttag(self, tag, attrs):
            if tag == 'a':
                url = urljoin(base, dict(attrs).get('href') or '')
                if url.startswith(base) and pattern.fullmatch(url[len(base):]):
                    self.names.add(url[len(base):])
    def fetch(url, method='GET'):
        response = urlopen(Request(url, method=method, headers={'User-Agent':'ASAP-NX-Catalog','Accept-Encoding':'identity'}), timeout=45)
        if response.geturl() != url:
            response.close(); raise ValueError('Unexpected core redirect')
        return response
    try:
        with fetch(base) as response: page = response.read(4*1024*1024+1)
        if len(page)>4*1024*1024: raise ValueError('Listing too large')
        links=Links(); links.feed(page.decode('utf-8'))
        if not links.names or len(links.names)>500: raise ValueError('Invalid core listing')
    except Exception as error:
        print(f'::warning::Core listing unchanged: {error}'); return False
    cores=catalog.setdefault('RetroArch Cores', {})
    known={v.get('install',{}).get('binary','').split('/')[-1]+'.zip': k for k,v in cores.items()}
    changed=False; budget=2*1024**3; deadline=time.monotonic()+720
    # Unverified entries first so subsequent runs can finish initial provisioning.
    for name in sorted(links.names, key=lambda n: (bool(re.fullmatch('[0-9a-f]{64}',str(cores.get(known.get(n,''),{}).get('binary_sha256','')))), n.casefold())):
        if budget<=0 or time.monotonic()>deadline: break
        binary=name[:-4]; target='retroarch/cores/'+binary; url=base+name
        key=known.get(name,binary.removesuffix('_libretro_libnx.nro'))
        if key in cores and known.get(name)!=key: continue
        if key not in cores:
            cores[key]={'auto_update':True,'author':'Libretro contributors','asset_pattern':'^'+re.escape(name)+'$','download':url,'category':'retroarch_core','description':{'en-US':f'{key} core for RetroArch on Nintendo Switch.','ko':f'Nintendo Switch용 RetroArch {key} 코어.'},'install_ready':False,'status':'external_core_pending_validation','install':{'archive':{'include':[target]},'uninstall_allowed':True,'extract_dir':'retroarch/cores','binary':target}}
            changed=True
        entry=cores[key]
        if entry.get('auto_update') is not True: continue
        try:
            with fetch(url,'HEAD') as response:
                size=int(response.headers['Content-Length']); modified=response.headers['Last-Modified']
            updated=parsedate_to_datetime(modified).astimezone(timezone.utc).isoformat().replace('+00:00','Z')
            if entry.get('updated')==updated and entry.get('size')==size and re.fullmatch('[0-9a-f]{64}',str(entry.get('sha256',''))) and re.fullmatch('[0-9a-f]{64}',str(entry.get('binary_sha256',''))) and entry.get('install_ready') is True: continue
            if not 128<=size<=min(128*1024**2,budget): continue
            budget-=size
            with fetch(url) as response:
                if response.headers.get('Last-Modified')!=modified: raise ValueError('Core changed during refresh')
                data=response.read(size+1)
            if len(data)!=size: raise ValueError('Truncated core')
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                matches=[i for i in archive.infolist() if i.filename==binary]
                if len(matches)!=1: raise ValueError('Unexpected core layout')
                info=matches[0]
                if stat.S_ISLNK(info.external_attr>>16) or not 128<=info.file_size<=256*1024**2: raise ValueError('Unsafe core member')
                with archive.open(info) as stream:
                    header=stream.read(128)
                    if header[16:20]!=b'NRO0': raise ValueError('Invalid NRO header')
                    binary_hash=hashlib.sha256(header)
                    count=len(header)
                    while True:
                        if time.monotonic()>deadline: raise TimeoutError('Core validation budget')
                        block=stream.read(1024*1024)
                        if not block: break
                        count+=len(block)
                        if count>info.file_size: raise ValueError('Core member exceeds declared size')
                        binary_hash.update(block)
                    if count!=info.file_size: raise ValueError('Incomplete core member')
            entry.update(download=url,version=updated[:10],updated=updated,size=size,sha256=hashlib.sha256(data).hexdigest(),binary_sha256=binary_hash.hexdigest(),install_ready=True)
            entry.pop('status',None); changed=True
        except Exception as error:
            print(f'::warning::{key}: core unchanged: {error}')
    return changed


ENTRY_KEYS = ['auto_update', 'author', 'repository', 'asset_pattern', 'release_scope', 'asset_selection', 'version', 'download', 'size', 'sha256', 'binary_sha256', 'updated', 'download_count', 'icon_url', 'category', 'license', 'description', 'details', 'localized_assets', 'payloads', 'warehouse', 'versions', 'install_ready', 'status', 'install']
INSTALL_KEYS = ['uninstall_allowed', 'reboot_required', 'extract_dir', 'binary', 'archive', 'allowed_paths', 'overlay_runtime', 'optional_saltynx']
ARCHIVE_KEYS = ['include', 'exclude', 'strip_prefix', 'rename', 'preserve']
LOCALE_KEYS = ['en-US', 'en-GB', 'ko', 'ja', 'de', 'es-ES', 'es-419', 'fr-FR', 'fr-CA', 'it', 'nl', 'pt-PT', 'pt-BR', 'ru', 'zh-cn', 'zh-tw']

def ordered_keys(value, order):
    if not isinstance(value, dict):
        return value
    return {k: value[k] for k in order if k in value} | {
        k: value[k] for k in sorted(value.keys() - set(order), key=lambda k: (k.casefold(), k))
    }

def order_entry(entry):
    entry = ordered_keys(entry, ENTRY_KEYS)
    for key in ('description', 'details'):
        if key in entry:
            entry[key] = ordered_keys(entry[key], LOCALE_KEYS)
    if isinstance(entry.get('install'), dict):
        install = ordered_keys(entry['install'], INSTALL_KEYS)
        if 'archive' in install:
            install['archive'] = ordered_keys(install['archive'], ARCHIVE_KEYS)
        entry['install'] = install
    return entry


def format_catalog(catalog):
    sections = []
    for group, components in catalog.items():
        entries = []
        for name, entry in components.items():
            body = json.dumps(order_entry(entry), ensure_ascii=False, indent=2).replace('\n', '\n    ')
            entries.append('    ' + json.dumps(name, ensure_ascii=False) + ': ' + body)
        sections.append('  ' + json.dumps(group, ensure_ascii=False) + ': {\n' + ',\n\n'.join(entries) + '\n  }')
    return '{\n' + ',\n\n'.join(sections) + '\n}\n'


def initialize():
    catalog = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(catalog, dict) or not catalog:
        raise ValueError('Component catalog must be a non-empty object')
    if not {'ASAP', 'L4T', 'Firmware'} <= set(catalog):
        raise ValueError('Unexpected catalog groups')
    cfw = catalog.setdefault('CFW', {})
    if not isinstance(cfw, dict):
        raise ValueError('CFW must be an object')
    if 'hekate' not in cfw or not ('Atmosphere' in cfw or 'atmosphere' in cfw):
        raise ValueError('CFW entries must be configured in the catalog before updating')
    for group, entries in catalog.items():
        if not isinstance(entries, dict):
            raise ValueError(f'{group}: expected a component object')
    return dict(catalog=catalog, changed=False, succeeded=0, failures=[])


def refresh_component_group(state, group):
    catalog = state['catalog']
    components = [(group, key, component) for key, component in catalog[group].items()]
    changed = state['changed']
    succeeded = state['succeeded']
    failures = state['failures']
    for group, key, component in components:
        if not isinstance(component, dict) or type(component.get('auto_update')) is not bool:
            raise ValueError(f'{key}: auto_update must be true or false')
        if not component['auto_update']:
            print(f'{key}: manual entry, skipped')
            continue

        try:
            fields = update_component(key, component)
            if group in ('ASAP', 'CFW'):
                try:
                    fields['download_count'] = fetch_total_download_count(component['repository'])
                except Exception as error:
                    print(f'::warning::{key}: download count unchanged: {type(error).__name__}: {error}')
        except Exception as error:
            message = f'{key}: {type(error).__name__}: {error}'
            failures.append(message)
            print(f'::warning::{message}')
            continue

        succeeded += 1
        if any(component.get(k) != v for k, v in fields.items()):
            component.update(fields)
            changed = True
    state.update(changed=changed, succeeded=succeeded)


def refresh_warehouse(state):
    catalog = state['catalog']
    changed = state['changed']
    succeeded = state['succeeded']
    failures = state['failures']
    fpslocker = catalog['ASAP'].get('FPSLocker')
    if isinstance(fpslocker, dict) and fpslocker.get('auto_update') is True:
        try:
            warehouse = fetch_warehouse_metadata()
            if fpslocker.get('warehouse') != warehouse:
                fpslocker['warehouse'] = warehouse
                changed = True
            succeeded += 1
            print(f'FPSLocker-Warehouse: {warehouse["branch"]} @ {warehouse["commit"]}')
        except Exception as error:
            print(f'::warning::FPSLocker-Warehouse metadata unchanged: {type(error).__name__}: {error}')

    if failures:
        print(f'{len(failures)} component(s) failed; existing entries preserved.')
        if not succeeded:
            raise RuntimeError('All automatic component updates failed')
    state.update(changed=changed, succeeded=succeeded)


def refresh_shared_hbl(catalog):
    repo = 'switchbrew/nx-hbloader'
    prefix = f'https://github.com/{repo}/releases/download/'
    targets = []
    for group, key, entry in general_entries(catalog):
        install = entry.get('install')
        if not isinstance(install, dict):
            continue
        url = install.get('hbl_url', '')
        # Only update general apps already opted into official shared HBL.
        if (isinstance(url, str) and url.startswith(prefix) and
                re.fullmatch(r'[A-Za-z0-9_.+-]+/hbl\.nsp', url[len(prefix):]) and
                re.fullmatch(r'[0-9a-fA-F]{64}', str(install.get('hbl_sha256', '')))):
            targets.append((group, key, install))
    if not targets:
        return False

    try:
        release = fetch_release_json(repo, '/latest')
        if release.get('draft') is not False or release.get('prerelease') is not False:
            raise ValueError('Expected a stable HBL release')
        tag = release['tag_name']
        if not general_release_tag_valid(tag) or '/' in tag:
            raise ValueError('Invalid HBL release tag')
        assets = [a for a in release['assets']
                  if a.get('state') == 'uploaded' and a.get('name') == 'hbl.nsp']
        if len(assets) != 1:
            raise ValueError(f'Expected one uploaded hbl.nsp, found {len(assets)}')
        metadata = release_asset_metadata(assets[0], repo, tag)
        # Keep URL and digest pinned to the same release. Never downgrade
        # integrity checks when GitHub does not provide the asset digest.
        digest = metadata.get('sha256')
        if not digest:
            raise ValueError('Missing official HBL SHA-256')
        url = metadata['download']
        if url != f'{prefix}{tag}/hbl.nsp':
            raise ValueError('HBL URL is not compatible with the client policy')
        fields = dict(hbl_url=url, hbl_sha256=digest)
    except Exception as error:
        print(f'::warning::Shared HBL metadata unchanged: {type(error).__name__}: {error}')
        return False

    changed = False
    for group, key, install in targets:
        if any(install.get(k) != v for k, v in fields.items()):
            install.update(fields)
            changed = True
        print(f'{group}/{key}: shared HBL {tag}')
    return changed


def save_state(state):
    temporary = state_path.with_suffix('.tmp')
    temporary.write_text(json.dumps(state, ensure_ascii=False), encoding='utf-8')
    temporary.replace(state_path)


def validate_catalog_icons():
    import json
    from pathlib import Path, PurePosixPath
    from urllib.parse import unquote
    prefix = 'https://raw.githubusercontent.com/Yorunokyujitsu/ASAP-NX/catalog/'
    catalog = json.loads(Path('spheredock_catalog.json').read_text(encoding='utf-8'))
    for group, entries in catalog.items():
        for name, entry in entries.items():
            url = entry.get('icon_url')
            if not url:
                continue
            if not url.startswith(prefix):
                print(f'::warning::{group}/{name}: external icon URL')
                continue
            relative = PurePosixPath(unquote(url[len(prefix):]))
            if ('..' in relative.parts or len(relative.parts) < 3 or
                relative.parts[0] != 'icons' or relative.parts[1] not in catalog):
                raise ValueError(f'{group}/{name}: invalid catalog icon path: {relative}')
            if not Path(relative).is_file():
                raise FileNotFoundError(str(relative))


def main(stage):
    if stage == 'validate-icons':
        validate_catalog_icons()
        return

    if stage == 'prepare':
        save_state(initialize())
        return

    state = json.loads(state_path.read_text(encoding='utf-8'))
    catalog = state['catalog']
    if stage in ('CFW', 'ASAP', 'L4T', 'Firmware'):
        refresh_component_group(state, stage)
    elif stage == 'warehouse':
        refresh_warehouse(state)
    elif stage == 'hbl':
        state['changed'] |= refresh_shared_hbl(catalog)
    elif stage == 'retroarch':
        state['changed'] |= refresh_retroarch_nightly(catalog)
    elif stage == 'cores':
        state['changed'] |= refresh_libretro_cores(catalog)
    elif stage == 'general':
        state['changed'] |= refresh_general(catalog)
    elif stage == 'save':
        original = path.read_bytes()
        data = format_catalog(catalog)
        if b'\r\n' in original:
            data = data.replace('\n', '\r\n')
        encoded = data.encode('utf-8')
        if encoded != original:
            temp = path.with_suffix('.json.tmp')
            temp.write_bytes(encoded)
            temp.replace(path)
        return
    else:
        raise ValueError(f'Unknown stage: {stage}')
    save_state(state)


path = Path('spheredock_catalog.json')
state_path = Path(__file__).with_name('catalog-state.json')

if __name__ == '__main__':
    main(sys.argv[1])
