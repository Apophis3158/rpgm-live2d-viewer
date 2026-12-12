#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
RPGM Live2D Viewer - standalone local server for RPG Maker MZ Live2D assets.

- Serves the viewer UI plus the selected game folder under /game/.
- Scans <game>/assets (or standalone folders) for Cubism *.model3.json models
  and <game>/img/{titles1,titles2,pictures} for 16:9 background images.
- Parses RPG Maker MZ event commands to link motions with scene pictures & audio.
- Opens the browser automatically and exits on page close or idle timeout.

Usage:  python server.py
"""

import glob
import json
import mimetypes
import os
import re
import sys
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

TOOL_DIR = os.path.dirname(os.path.abspath(__file__))
VENDOR_DIR = os.path.join(TOOL_DIR, 'vendor')
CONF_PATH = os.path.join(TOOL_DIR, 'config.yaml')
LEGACY_CONF = os.path.join(TOOL_DIR, 'config.json')
LEGACY_PORT = os.path.join(TOOL_DIR, 'port.txt')
LOG_PATH = os.path.join(TOOL_DIR, 'server.log')
MAX_LOG_BYTES = 256 * 1024

CONF_HEADER = """\
RPGM Live2D Viewer configuration (auto-updated by the viewer).
  port       Preferred port. Increments automatically if occupied.
  root       Active RPG Maker MZ/MV game folder (or standalone Live2D folder).
  roots      Cached folder list (first entry is loaded by default).
  assetDirs  Non-standard asset subpaths discovered or chosen per game folder.
  prefs      Persisted Web UI preferences (language, volume, opacity, etc.).
"""

# pythonw has no console: send tracebacks to the log instead of losing them
if sys.stderr is None:
    try:
        sys.stderr = open(os.path.join(TOOL_DIR, 'server.log'), 'a', buffering=1, encoding='utf-8')
        sys.stdout = sys.stderr
    except Exception:
        pass

BASE_PORT = 8899
IDLE_LIMIT = float(os.environ.get('L2D_IDLE', '90'))   # no request for this long -> exit
GOODBYE_GRACE = 5.0          # seconds to wait after page close before exit

STATE = {
    'root': None,
    'roots': [],
    'asset_dirs': {},
    'prefs': {},
    'port': BASE_PORT,
    'started': time.time(),
    'last_ping': time.time(),
    'goodbye_at': 0.0,
}
LOCK = threading.Lock()
HTTPD = None


# ---------------------------------------------------------------- utilities

def trim_log():
    try:
        if os.path.isfile(LOG_PATH) and os.path.getsize(LOG_PATH) > MAX_LOG_BYTES:
            with open(LOG_PATH, 'rb') as f:
                f.seek(-MAX_LOG_BYTES // 2, os.SEEK_END)
                tail = f.read()
            nl = tail.find(b'\n')
            if nl >= 0:
                tail = tail[nl + 1:]
            with open(LOG_PATH, 'wb') as f:
                f.write(tail)
    except Exception:
        pass


def log(msg):
    line = time.strftime('%H:%M:%S ') + str(msg)
    try:
        with LOCK:
            with open(LOG_PATH, 'a', encoding='utf-8') as f:
                f.write(line + '\n')
    except Exception:
        pass


def read_conf():
    try:
        with open(CONF_PATH, encoding='utf-8') as f:
            return yaml_load(f.read())
    except Exception:
        return {}


def write_conf(data):
    try:
        with open(CONF_PATH, 'w', encoding='utf-8', newline='\n') as f:
            f.write(yaml_dump(data, CONF_HEADER))
    except Exception as e:
        log('write_conf failed: %r' % (e,))


# ---------------------------------------------------------------- mini yaml
# The config is a flat map plus one list of strings, so a dependency-free
# reader/writer is plenty. PyYAML is not guaranteed to be installed.

_PLAIN_RE = re.compile(r'^[A-Za-z0-9_][A-Za-z0-9_. /-]*$')


def _yaml_scalar(v):
    if v is None:
        return '~'
    if isinstance(v, bool):
        return 'true' if v else 'false'
    if isinstance(v, (int, float)):
        return repr(v)
    s = str(v)
    if (_PLAIN_RE.match(s)
            and s.lower() not in ('null', 'true', 'false', 'yes', 'no', 'on', 'off')
            and not re.fullmatch(r'-?\d+(?:\.\d+)?', s)):
        return s
    return "'" + s.replace("'", "''") + "'"


def yaml_dump(data, header=None):
    out = []
    if header:
        out.extend('# ' + line if line else '#' for line in header.splitlines())
    for k, v in data.items():
        if isinstance(v, dict):
            if not v:
                out.append('%s: {}' % k)
            else:
                out.append('%s:' % k)
                for sk, sv in v.items():
                    out.append('  %s: %s' % (_yaml_scalar(sk), _yaml_scalar(sv)))
        elif isinstance(v, (list, tuple)):
            if not v:
                out.append('%s: []' % k)
            else:
                out.append('%s:' % k)
                out.extend('  - ' + _yaml_scalar(item) for item in v)
        else:
            out.append('%s: %s' % (k, _yaml_scalar(v)))
    return '\n'.join(out) + '\n'


def _split_yaml_kv(line):
    """Split 'key: val' on the first ':' outside single/double quotes."""
    in_sq = False
    in_dq = False
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if ch == "'" and not in_dq:
            if in_sq and i + 1 < n and line[i + 1] == "'":
                i += 2
                continue
            in_sq = not in_sq
        elif ch == '"' and not in_sq:
            if in_dq and ch == '\\':
                i += 2
                continue
            in_dq = not in_dq
        elif ch == ':' and not in_sq and not in_dq:
            return line[:i], line[i + 1:]
        elif ch == '\\' and in_dq:
            i += 2
            continue
        i += 1
    return None, None


def _yaml_value(v):
    v = v.strip()
    if v[:1] == "'":
        buf, i = [], 1
        while i < len(v):
            if v[i] == "'":
                if i + 1 < len(v) and v[i + 1] == "'":
                    buf.append("'")
                    i += 2
                    continue
                break
            buf.append(v[i])
            i += 1
        return ''.join(buf)
    if v[:1] == '"':
        i = 1
        while i < len(v):
            if v[i] == '\\':
                i += 2
                continue
            if v[i] == '"':
                break
            i += 1
        try:
            return json.loads(v[:i + 1])
        except Exception:
            return v[1:i]
    v = re.sub(r'\s+#.*$', '', v).strip()
    if v == '{}':
        return {}
    if v.startswith('[') and v.endswith(']'):
        inner = v[1:-1].strip()
        return [_yaml_value(x) for x in inner.split(',')] if inner else []
    low = v.lower()
    if low in ('', '~', 'null'):
        return None
    if low in ('true', 'yes', 'on'):
        return True
    if low in ('false', 'no', 'off'):
        return False
    if re.fullmatch(r'-?\d+', v):
        return int(v)
    if re.fullmatch(r'-?\d*\.\d+', v):
        return float(v)
    return v


def yaml_load(text):
    data, cur_key, cur = {}, None, None
    for raw in text.splitlines():
        line = raw.rstrip()
        stripped = line.strip()
        if not stripped or stripped.startswith('#'):
            continue
        indent = len(line) - len(line.lstrip(' '))
        if indent > 0 and cur_key is not None:
            if stripped == '-' or stripped.startswith('- '):
                if cur is None:
                    cur = []
                    data[cur_key] = cur
                if isinstance(cur, list):
                    cur.append(_yaml_value(stripped[1:]))
                continue
            sk, sv = _split_yaml_kv(stripped)
            if sk is not None:
                if cur is None:
                    cur = {}
                    data[cur_key] = cur
                if isinstance(cur, dict):
                    sk_val = _yaml_value(sk) if sk[:1] in ("'", '"') else sk.strip()
                    cur[str(sk_val)] = _yaml_value(sv)
                continue
        k, v = _split_yaml_kv(line)
        if k is None:
            continue
        k = k.strip().strip('\'"')
        if not k:
            continue
        if v.strip() == '':
            cur_key = k
            cur = None
            data[k] = []
        else:
            cur_key = None
            cur = None
            data[k] = _yaml_value(v)
    return data


def _repair_json_text(txt):
    """Best-effort repair for hand-edited Live2D JSON (BOM, trailing commas, extra '}')."""
    txt = txt.lstrip('\ufeff').strip()
    try:
        return json.loads(txt)
    except Exception:
        pass
    cleaned = re.sub(r',\s*([}\]])', r'\1', txt)
    try:
        return json.loads(cleaned)
    except Exception:
        pass
    obj, _ = json.JSONDecoder().raw_decode(cleaned)
    return obj


def _load_json_lenient(path):
    with open(path, encoding='utf-8', errors='ignore') as f:
        return _repair_json_text(f.read())


def migrate_conf():
    """Old layout was config.json + port.txt; fold both into config.yaml once."""
    if os.path.exists(CONF_PATH):
        return
    data = {}
    try:
        if os.path.exists(LEGACY_CONF):
            with open(LEGACY_CONF, encoding='utf-8') as f:
                old = json.load(f)
            if isinstance(old, dict):
                data['root'] = old.get('root')
                data['roots'] = old.get('roots') or []
    except Exception as e:
        log('migrate: config.json unreadable %r' % (e,))
    try:
        if os.path.exists(LEGACY_PORT):
            with open(LEGACY_PORT, encoding='utf-8') as f:
                p = f.read().strip()
            if p.isdigit():
                data['port'] = int(p)
    except Exception:
        pass
    if not data:
        return
    ordered = {'port': data.pop('port', BASE_PORT)}
    ordered.update(data)
    write_conf(ordered)
    for legacy in (LEGACY_CONF, LEGACY_PORT):
        try:
            if os.path.exists(legacy):
                os.replace(legacy, legacy + '.bak')
        except Exception:
            pass
    log('migrated config.json/port.txt -> config.yaml')


def image_size(path):
    """Return (w, h) for png/jpeg/webp, or None."""
    try:
        with open(path, 'rb') as f:
            head = f.read(32)
            if head[:8] == b'\x89PNG\r\n\x1a\n':
                return int.from_bytes(head[16:20], 'big'), int.from_bytes(head[20:24], 'big')
            if head[:2] == b'\xff\xd8':
                f.seek(2)
                while True:
                    b = f.read(1)
                    if not b:
                        return None
                    if b != b'\xff':
                        continue
                    marker = f.read(1)
                    while marker == b'\xff':
                        marker = f.read(1)
                    if not marker:
                        return None
                    m = marker[0]
                    if m in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                             0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                        f.read(3)
                        h = int.from_bytes(f.read(2), 'big')
                        w = int.from_bytes(f.read(2), 'big')
                        return w, h
                    if m in (0xD8, 0xD9) or 0xD0 <= m <= 0xD7:
                        continue
                    seg = int.from_bytes(f.read(2), 'big')
                    f.seek(max(0, seg - 2), 1)
            if head[:4] == b'RIFF' and head[8:12] == b'WEBP':
                f.seek(12)
                while True:
                    ck = f.read(8)
                    if len(ck) < 8:
                        return None
                    fourcc, size = ck[:4], int.from_bytes(ck[4:8], 'little')
                    if fourcc == b'VP8X':
                        data = f.read(10)
                        w = int.from_bytes(data[4:7], 'little') + 1
                        h = int.from_bytes(data[7:10], 'little') + 1
                        return w, h
                    if fourcc == b'VP8 ':
                        data = f.read(10)
                        return int.from_bytes(data[6:8], 'little') & 0x3FFF, \
                               int.from_bytes(data[8:10], 'little') & 0x3FFF
                    f.seek(size + (size & 1), 1)
    except Exception:
        return None
    return None


_SKIP_ROOT_SUBS = {'node_modules', 'js', 'audio', 'data', 'movies', 'fonts',
                   'locales', 'swiftshader', 'save', 'save_skip', 'effects'}
_SKIP_IMG_SUBS = {'animations', 'battlebacks1', 'battlebacks2', 'characters',
                  'enemies', 'faces', 'fogs', 'lights', 'parallaxes',
                  'particles', 'pictures', 'spines', 'sv_actors', 'sv_enemies',
                  'system', 'tilesets', 'titles1', 'titles2', 'transitions'}


def _find_model3_files(base_dir, max_depth=4, limit=500):
    """Find *.model3.json under base_dir up to max_depth levels."""
    found = []
    if not base_dir or not os.path.isdir(base_dir):
        return found

    def _walk(cur, depth):
        if len(found) >= limit or depth > max_depth:
            return
        in_img = os.path.basename(cur).lower() == 'img'
        try:
            entries = sorted(os.scandir(cur), key=lambda e: e.name.lower())
        except OSError:
            return
        subdirs = []
        for e in entries:
            try:
                if e.is_file(follow_symlinks=False) and e.name.lower().endswith('.model3.json'):
                    found.append(e.path)
                    if len(found) >= limit:
                        return
                elif e.is_dir(follow_symlinks=False):
                    nm = e.name.lower()
                    if nm in SKIP_DIRS or nm.startswith('.'):
                        continue
                    if nm in _SKIP_ROOT_SUBS:
                        continue
                    if in_img and nm in _SKIP_IMG_SUBS:
                        continue
                    subdirs.append(e.path)
            except OSError:
                continue
        if depth < max_depth:
            for sd in subdirs:
                _walk(sd, depth + 1)
                if len(found) >= limit:
                    return

    _walk(base_dir, 0)
    return found


def _is_rpgm_root(p):
    """True for RPG Maker MV (www/) or MZ game root."""
    if not os.path.isdir(os.path.join(p, 'js')):
        return False
    return (os.path.isdir(os.path.join(p, 'data'))
            or os.path.isdir(os.path.join(p, 'img'))
            or os.path.isdir(os.path.join(p, 'assets')))


_PRESET_ASSET_SUBS = ('assets', 'models', 'live2d', os.path.join('img', 'live2d'))


def _has_rpgm_live2d_models(p):
    """True only if RPG Maker MV/MZ root actually contains at least one *.model3.json."""
    if not _is_rpgm_root(p):
        return False
    for sub in _PRESET_ASSET_SUBS:
        cand = os.path.join(p, sub)
        if os.path.isdir(cand) and _find_model3_files(cand, max_depth=3, limit=1):
            return True
    return bool(_find_model3_files(p, max_depth=3, limit=1))


def _display_root_name(p):
    """Show game folder name instead of 'www' for RPG Maker MV roots."""
    clean = str(p or '').rstrip('\\/')
    base = os.path.basename(clean)
    if base.lower() == 'www':
        parent_name = os.path.basename(os.path.dirname(clean))
        if parent_name:
            return parent_name
    return base or clean


def _norm_root_key(p):
    return os.path.normcase(os.path.normpath(os.path.abspath(p)))


def _common_rel_asset_dir(root, model_files):
    """Derive a clean relative asset container (e.g. 'custom_assets' or 'custom/live2d') from discovered files."""
    if not model_files:
        return ''
    parents = []
    for mj in model_files:
        rel_dir = os.path.relpath(os.path.dirname(mj), root).replace('\\', '/')
        if rel_dir in ('', '.'):
            return '.'
        parents.append(rel_dir.split('/'))
    # If all models sit under a shared top-level or 2-level folder, pick the longest common prefix
    # before the per-model folder.
    prefix = parents[0][:-1]
    for parts in parents[1:]:
        cand = parts[:-1]
        k = 0
        while k < len(prefix) and k < len(cand) and prefix[k].lower() == cand[k].lower():
            k += 1
        prefix = prefix[:k]
    return '/'.join(prefix) if prefix else '.'


def normalize_root(path):
    """Accept an RPG Maker MZ/MV root (including MV outer dir with www/), or any *.model3.json folder."""
    if not path:
        return None
    orig = os.path.abspath(path)
    if not os.path.isdir(orig):
        return None

    # RPG Maker MV outer directory containing Game.exe + www/
    www = os.path.join(orig, 'www')
    if _has_rpgm_live2d_models(www):
        return www

    p = orig
    for _ in range(3):
        if _has_rpgm_live2d_models(p):
            return p
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent

    # Fallback: accept any standalone Live2D asset folder containing *.model3.json
    if _find_model3_files(orig, max_depth=4, limit=1):
        return orig
    return None


def collapse(name):
    """hannna -> hana, hanna -> hana : merge obvious typos into one group."""
    return re.sub(r'(.)\1+', r'\1', name.lower())


def _url_join_rel(prefix, rel):
    parts = [urllib.parse.quote(seg) for seg in rel.replace('\\', '/').split('/') if seg]
    return prefix.rstrip('/') + '/' + '/'.join(parts)


def scan(root):
    models = []
    bgs = []
    sdk = {}
    errors = []
    asset_dir = ''
    asset_source = 'preset'

    if not root or not os.path.isdir(root):
        return {'root': root, 'models': [], 'bgs': [], 'sdk': {}, 'errors': ['Directory does not exist'],
                'assetDir': '', 'assetDirSource': 'none', 'isRpgm': False}

    is_rpgm = _is_rpgm_root(root)
    rkey = _norm_root_key(root)
    with LOCK:
        custom_rel = STATE['asset_dirs'].get(rkey)

    model_files = []
    seen_models = set()

    def _collect_from(base_dir, depth=3):
        if not os.path.isdir(base_dir):
            return
        for mj in _find_model3_files(base_dir, max_depth=depth):
            key = os.path.normcase(os.path.realpath(mj))
            if key not in seen_models:
                seen_models.add(key)
                model_files.append(mj)

    if custom_rel:
        cand = root if custom_rel == '.' else os.path.join(root, custom_rel.replace('/', os.sep))
        _collect_from(cand, depth=4)
        if model_files:
            asset_dir = custom_rel.replace('\\', '/')
            asset_source = 'custom'

    if not model_files:
        hit_subs = []
        for sub in _PRESET_ASSET_SUBS:
            cand = os.path.join(root, sub)
            before = len(model_files)
            _collect_from(cand, depth=3)
            if len(model_files) > before:
                hit_subs.append(sub.replace('\\', '/'))
        if hit_subs:
            asset_dir = ', '.join(hit_subs)
            asset_source = 'preset'

    if not model_files:
        _collect_from(root, depth=4)
        if model_files:
            discovered = _common_rel_asset_dir(root, model_files)
            asset_dir = discovered
            asset_source = 'auto'
            if is_rpgm and discovered and discovered != '.':
                with LOCK:
                    if STATE['asset_dirs'].get(rkey) != discovered:
                        STATE['asset_dirs'][rkey] = discovered
                save_conf()

    if model_files:
        raw = []
        dir_counts = {}
        for mj in model_files:
            rel_id = os.path.relpath(mj, root).replace('\\', '/')
            folder = os.path.dirname(mj)
            folder_name = os.path.basename(folder)
            file_stem = os.path.basename(mj)[:-len('.model3.json')]
            dir_counts[folder_name] = dir_counts.get(folder_name, 0) + 1
            try:
                j = _load_json_lenient(mj)
            except Exception:
                j = {}
            fr = j.get('FileReferences', {}) or {}
            motions_map = fr.get('Motions') or {}
            motion_total = sum(len(v) for v in motions_map.values() if isinstance(v, list))
            expr_total = len(fr.get('Expressions') or [])
            prefix_src = folder_name if folder != root else file_stem
            raw.append({
                'id': rel_id,
                'dir': folder_name,
                'name': file_stem,
                'modelUrl': _url_join_rel('/game', rel_id),
                'prefix': (re.match(r'[A-Za-z]+', prefix_src) or re.match(r'.*', prefix_src)).group(0) or prefix_src,
                'motions': motion_total,
                'expressions': expr_total,
                'textures': len(fr.get('Textures') or []),
            })
        # group by collapsed prefix, keep the most common original spelling as label
        groups = {}
        for item in raw:
            groups.setdefault(collapse(item['prefix']), []).append(item)
        labels = {}
        for key, items in groups.items():
            counts = {}
            for it in items:
                counts[it['prefix']] = counts.get(it['prefix'], 0) + 1
            labels[key] = sorted(counts.items(), key=lambda kv: (-kv[1], len(kv[0])))[0][0]
        order = []
        for item in raw:
            label = labels[collapse(item['prefix'])]
            if label not in order:
                order.append(label)
        for item in raw:
            multi_in_dir = dir_counts.get(item['dir'], 0) > 1
            display_key = item['dir'] if (not multi_in_dir and item['name'].lower() == item['dir'].lower()) else (
                '%s / %s' % (item['dir'], item['name']) if multi_in_dir else item['name']
            )
            models.append({
                'id': item['id'],
                'dir': item['dir'],
                'name': item['name'],
                'display': display_key,
                'modelUrl': item['modelUrl'],
                'char': labels[collapse(item['prefix'])],
                'motions': item['motions'],
                'expressions': item['expressions'],
                'textures': item['textures'],
            })
        rank = {name: i for i, name in enumerate(order)}
        models.sort(key=lambda m: (rank.get(m['char'], 999), m['dir'].lower(), m['name'].lower()))
    else:
        errors.append('No *.model3.json model files found')

    target_ratio = 16.0 / 9.0
    for sub, label in (('titles1', 'Titles (titles1)'), ('titles2', 'Titles 2 (titles2)'), ('pictures', 'Pictures (pictures)')):
        folder = os.path.join(root, 'img', sub)
        if not os.path.isdir(folder):
            continue
        for name in sorted(os.listdir(folder)):
            if not name.lower().endswith(('.png', '.jpg', '.jpeg', '.webp')):
                continue
            size = image_size(os.path.join(folder, name))
            if not size or not size[1]:
                continue
            ratio = size[0] / float(size[1])
            if abs(ratio - target_ratio) > 0.02:
                continue
            bgs.append({
                'group': label,
                'file': name,
                'path': '/game/img/%s/%s' % (sub, urllib.parse.quote(name)),
                'w': size[0],
                'h': size[1],
            })

    def _is_pixi_v4(fp):
        try:
            with open(fp, encoding='utf-8', errors='ignore') as f:
                head = f.read(300)
            return 'pixi.js - v4.' in head or 'pixi.js v4.' in head
        except Exception:
            return False

    game_pixi = None
    for rel in ('js/libs/pixi.js', 'js/libs/pixi.min.js'):
        fp = os.path.join(root, rel)
        if os.path.isfile(fp):
            game_pixi = (rel, fp)
            break
    game_core = None
    for rel in ('js/plugins/live2dcubismcore.min.js', 'js/libs/live2dcubismcore.min.js', 'js/plugins/live2dcubismcore_min.js'):
        if os.path.isfile(os.path.join(root, rel)):
            game_core = rel
            break
    game_cubism4 = None
    for rel in ('js/plugins/cubism4ForMZ.js', 'js/libs/cubism4ForMZ.js'):
        if os.path.isfile(os.path.join(root, rel)):
            game_cubism4 = rel
            break

    sdk_fallback = False
    # cubism4ForMZ.js requires PIXI v5+. Never pair RPG Maker MV's PIXI v4 with vendor/cubism4ForMZ.js.
    use_game_stack = bool(game_pixi and game_cubism4 and not _is_pixi_v4(game_pixi[1]))
    if use_game_stack:
        sdk['pixi'] = '/game/' + game_pixi[0].replace('\\', '/')
        sdk['cubism4'] = '/game/' + game_cubism4.replace('\\', '/')
        if game_core:
            sdk['core'] = '/game/' + game_core.replace('\\', '/')
        elif os.path.isfile(os.path.join(VENDOR_DIR, 'live2dcubismcore.min.js')):
            sdk['core'] = '/vendor/live2dcubismcore.min.js'
            sdk_fallback = True
    else:
        for key, vendor_name in (('pixi', 'pixi.js'),
                                 ('core', 'live2dcubismcore.min.js'),
                                 ('cubism4', 'cubism4ForMZ.js')):
            if os.path.isfile(os.path.join(VENDOR_DIR, vendor_name)):
                sdk[key] = '/vendor/' + vendor_name
                sdk_fallback = True
    missing = [k for k in ('pixi', 'core', 'cubism4') if k not in sdk]
    if missing:
        errors.append('Missing Live2D runtime files: ' + ', '.join(missing) +
                      ' (requires game js/ or vendor/ fallback runtime)')

    return {
        'root': root,
        'models': models,
        'bgs': bgs,
        'sdk': sdk,
        'sdkFallback': sdk_fallback,
        'errors': errors,
        'fpsHints': fps_hints(root),
        'bgRatio': '16:9',
        'assetDir': asset_dir,
        'assetDirSource': asset_source,
        'isRpgm': is_rpgm,
    }


def state_payload():
    with LOCK:
        cur_root = STATE['root']
        cur_roots = list(STATE['roots'])
        cur_prefs = dict(STATE['prefs'])
    data = scan(cur_root)
    data['configured'] = bool(cur_root)
    data['ok'] = True
    data['prefs'] = cur_prefs
    roots = []
    for r in cur_roots:
        roots.append({
            'path': r,
            'name': _display_root_name(r),
            'exists': os.path.isdir(r),
            'current': os.path.normcase(r) == os.path.normcase(cur_root or ''),
        })
    data['roots'] = roots
    return data


def save_conf():
    with LOCK:
        port = STATE.get('port') or BASE_PORT
        cur_root = STATE['root']
        cur_roots = list(STATE['roots'])
        cur_assets = dict(STATE['asset_dirs'])
        cur_prefs = dict(STATE['prefs'])
        conf = read_conf()
        conf['port'] = port
        conf['root'] = cur_root
        conf['roots'] = cur_roots
        conf['assetDirs'] = cur_assets
        conf['prefs'] = cur_prefs
        write_conf(conf)


def looks_like_game(path):
    """True when path is an RPG Maker MZ/MV root (or www/) with actual *.model3.json files, or a Live2D folder."""
    try:
        if _has_rpgm_live2d_models(path) or _has_rpgm_live2d_models(os.path.join(path, 'www')):
            return True
        return bool(_find_model3_files(path, max_depth=1, limit=1))
    except OSError:
        return False


SKIP_DIRS = {'$recycle.bin', 'system volume information', 'recovery',
             'windows', 'windows.old', 'config.msi', 'perflogs'}


def list_dirs(path):
    """Sub-directories for the in-page folder browser. Empty path = drive list.
    If path does not exist, walk upward until an existing parent is found."""
    path = (path or '').strip().strip('"').strip("'")
    if not path:
        drives = []
        for ch in 'CDEFGHIJKLMNOPQRSTUVWXYZ':
            p = ch + ':\\'
            if os.path.isdir(p):
                drives.append({'name': ch + ':', 'path': p, 'game': looks_like_game(p)})
        return {'ok': True, 'path': '', 'parent': None, 'atRoot': True, 'entries': drives}

    norm = os.path.abspath(path)
    while norm and not os.path.isdir(norm):
        parent_try = os.path.dirname(norm)
        if parent_try == norm:
            norm = ''
            break
        norm = parent_try
    if not norm:
        return list_dirs('')

    drive, rest = os.path.splitdrive(norm)
    parent = '' if rest in ('\\', '/', '') else os.path.dirname(norm)

    entries = []
    try:
        with os.scandir(norm) as it:
            for e in it:
                try:
                    if not e.is_dir(follow_symlinks=False):
                        continue
                    nm = e.name
                    if nm.lower() in SKIP_DIRS or nm.startswith('$'):
                        continue
                    entries.append({'name': nm, 'path': e.path, 'game': looks_like_game(e.path)})
                except OSError:
                    continue
                if len(entries) >= 800:
                    break
    except OSError as ex:
        return {'ok': False, 'error': 'Cannot read directory: %s' % ex}

    entries.sort(key=lambda x: (not x['game'], x['name'].lower()))
    return {'ok': True, 'path': norm, 'parent': parent, 'atRoot': False,
            'isGame': looks_like_game(norm), 'entries': entries}


MOTION_CACHE = {}


def motion_meta(root, model_rel):
    """Per-motion & expression metadata out of *.model3.json (all motion groups)."""
    key = (root, model_rel)
    with LOCK:
        cached = MOTION_CACHE.get(key)
    if cached is not None:
        return cached

    rel_norm = model_rel.replace('\\', '/').lstrip('/')
    if not rel_norm.lower().endswith('.model3.json'):
        # Legacy caller passing folder name under assets/
        rel_norm = 'assets/%s/%s.model3.json' % (rel_norm, rel_norm)

    mp = os.path.realpath(os.path.join(root, rel_norm.replace('/', os.sep)))
    root_real = os.path.realpath(root)
    if mp != root_real and not mp.startswith(root_real + os.sep):
        return {'ok': False, 'error': 'Invalid model path'}
    base = os.path.dirname(mp)

    try:
        settings = _load_json_lenient(mp)
    except Exception as ex:
        return {'ok': False, 'error': 'Failed to read %s: %s' % (os.path.basename(mp), ex)}

    refs = settings.get('FileReferences') or {}
    motions_map = refs.get('Motions') or {}
    group_names = sorted(motions_map.keys(), key=lambda g: (0 if g == 'Idle' else 1, g.lower()))

    out = []
    groups = []
    idx = 0
    for gname in group_names:
        entries = motions_map.get(gname) or []
        if not isinstance(entries, list):
            continue
        groups.append({'name': gname, 'count': len(entries)})
        for gi, ent in enumerate(entries):
            if not isinstance(ent, dict):
                continue
            rel = ent.get('File') or ''
            item = {
                'i': idx,
                'group': gname,
                'groupIndex': gi,
                'file': rel,
                'duration': 0.0,
                'fps': 0.0,
                'loop': False,
                'curves': 0,
                'userdata': 0,
                'fadeIn': ent.get('FadeInTime'),
                'fadeOut': ent.get('FadeOutTime'),
            }
            try:
                meta = (_load_json_lenient(os.path.join(base, rel.replace('/', os.sep))).get('Meta') or {})
                item['duration'] = round(float(meta.get('Duration') or 0), 3)
                item['fps'] = float(meta.get('Fps') or 0)
                item['loop'] = bool(meta.get('Loop'))
                item['curves'] = int(meta.get('CurveCount') or 0)
                item['userdata'] = int(meta.get('UserDataCount') or 0)
            except Exception:
                pass
            out.append(item)
            idx += 1

    expressions = []
    for ei, ex in enumerate(refs.get('Expressions') or []):
        if not isinstance(ex, dict):
            continue
        fname = ex.get('File') or ''
        ename = ex.get('Name') or os.path.splitext(os.path.basename(fname))[0] or ('exp_%d' % (ei + 1))
        expressions.append({'i': ei, 'name': ename, 'file': fname})

    fps = max((m['fps'] for m in out), default=0.0) or 30.0
    res = {
        'ok': True,
        'model': rel_norm,
        'dir': os.path.basename(base),
        'fps': fps,
        'total': round(sum(m['duration'] for m in out), 2),
        'groups': groups,
        'motions': out,
        'expressions': expressions,
    }
    with LOCK:
        MOTION_CACHE[key] = res
    return res


# ---------------------------------------------------------------- motion media
#
# The game never stores "this motion goes with this audio" anywhere: it is implied
# by the event command stream. Live2DInterfaceMZ's `motion` plugin command is
# followed (or preceded) by PlaySE / PlayBGM / PlayBGS, and the scene's pictures
# are put up before it. So we replay every event page and read those neighbours.

MEDIA_CACHE = {}
MOTION_NAME_RE = re.compile(r'^m_?(\d+)$')
# RPG Maker event codes: 241 Play BGM, 245 Play BGS, 250 Play SE (242/246 are Fadeout BGM/BGS)
AUDIO_KIND = {250: 'se', 241: 'bgm', 245: 'bgs'}
PLAYABLE_AUDIO_EXTS = ('.ogg', '.m4a', '.mp3', '.wav', '.webm')
SKIP_CONTINUATION_CODES = (401, 405, 655, 657)


def norm_motion_name(name):
    n = str(name or '').strip().lower().replace('-', '_')
    m = MOTION_NAME_RE.match(n)
    return 'm_%02d' % int(m.group(1)) if m else n


def _audio_index(root):
    """Index only browser-playable audio files, ignoring encrypted formats (.rpgmvo, .ogg_, etc.)."""
    idx = {}
    for kind in ('se', 'bgm', 'bgs', 'me'):
        d = os.path.join(root, 'audio', kind)
        if not os.path.isdir(d):
            continue
        try:
            names = os.listdir(d)
        except OSError:
            continue
        for fn in names:
            stem, ext = os.path.splitext(fn)
            if ext.lower() not in PLAYABLE_AUDIO_EXTS:
                continue
            idx.setdefault(stem, {}).setdefault(kind, 'audio/%s/%s' % (kind, fn))
    return idx


def _audio_sig(cmd):
    """Return 'name|vol|pitch' for an RPG Maker audio command, or None if cleared/empty."""
    pp = cmd.get('parameters') or []
    if not pp:
        return None
    a = pp[0] if isinstance(pp[0], dict) else {'name': pp[0]}
    nm = str(a.get('name') or '')
    if not nm:
        return None
    try:
        vol = int(a.get('volume', 100))
    except Exception:
        vol = 100
    try:
        pitch = int(a.get('pitch', 100))
    except Exception:
        pitch = 100
    return '%s|%d|%d' % (nm, vol, pitch)


def _iter_event_lists(root):
    """Yield every command list (event page / common event / troop page)."""
    for f in sorted(glob.glob(os.path.join(root, 'data', '*.json'))):
        try:
            with open(f, encoding='utf-8') as fh:
                d = json.load(fh)
        except Exception:
            continue
        if isinstance(d, dict) and 'events' in d:
            for ev in (d.get('events') or []):
                if not ev:
                    continue
                for pg in (ev.get('pages') or []):
                    yield pg.get('list') or []
        elif isinstance(d, list):
            if f.endswith('CommonEvents.json'):
                for ce in d:
                    if ce:
                        yield ce.get('list') or []
            elif f.endswith('Troops.json'):
                for t in d:
                    if t:
                        for pg in (t.get('pages') or []):
                            yield pg.get('list') or []


def _is_motion_cmd(c):
    p = c.get('parameters') or []
    if c.get('code') == 357 and len(p) > 3 and p[1] == 'motion' and isinstance(p[3], dict):
        return True
    if c.get('code') == 356 and p:
        s = str(p[0] or '')
        return 'talklive2d ' in s.lower() and (' モーション ' in s or ' motion ' in s.lower())
    return False


def _load_plugins_json(root):
    path = os.path.join(root, 'js', 'plugins.js')
    try:
        with open(path, encoding='utf-8', errors='ignore') as f:
            s = f.read()
        body = s[s.find('['):s.rfind(']') + 1]
        body = re.sub(r',\s*([}\]])', r'\1', body)
        return json.loads(body)
    except Exception:
        return []


def _model_motion_stems(root):
    """Map {(folder_name, group_lower, 0_based_idx): norm_motion_stem} for MV index-based commands."""
    out = {}
    rkey = _norm_root_key(root)
    with LOCK:
        custom_rel = STATE['asset_dirs'].get(rkey)
    search_bases = []
    if custom_rel:
        search_bases.append(root if custom_rel == '.' else os.path.join(root, custom_rel.replace('/', os.sep)))
    for sub in _PRESET_ASSET_SUBS:
        search_bases.append(os.path.join(root, sub))

    model_files = []
    seen = set()
    for base in search_bases:
        if os.path.isdir(base):
            for mj in _find_model3_files(base, max_depth=4):
                k = os.path.normcase(os.path.realpath(mj))
                if k not in seen:
                    seen.add(k)
                    model_files.append(mj)
    if not model_files:
        model_files = _find_model3_files(root, max_depth=4)

    for mj in model_files:
        folder = os.path.basename(os.path.dirname(mj))
        try:
            j = _load_json_lenient(mj)
        except Exception:
            continue
        motions = (j.get('FileReferences') or {}).get('Motions') or {}
        for gname, entries in motions.items():
            if not isinstance(entries, list):
                continue
            for gi, ent in enumerate(entries):
                rel = (ent or {}).get('File') or ''
                stem = os.path.splitext(os.path.basename(rel))[0]
                if stem.lower().endswith('.motion3'):
                    stem = stem[:-8]
                if stem:
                    out[(folder, str(gname).lower(), gi)] = norm_motion_name(stem)
    return out


def _plugin_config(root):
    """Model display name -> asset folder, plus the picture layer the model sits on."""
    data = _load_plugins_json(root)
    plug = next(
        (x for x in data if x.get('name') in ('Live2DInterfaceMZ', 'Live2DInterfaceMV') and x.get('status', True)),
        None,
    ) or next(
        (x for x in data if x.get('name') in ('Live2DInterfaceMZ', 'Live2DInterfaceMV')),
        None,
    )
    if not plug:
        return {}, 1
    params = plug.get('parameters') or {}
    try:
        prio = int(float(params.get('pictpriority') or 1))
    except Exception:
        prio = 1
    if prio <= 0 or prio >= 100:
        prio = 1
    mapping = {}
    try:
        raw = json.loads(params.get('Modelcondition') or '[]')
    except Exception:
        raw = []
    for it in raw:
        if isinstance(it, str):
            try:
                it = json.loads(it)
            except Exception:
                continue
        if not isinstance(it, dict):
            continue
        fp = (it.get('folderpath') or '').rstrip('/').replace('\\', '/')
        if it.get('Modelname') and fp:
            mapping[it['Modelname']] = fp.split('/')[-1]
    return mapping, prio


def build_media(root):
    """{(folder, motion): {...}} for the whole game. Cached per root."""
    with LOCK:
        cached = MEDIA_CACHE.get(root)
    if cached is not None:
        return cached

    name2folder, prio = _plugin_config(root)
    stems = _model_motion_stems(root) if name2folder else {}
    audio = _audio_index(root)
    found = {}

    for cl in _iter_event_lists(root):
        visible = []          # [[pictureNumber, name], ...] in container order
        cur_bgm = None
        saved_bgm = None
        cur_bgs = None
        for i, c in enumerate(cl):
            code = c.get('code')
            p = c.get('parameters') or []

            if code == 241:                          # Play BGM
                cur_bgm = _audio_sig(c)
                continue
            if code == 242:                          # Fadeout BGM
                cur_bgm = None
                continue
            if code == 243:                          # Save BGM
                saved_bgm = cur_bgm
                continue
            if code == 244:                          # Resume BGM
                if saved_bgm is not None:
                    cur_bgm = saved_bgm
                continue
            if code == 245:                          # Play BGS
                cur_bgs = _audio_sig(c)
                continue
            if code == 246:                          # Fadeout BGS
                cur_bgs = None
                continue
            if code == 231 and len(p) > 1:           # Show Picture
                num, nm = p[0], str(p[1])
                visible = [v for v in visible if v[0] != num]
                visible.append([num, nm])
                continue
            if code == 235 and p:                    # Erase Picture
                visible = [v for v in visible if v[0] != p[0]]
                continue
            if code == 214:                          # Erase All Pictures
                visible = []
                continue
            if not _is_motion_cmd(c):
                continue

            folder = None
            motion_key = None
            if code == 357:
                args = p[3]
                folder = name2folder.get(args.get('modelName', ''))
                motion_key = norm_motion_name(args.get('motionName'))
            elif code == 356:
                toks = str(p[0] or '').split()
                if len(toks) >= 5 and toks[0].lower() == 'talklive2d' and toks[2].lower() in ('モーション', 'motion'):
                    folder = name2folder.get(toks[1])
                    if folder:
                        grp = toks[3].lower()
                        try:
                            idx0 = max(0, int(toks[4]) - 1)
                        except ValueError:
                            idx0 = -1
                        if idx0 >= 0:
                            motion_key = stems.get((folder, grp, idx0))

            if not folder or not motion_key:
                continue
            key = (folder, motion_key)
            rec = found.setdefault(key, {'se': {}, 'bgm': {}, 'bgs': {},
                                         'bg': {}, 'fg': {}})

            for idx, item in enumerate(visible):
                slot = 'bg' if idx < prio else 'fg'
                rec[slot][item[1]] = rec[slot].get(item[1], 0) + 1

            local_loop = {'bgm': False, 'bgs': False}
            for step in (-1, 1):                     # audio just around the motion
                j = i + step
                taken = 0
                while 0 <= j < len(cl) and taken < 8:
                    c2 = cl[j]
                    c2_code = c2.get('code')
                    if c2_code == 0 or _is_motion_cmd(c2):
                        break
                    if c2_code in SKIP_CONTINUATION_CODES:
                        j += step
                        continue
                    kind = AUDIO_KIND.get(c2_code)
                    if kind:
                        sig = _audio_sig(c2)
                        if sig:
                            rec[kind][sig] = rec[kind].get(sig, 0) + 1
                            if kind in local_loop:
                                local_loop[kind] = True
                    j += step
                    taken += 1

            if not local_loop['bgm'] and cur_bgm:
                rec['bgm'][cur_bgm] = rec['bgm'].get(cur_bgm, 0) + 1
            if not local_loop['bgs'] and cur_bgs:
                rec['bgs'][cur_bgs] = rec['bgs'].get(cur_bgs, 0) + 1

    def pick_audio(rec, kind):
        if not rec[kind]:
            return None
        sig = max(rec[kind].items(), key=lambda kv: kv[1])[0]
        nm, vol, pitch = sig.split('|')
        paths = audio.get(nm) or {}
        rel = paths.get(kind)
        if not rel:
            return None
        return {'name': nm, 'path': rel, 'volume': int(vol), 'pitch': int(pitch)}

    def pick_pic(rec, slot):
        if not rec[slot]:
            return None
        nm = max(rec[slot].items(), key=lambda kv: kv[1])[0]
        for ext in ('.png', '.jpg', '.jpeg', '.webp'):
            if os.path.exists(os.path.join(root, 'img', 'pictures', nm + ext)):
                return 'img/pictures/%s%s' % (nm, ext)
        return None

    out = {}
    for (folder, motion), rec in found.items():
        entry = {
            'se': pick_audio(rec, 'se'),
            'bgm': pick_audio(rec, 'bgm'),
            'bgs': pick_audio(rec, 'bgs'),
            'bg': pick_pic(rec, 'bg'),
            'fg': pick_pic(rec, 'fg'),
        }
        if any(entry.values()):
            out.setdefault(folder, {})[motion] = entry

    res = {'pictPriority': prio, 'models': out}
    with LOCK:
        MEDIA_CACHE[root] = res
    return res


def motion_media(root, mdir):
    if not root:
        return {'ok': False, 'error': 'No game directory selected'}
    data = build_media(root)
    return {'ok': True, 'dir': mdir, 'pictPriority': data['pictPriority'],
            'byName': data['models'].get(mdir, {})}


def fps_hints(root):
    """Low frame rates optionally declared by the assets."""
    hints = []
    if not root:
        return hints
    for rel in ('assets/rpgm-live2d-viewer.json', 'rpgm-live2d-viewer.json',
                'assets/live2d-player.json', 'live2d-player.json',
                'assets/fps.txt', 'assets/live2d-fps.txt'):
        fp = os.path.join(root, rel)
        if not os.path.isfile(fp):
            continue
        try:
            with open(fp, encoding='utf-8', errors='ignore') as f:
                txt = f.read().strip()
            if txt.startswith('{'):
                data = json.loads(txt)
                vals = data.get('fps') or data.get('Fps') or []
            else:
                vals = re.split(r'[,;\s]+', txt)
            if not isinstance(vals, list):
                vals = [vals]
            for v in vals:
                try:
                    f2 = float(v)
                except Exception:
                    continue
                if 1 <= f2 <= 240:
                    hints.append(round(f2, 2))
        except Exception:
            pass
    assets = os.path.join(root, 'assets')
    if os.path.isdir(assets):
        for name in sorted(os.listdir(assets)):
            mj = os.path.join(assets, name, name + '.model3.json')
            if not os.path.isfile(mj):
                continue
            try:
                with open(mj, encoding='utf-8') as f:
                    j = json.load(f)
            except Exception:
                continue
            for k in ('Fps', 'fps', 'FPS'):
                v = j.get(k)
                if isinstance(v, (int, float)) and 1 <= v <= 240:
                    hints.append(float(v))
    out = []
    for h in hints:
        if h not in out:
            out.append(h)
    return sorted(out)


# ---------------------------------------------------------------- handler

class QuietServer(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        # The browser hangs up mid-transfer all the time (switching models aborts
        # pending texture fetches, reloads, page close). socketserver dumps a full
        # traceback for each one, which floods server.log when running under pythonw.
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, ConnectionAbortedError,
                            BrokenPipeError, TimeoutError)):
            return
        super().handle_error(request, client_address)


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    server_version = 'RPGMLive2DViewer/2.0'

    def log_message(self, fmt, *args):
        pass

    def _check_local_request(self, is_api=False):
        host = (self.headers.get('Host') or '').split(':')[0].lower()
        if host and host not in ('127.0.0.1', 'localhost', '[::1]'):
            self._send(403, {'error': 'invalid host'})
            return False
        origin = self.headers.get('Origin')
        if origin and is_api:
            parsed_o = urllib.parse.urlparse(origin)
            if (parsed_o.hostname or '').lower() not in ('127.0.0.1', 'localhost', '::1'):
                self._send(403, {'error': 'forbidden origin'})
                return False
        return True

    def _send(self, code, body, ctype='application/json; charset=utf-8', extra=None, cache='no-store'):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode('utf-8')
        elif isinstance(body, str):
            body = body.encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', cache)
        if extra:
            for k, v in extra.items():
                self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def _file(self, path, cacheable=False):
        if not os.path.isfile(path):
            return self._send(404, {'error': 'not found', 'path': path})
        ctype = mimetypes.guess_type(path)[0] or 'application/octet-stream'
        if ctype.startswith('text/') or ctype in ('application/javascript', 'application/json'):
            ctype += '; charset=utf-8'
        if cacheable:
            cache_hdr = 'no-store' if path.lower().endswith('.json') else 'private, max-age=300'
        else:
            cache_hdr = 'no-store'
        try:
            size = os.path.getsize(path)
            rng = self.headers.get('Range')
            if rng and rng.startswith('bytes='):
                spec = rng[6:].split(',')[0].strip()
                start_s, _, end_s = spec.partition('-')
                if start_s == '':
                    length = int(end_s)
                    start = max(0, size - length)
                    end = size - 1
                else:
                    start = int(start_s)
                    end = int(end_s) if end_s else size - 1
                if start < 0 or start >= size or end < start:
                    return self._send(416, b'', ctype='text/plain',
                                      extra={'Content-Range': 'bytes */%d' % size})
                end = min(end, size - 1)
                with open(path, 'rb') as f:
                    f.seek(start)
                    data = f.read(end - start + 1)
                return self._send(
                    206, data, ctype,
                    extra={
                        'Accept-Ranges': 'bytes',
                        'Content-Range': 'bytes %d-%d/%d' % (start, end, size),
                    },
                    cache=cache_hdr,
                )
            with open(path, 'rb') as f:
                data = f.read()
            if cacheable and path.lower().endswith('.json'):
                try:
                    json.loads(data.decode('utf-8'))
                except Exception:
                    try:
                        repaired = _repair_json_text(data.decode('utf-8', errors='ignore'))
                        data = json.dumps(repaired, ensure_ascii=False).encode('utf-8')
                    except Exception:
                        pass
        except Exception as e:
            return self._send(500, {'error': repr(e)})
        self._send(200, data, ctype, extra={'Accept-Ranges': 'bytes'}, cache=cache_hdr)

    def _safe_join(self, base, rel):
        rel = urllib.parse.unquote(rel).replace('\\', '/').lstrip('/')
        full = os.path.realpath(os.path.join(base, rel))
        base_real = os.path.realpath(base)
        if full != base_real and not full.startswith(base_real + os.sep):
            return None
        return full

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if not self._check_local_request(is_api=path.startswith('/__api/')):
            return
        with LOCK:
            STATE['last_ping'] = time.time()
            cur_root = STATE['root']

        if path in ('/', '/index.html', '/viewer.html'):
            return self._file(os.path.join(TOOL_DIR, 'viewer.html'))
        if path == '/__api/state':
            return self._send(200, state_payload())
        if path == '/__api/ping':
            return self._send(200, {'ok': True, 't': time.time()})
        if path == '/__api/list':
            q = urllib.parse.parse_qs(parsed.query)
            return self._send(200, list_dirs((q.get('path') or [''])[0]))
        if path == '/__api/motions':
            q = urllib.parse.parse_qs(parsed.query)
            model_rel = (q.get('model') or q.get('dir') or [''])[0]
            if not cur_root:
                return self._send(200, {'ok': False, 'error': 'No game directory selected'})
            if not model_rel or '..' in model_rel.replace('\\', '/').split('/'):
                return self._send(200, {'ok': False, 'error': 'Invalid model path'})
            return self._send(200, motion_meta(cur_root, model_rel))
        if path == '/__api/media':
            q = urllib.parse.parse_qs(parsed.query)
            mdir = (q.get('dir') or [''])[0]
            if not mdir or '/' in mdir or '\\' in mdir or mdir in ('.', '..'):
                return self._send(200, {'ok': False, 'error': 'Invalid directory name'})
            return self._send(200, motion_media(cur_root, mdir))
        if path == '/__api/shutdown':
            self._send(200, {'ok': True})
            threading.Timer(0.3, shutdown).start()
            return
        if path.startswith('/game/'):
            if not cur_root:
                return self._send(403, {'error': 'no game folder selected'})
            full = self._safe_join(cur_root, path[len('/game/'):])
            if not full:
                return self._send(403, {'error': 'forbidden'})
            return self._file(full, cacheable=True)
        if path.startswith('/vendor/'):
            full = self._safe_join(VENDOR_DIR, path[len('/vendor/'):])
            if not full:
                return self._send(403, {'error': 'forbidden'})
            return self._file(full, cacheable=True)
        if path == '/favicon.ico':
            return self._send(204, b'')
        full = self._safe_join(TOOL_DIR, path)
        if not full:
            return self._send(403, {'error': 'forbidden'})
        return self._file(full)

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        if not self._check_local_request(is_api=True):
            return
        length = int(self.headers.get('Content-Length') or 0)
        raw = self.rfile.read(length) if length else b''
        with LOCK:
            STATE['last_ping'] = time.time()

        if parsed.path == '/__api/remove':
            try:
                payload = json.loads(raw.decode('utf-8') or '{}')
            except Exception:
                payload = {}
            return self._remove_root(payload.get('path', ''))

        if parsed.path == '/__api/root':
            try:
                payload = json.loads(raw.decode('utf-8') or '{}')
            except Exception:
                payload = {}
            return self._apply_root(payload.get('path', ''))

        if parsed.path == '/__api/prefs':
            try:
                payload = json.loads(raw.decode('utf-8') or '{}')
            except Exception:
                payload = {}
            return self._save_prefs(payload)

        if parsed.path == '/__api/assetdir':
            try:
                payload = json.loads(raw.decode('utf-8') or '{}')
            except Exception:
                payload = {}
            return self._apply_asset_dir(payload.get('path', ''))

        if parsed.path == '/__api/goodbye':
            with LOCK:
                STATE['goodbye_at'] = time.time()
            return self._send(200, {'ok': True})

        if parsed.path == '/__api/shutdown':
            self._send(200, {'ok': True})
            threading.Timer(0.3, shutdown).start()
            return

        return self._send(404, {'error': 'unknown endpoint'})

    def _save_prefs(self, payload):
        if not isinstance(payload, dict):
            return self._send(200, {'ok': False, 'error': 'Invalid prefs payload'})
        allowed = ('lang', 'vol', 'media', 'phys', 'follow', 'fpsv', 'bg', 'img', 'mode', 'settingsOpen', 'uiAlpha')
        with LOCK:
            for k in allowed:
                if k in payload and payload[k] is not None:
                    STATE['prefs'][k] = payload[k]
            prefs_copy = dict(STATE['prefs'])
        save_conf()
        return self._send(200, {'ok': True, 'prefs': prefs_copy})

    def _apply_asset_dir(self, path):
        with LOCK:
            cur_root = STATE['root']
        if not cur_root or not os.path.isdir(cur_root):
            return self._send(200, {'ok': False, 'error': 'No active game directory'})
        rkey = _norm_root_key(cur_root)
        raw_p = str(path or '').strip().strip('"').strip("'")
        if not raw_p:
            with LOCK:
                STATE['asset_dirs'].pop(rkey, None)
                MOTION_CACHE.clear()
            save_conf()
            data = state_payload()
            data['ok'] = True
            return self._send(200, data)

        # Allow relative subpath inside cur_root or an absolute path inside cur_root
        cand = raw_p if os.path.isabs(raw_p) else os.path.join(cur_root, raw_p.replace('/', os.sep))
        cand_real = os.path.realpath(cand)
        root_real = os.path.realpath(cur_root)
        if cand_real != root_real and not cand_real.startswith(root_real + os.sep):
            return self._send(200, {'ok': False, 'error': 'Asset folder must be inside the current game directory'})
        if not os.path.isdir(cand_real):
            return self._send(200, {'ok': False, 'error': 'Asset folder does not exist'})
        if not _find_model3_files(cand_real, max_depth=4, limit=1):
            return self._send(200, {'ok': False, 'error': 'No *.model3.json found in that asset folder'})
        rel = '.' if cand_real == root_real else os.path.relpath(cand_real, root_real).replace('\\', '/')
        with LOCK:
            STATE['asset_dirs'][rkey] = rel
            MOTION_CACHE.clear()
        save_conf()
        data = state_payload()
        data['ok'] = True
        return self._send(200, data)

    def _apply_root(self, path):
        root = normalize_root(path)
        if not root:
            return self._send(200, {'ok': False,
                                    'error': 'No RPG Maker MZ structure (assets/ + js/) or *.model3.json found in this folder'})
        probe = scan(root)
        if not probe['models']:
            return self._send(200, {'ok': False,
                                    'error': 'No *.model3.json found in this folder; previous directory kept'})
        with LOCK:
            STATE['root'] = root
            if root in STATE['roots']:
                STATE['roots'].remove(root)
            STATE['roots'].insert(0, root)
        save_conf()
        log('root = %s' % root)
        data = state_payload()
        data['ok'] = True
        return self._send(200, data)

    def _remove_root(self, path):
        if not path:
            data = state_payload()
            data['ok'] = True
            return self._send(200, data)
        target = os.path.normcase(os.path.normpath(os.path.abspath(path)))
        target_key = _norm_root_key(path)
        with LOCK:
            for r in list(STATE['roots']):
                if os.path.normcase(os.path.normpath(os.path.abspath(r))) == target:
                    STATE['roots'].remove(r)
                    STATE['asset_dirs'].pop(_norm_root_key(r), None)
                    MEDIA_CACHE.pop(r, None)
            STATE['asset_dirs'].pop(target_key, None)
            MEDIA_CACHE.pop(path, None)
            for k in [k for k in MOTION_CACHE if _norm_root_key(k[0]) == target_key]:
                MOTION_CACHE.pop(k, None)
            if STATE['root'] and os.path.normcase(os.path.normpath(os.path.abspath(STATE['root']))) == target:
                STATE['root'] = STATE['roots'][0] if STATE['roots'] else None
        save_conf()
        data = state_payload()
        data['ok'] = True
        return self._send(200, data)


# ---------------------------------------------------------------- lifecycle

def watchdog():
    while True:
        time.sleep(1.0)
        try:
            _watch_step()
        except Exception:
            import traceback
            log('watchdog error: ' + traceback.format_exc().replace(chr(10), ' | '))


def _watch_step():
    now = time.time()
    with LOCK:
        good = STATE['goodbye_at']
        last = STATE['last_ping']
        idle = now - last
    # L2D_IDLE=0 means "the terminal owns the lifetime" (foreground start.bat /
    # start.ps1): neither closing the page nor sitting idle may kill the server.
    if IDLE_LIMIT <= 0:
        return
    if good and now - good > GOODBYE_GRACE and last < good + 0.5:
        log('page closed -> exit')
        return shutdown()
    if idle > IDLE_LIMIT:
        log('idle %.0fs -> exit' % idle)
        return shutdown()


def shutdown():
    global HTTPD
    if HTTPD is not None:
        try:
            HTTPD.shutdown()
        except Exception:
            pass


def already_running(port):
    try:
        with urllib.request.urlopen('http://127.0.0.1:%d/__api/ping' % port, timeout=0.6) as r:
            return b'"ok"' in r.read(64)
    except Exception:
        return False


def main():
    global HTTPD
    trim_log()
    migrate_conf()
    conf = read_conf()
    roots = []
    for r in (conf.get('roots') or []):
        if isinstance(r, str) and os.path.isdir(r) and r not in roots:
            roots.append(r)
    cur = conf.get('root')
    if cur and os.path.isdir(cur) and cur not in roots:
        roots.insert(0, cur)
    STATE['roots'] = roots
    STATE['root'] = cur if (cur and os.path.isdir(cur)) else (roots[0] if roots else None)
    raw_ad = conf.get('assetDirs')
    if isinstance(raw_ad, dict):
        STATE['asset_dirs'] = {_norm_root_key(k): str(v) for k, v in raw_ad.items() if k and v}
    raw_prefs = conf.get('prefs')
    if isinstance(raw_prefs, dict):
        STATE['prefs'] = {str(k): v for k, v in raw_prefs.items() if v is not None}

    # Try the port from the config first, then the usual range. Whatever we end up
    # on is written back, so the config always names the port actually in use.
    wanted = conf.get('port')
    ports = []
    if isinstance(wanted, int) and 1024 < wanted < 65536:
        ports.append(wanted)
    ports.extend(p for p in range(BASE_PORT, BASE_PORT + 20) if p not in ports)

    port = None
    for candidate in ports:
        if already_running(candidate):
            url = 'http://127.0.0.1:%d/' % candidate
            log('already running on %d, opening browser' % candidate)
            if not os.environ.get('L2D_NO_BROWSER'):
                webbrowser.open(url)
            return
        srv = None
        try:
            srv = QuietServer(('127.0.0.1', candidate), Handler)
        except OSError:
            continue
        HTTPD = srv
        port = candidate
        break

    if HTTPD is None:
        log('no free port')
        return

    STATE['port'] = port
    save_conf()

    url = 'http://127.0.0.1:%d/' % port
    log('serving %s  root=%s' % (url, STATE['root']))
    threading.Thread(target=watchdog, daemon=True).start()
    if not os.environ.get('L2D_NO_BROWSER'):
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()

    try:
        HTTPD.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            HTTPD.server_close()
        except Exception:
            pass
        log('server stopped')


if __name__ == '__main__':
    try:
        main()
    except Exception:
        import traceback
        log('fatal: ' + traceback.format_exc().replace(chr(10), ' | '))
        raise
