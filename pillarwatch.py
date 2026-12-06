# pillarwatch (2026-11-17): live Eschaton key-pillar counts on your HUD,
# wherever you are. Read-only: no keys pressed, nothing sent to the game.
#
# Install the SAME file in both SBPE copies (leader and follower).
#  - Any client standing in Eschaton reads the 8 key pillars (vid
#    lobby.keydrop / lobby.keydropdone; count = interactdescription
#    numused / totaluses) once a second and writes them to pillarwatch.json
#    in its SBPE folder. The follower parked in Eschaton keeps that live.
#  - The panel shows the newest of the files in `share_paths`. A file the
#    sandboxed follower writes lands under C:\Sandbox\...\DefaultBox\drive\C\,
#    which the host can read directly, so no Sandboxie setting is needed.
#  - Which key each pillar takes is learned from your own donations (your
#    count for a key drops while one pillar goes up by the same amount) and
#    kept in pillarwatch_map.json; all 8 are set from the user (2026-11-17).
# The panel sits under keytracker (its default place: left edge, 35 % down).
#
# 2026-11-18 net mode (opt-in): share the live pillars with OTHER players on
# OTHER PCs through the same Google Apps Script relay run_upload uses. Any
# client in Eschaton with net=yes POSTs its pillar snapshot to the relay;
# every client with net=yes GETs the newest and shows it - so the panel stays
# live for everyone who has the plugin as long as ONE of them is in Eschaton.
# Local-file sharing above still works too; the newest of the two is shown.
# All network calls run off the game thread (short daemon threads), never
# block a frame, and only pillar counts/positions go over the wire - no
# account or character name. Set url/key/group in config; see Code.gs.
#
# 2026-11-18 official servers only: the plugin does nothing (no panel, no
# files read or written, no relay traffic) unless the game is connected to an
# official StarBreak server. The stock client connects to prod.sbmach.com and
# then to <id>.sbmach.com world servers; any other host (private servers,
# singleplayer, localhost) turns the plugin off.
#
# 2026-12-06 Eschaton Eye: two bots stand in Eschaton on the official
# servers around the clock (one per realm, West and East) and publish the
# pillars, the player count, which realms are open and the Star Cathedral's
# closing time at a small read-only API (eye_url). The panel uses it like the
# relay: the realm you are connected to (by its world server's host), the
# newest source wins. Nothing is sent but a plain GET of that page.
#
# 2026-12-06 /keys: typing /keys in chat shows every realm's pillars (and
# which realms are open/full/closed, and an open Star Cathedral) for a few
# seconds. It never reaches the server: on Enter the plugin erases the
# line with the game's own Backspace/Delete keys and lets Enter through on
# the empty line, which the game does not send (GameClient::handleTextInput
# returns early on an empty string). Windows SBPE only (32-bit PyPy): the
# game's keyboardCallback is hooked once per process, shared with Rapid
# Skein's hook when that plugin is loaded.
import json
import os
import platform
import struct
import threading
import time

from urllib.parse import urlencode
from urllib.request import urlopen, Request

from _remote import ffi, lib
from manager import PluginBase
import util

MP = 256
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(HERE, 'pillarwatch.json')
MAPFILE = os.path.join(HERE, 'pillarwatch_map.json')

# PlayerCharacter.keys[] slot : label, in the panel's row order (user
# 2026-11-17: left column bottom to top, then right column bottom to top)
KEYZONES = ((2, 'Fungus Cave'), (3, 'Underground Base'), (4, 'Graveyard'), (15, 'Unknown'),
            (7, 'Vanquished'), (5, 'Strands'), (6, 'Temple Of The Lost'), (16, 'Mysterious'))
LABEL = dict(KEYZONES)
ORDER = [s for s, _ in KEYZONES]
# pillar position (x y px, feet) -> key slot (user 2026-11-17; a donation
# that shows otherwise still corrects it)
KNOWN = {
    '2338 932': 2,    # L4 Fungus Cave
    '2397 885': 3,    # L3 Underground Base
    '2346 750': 4,    # L2 Graveyard
    '2393 680': 15,   # L1 Unknown
    '2627 946': 7,    # R4 Vanquished
    '2568 890': 5,    # R3 Strands
    '2642 803': 6,    # R2 Temple Of The Lost
    '2602 694': 16,   # R1 Mysterious
}
# keytracker's own rows (to find the bottom of its panel)
KEYTRACKER_SLOTS = {2, 7, 3, 5, 4, 6, 15, 16}

# Eschaton Eye's public API (read-only)
EYE_URL = 'http://132.145.170.171:8787/keys'
SLOT_POS = {slot: pos for pos, slot in KNOWN.items()}
REALM_ORDER = ('West', 'East')
STATES = ('open', 'full', 'closed', 'unknown')

DEFAULT_SHARE = ';'.join([
    r'C:\Sandbox\Nicky\DefaultBox\drive\C\sbpe-barsteak\pillarwatch.json',
    r'C:\sbpe-barsteak\pillarwatch.json',
    r'C:\sbpe-windows-1.7.0\pillarwatch.json',
])


OFFICIAL_DOMAIN = 'sbmach.com'


def is_official(host):
    '''True for an official StarBreak server: sbmach.com or a subdomain of it
    (an optional :port is ignored).'''
    host = (host or '').strip().lower()
    if host.count(':') == 1:
        host = host.split(':', 1)[0]
    host = host.rstrip('.')
    return host == OFFICIAL_DOMAIN or host.endswith('.' + OFFICIAL_DOMAIN)


def server_host(refs):
    '''Hostname of the server the game is connected to, or '' when there is
    none (title menu, loading). Read from the GameClient's ServerConnection,
    falling back to the WorldClient's.'''
    conns = []
    try:
        stage = refs.stage[0]
        if stage != ffi.NULL:
            tops = util.vec2list(stage.asUIElementContainer.children)
            if tops and util.getClassName(tops[0]) == 'GameClient':
                conns.append(ffi.cast('struct GameClient *', tops[0]).serverConnection)
    except Exception:
        pass
    try:
        wc = refs.WorldClient
        if wc != ffi.NULL:
            conns.append(wc.serverConnection)
    except Exception:
        pass
    for conn in conns:
        try:
            if conn != ffi.NULL:
                host = util.getstr(ffi.addressof(conn, 'hostname'))
                if host:
                    return host
        except Exception:
            pass
    return ''


def pkey(x, y):
    return '%d %d' % (round(x), round(y))


def read_pillars(cw):
    '''[(key, used, total, vid)] for the pillars in this world, or [].'''
    out = []
    subs = [cw.serverSubWorld]
    if cw.mySubWorld != ffi.NULL:
        subs.append(cw.mySubWorld.asNativeSubWorld)
    seen = set()
    for sw in subs:
        for o in util.worldobjects(sw):
            q = o.props
            vid = util.getstr(q.vid)
            if not vid.startswith('lobby.keydrop'):
                continue
            k = pkey((q.xmp + q.wmp / 2) / MP, (q.ymp + q.hmp) / MP)
            if k in seen:
                continue
            seen.add(k)
            d = q.interactdescription
            used = total = None
            if d != ffi.NULL:
                used, total = int(d.numused), int(d.totaluses)
            if total is None or total <= 0:
                total = 250
            if used is None or used < 0:
                used = total if vid.endswith('done') else 0
            out.append((k, used, total, vid))
    return out


def _num(x):
    '''x as a float if it is a real (non-bool) number, else None.'''
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return None
    return float(x)


def sanitize_doc(d):
    '''Return a well-formed {t, pillars, map} from an untrusted relay doc, or
    None. The relay is shared by key+group, so a buggy/old peer can store junk;
    this guarantees what reaches the render thread is always the right shape
    (t numeric, every pillar value a [used, total] int pair, map str->int).'''
    if not isinstance(d, dict) or not isinstance(d.get('pillars'), dict):
        return None
    t = _num(d.get('t'))
    pillars = {}
    for k, v in d['pillars'].items():
        if isinstance(k, str) and isinstance(v, (list, tuple)) and len(v) == 2:
            u, tot = _num(v[0]), _num(v[1])
            if u is not None and tot is not None:
                pillars[k] = [int(u), int(tot)]
    mp = {}
    raw = d.get('map')
    if isinstance(raw, dict):
        for k, v in raw.items():
            if isinstance(k, str):
                try:
                    mp[k] = int(v)
                except (TypeError, ValueError):
                    pass
    return {'t': t if t is not None else 0.0, 'pillars': pillars, 'map': mp}


def net_get(url, key, group):
    '''GET the newest shared pillar doc from the relay, or None. Runs off the
    game thread. Any failure returns None (never raises to the caller). The
    returned doc is sanitized so the render thread never sees a bad shape.'''
    try:
        q = urlencode({'kind': 'pillars', 'key': key, 'group': group})
        sep = '&' if '?' in url else '?'
        resp = urlopen(Request(url + sep + q), timeout=15)
        doc = json.loads(resp.read().decode('utf-8', 'replace'))
        if doc.get('ok') and isinstance(doc.get('doc'), dict):
            return sanitize_doc(doc['doc'])
    except Exception:
        pass
    return None


def net_post(url, key, group, doc):
    '''POST one pillar snapshot to the relay. Off the game thread; returns
    True on an acknowledged write.'''
    try:
        body = json.dumps(dict(kind='pillars', key=key, group=group,
                               t=doc.get('t'), pillars=doc.get('pillars', {}),
                               map=doc.get('map', {}))).encode('utf-8')
        req = Request(url, data=body,
                      headers={'Content-Type': 'application/json'})
        resp = urlopen(req, timeout=20)
        text = resp.read().decode('utf-8', 'replace').replace(' ', '')
        return 200 <= resp.getcode() < 400 and '"ok":true' in text
    except Exception:
        return False


def eye_parse(doc):
    '''The Eye's /keys document as {'t', 'realms': [...]}, or None. Every
    value is checked: what reaches the render thread is always well formed.'''
    if not isinstance(doc, dict) or not isinstance(doc.get('realms'), list):
        return None
    realms = []
    for r in doc['realms'][:8]:
        if not isinstance(r, dict) or not isinstance(r.get('realm'), str):
            continue
        pillars = {}
        for p in r.get('pillars') if isinstance(r.get('pillars'), list) else []:
            if not isinstance(p, dict):
                continue
            slot, used, total = _num(p.get('slot')), _num(p.get('used')), _num(p.get('total'))
            if slot is None or used is None or used < 0 or int(slot) not in SLOT_POS:
                continue
            pillars[int(slot)] = [int(used), int(total) if total and total > 0 else 250]
        sc = r.get('sc') if isinstance(r.get('sc'), dict) else {}
        sc_open = sc.get('open') is True
        closes = _num(sc.get('closes')) if sc_open else None

        def sc_int(k, default):
            v = _num(sc.get(k)) if sc_open else None
            return int(v) if v is not None else default
        players = _num(r.get('players'))
        state = r.get('state') if r.get('state') in STATES else (
            'open' if r.get('open') is True else 'closed' if r.get('open') is False else 'unknown')
        realms.append(dict(realm=r['realm'][:24], host=str(r.get('host') or '').strip().lower()[:128],
                           live=r.get('live') is True, state=state,
                           players=int(players) if players is not None else -1,
                           updated=_num(r.get('updated')) or 0.0, sc_closes=closes or 0.0, pillars=pillars,
                           sc_portal=sc_int('portal', 0), sc_portal_opened=sc_int('portal_opened', 0),
                           sc_players=sc_int('players', -1), sc_room=sc_int('room', -1),
                           sc_estimated=sc_open and sc.get('estimated') is True,
                           keys=int(_num(r.get('keys'))) if _num(r.get('keys')) is not None else -1))
    return {'t': _num(doc.get('t')) or 0.0, 'realms': realms}


def eye_get(url):
    '''GET the Eye's /keys document; None on any failure. Off the game thread.'''
    try:
        resp = urlopen(Request(url, headers={'User-Agent': 'pillarwatch'}), timeout=10)
        return eye_parse(json.loads(resp.read(1 << 20).decode('utf-8', 'replace')))
    except Exception:
        return None


def eye_realm(doc, host):
    '''The realm the game is in, by its world server's host. On a world
    server no bot has seen, the one realm whose host the Eye does not know
    (its bot is not in); None if that is not clear. With no world server
    yet (signing in), the first realm a bot is watching.'''
    if not doc or not doc['realms']:
        return None
    host = (host or '').strip().lower()
    if host.count(':') == 1:
        host = host.split(':', 1)[0]
    if host and host != 'prod.sbmach.com':
        for r in doc['realms']:
            if r['host'] and r['host'] == host:
                return r
        unknown = [r for r in doc['realms'] if not r['host']]
        return unknown[0] if len(unknown) == 1 else None
    order = sorted(doc['realms'], key=lambda r: REALM_ORDER.index(r['realm']) if r['realm'] in REALM_ORDER else 9)
    for r in order:
        if r['live']:
            return r
    return None


def eye_data(r):
    '''One realm as the panel's data doc (pillar position keys, like a local read).'''
    return {'t': float(r['updated']), 'pillars': {SLOT_POS[s]: list(v) for s, v in r['pillars'].items()},
            'map': {}, 'realm': r['realm']}


def mmss(seconds):
    seconds = max(0, int(seconds))
    return '{}:{:02d}'.format(seconds // 60, seconds % 60)


def ordinal(n):
    n = int(n)
    return '{}{}'.format(n, 'th' if 11 <= n % 100 <= 13 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th'))


def sc_lines(r, wall):
    '''The SC panel's rows for one realm (an open SC), as (text, kind).'''
    left = r['sc_closes'] - wall
    rows = [('Star Cathedral open' + (' - ' + ordinal(r['sc_portal']) + ' portal' if r['sc_portal'] > 0 else ''), 'sc')]
    if r['sc_players'] >= 0:
        rows.append(('Players in portal: {}/{}'.format(r['sc_players'], r['sc_room'] if r['sc_room'] > 0 else 40), 'text'))
    if r['sc_portal_opened'] > 0:
        rows.append(('Portal open for ' + mmss(wall - r['sc_portal_opened']), 'text'))
    rows.append(('Closes {}in {}'.format('at most ' if r['sc_estimated'] else '', mmss(left)), 'text'))
    return rows


def realm_line(r):
    '''One realm's state for the /keys panel.'''
    s = r['state']
    text = '{}: {}'.format(r['realm'], s)
    if r['live'] and r['players'] >= 0:
        text += ', {} player{}'.format(r['players'], '' if r['players'] == 1 else 's')
    return text, ('text' if s == 'open' else 'dim' if s in ('closed', 'unknown') else 'stale')


# ---- /keys: the game's keyboardCallback (Windows SBPE 1.7.0, 32-bit) --------
KB_SYMBOL = '_ZL16keyboardCallbackiiPv'
KB_ENTRY = 24
KB_TARGET = os.path.join(HERE, 'pillarwatch-target.json')
SDLK_RETURN, SDLK_KP_ENTER, SDLK_BACKSPACE, SDLK_DELETE = 13, 0x40000058, 8, 127


def pe_symbol(path, name):
    '''{rva, entry, base, relocations} of a COFF symbol in a PE32 file, or
    None: its first KB_ENTRY bytes and the HIGHLOW fixups inside them
    (offset, file value). Reads headers, the symbol/string/relocation tables
    and those bytes only (Rapid Skein's prepare(), for one function).'''
    with open(path, 'rb') as f:
        def get(offset, size):
            f.seek(offset)
            data = f.read(size)
            if len(data) != size:
                raise ValueError('truncated executable')
            return data
        if get(0, 2) != b'MZ':
            return None
        off = struct.unpack('<I', get(0x3c, 4))[0]
        head = get(off, 24)
        if head[:4] != b'PE\0\0':
            return None
        machine, count, _, table, number, size, _ = struct.unpack_from('<HHIIIHH', head, 4)
        if machine != 0x14c or size < 96 or not table or not number:
            return None
        optional = get(off + 24, size)
        base = struct.unpack_from('<I', optional, 28)[0]
        reloc = (0, 0)
        if struct.unpack_from('<I', optional, 92)[0] > 5 and size >= 96 + 6 * 8:
            reloc = struct.unpack_from('<II', optional, 96 + 5 * 8)
        # (va, raw size, raw offset) per section
        sections = [struct.unpack_from('<IIII', get(off + 24 + size + 40 * i, 40), 8)[1:] for i in range(count)]

        def at(rva, n):
            for va, rawsize, raw in sections:
                if va <= rva and rva + n <= va + rawsize:
                    return raw + rva - va
            return None
        symbols = get(table, number * 18)
        strings = get(table + number * 18, struct.unpack('<I', get(table + number * 18, 4))[0])
        want = name.lstrip('_').encode('ascii')
        rva = None
        i = 0
        while i < number:
            raw, value, section, _, _, aux = struct.unpack_from('<8sIhHBB', symbols, i * 18)
            if raw[:4] == b'\0\0\0\0':
                p = struct.unpack_from('<I', raw, 4)[0]
                raw = strings[p:strings.index(b'\0', p)]
            # i386 COFF names carry an extra leading underscore
            if raw.rstrip(b'\0').lstrip(b'_') == want and 0 < section <= len(sections):
                rva = sections[section - 1][0] + value
                break
            i += aux + 1
        if rva is None or at(rva, KB_ENTRY) is None:
            return None
        fixups = []
        if reloc[1]:
            where = at(reloc[0], reloc[1])
            if where is None:
                return None
            blob, done = get(where, reloc[1]), 0
            while done < reloc[1]:
                page, block = struct.unpack_from('<II', blob, done)
                if block < 8 or block % 2 or done + block > reloc[1]:
                    return None
                for o in range(done + 8, done + block, 2):
                    item = struct.unpack_from('<H', blob, o)[0]
                    kind, address = item >> 12, page + (item & 4095)
                    if kind == 3 and address < rva + KB_ENTRY and address + 4 > rva:
                        fixups.append([address - rva, struct.unpack('<I', get(at(address, 4), 4))[0]])
                    elif kind not in (0, 3):
                        return None
                done += block
        return dict(rva=rva, entry=get(at(rva, KB_ENTRY), KB_ENTRY).hex(), base=base, relocations=fixups)


def expected_entry(target, loaded_base):
    '''The entry bytes as they must be in memory at loaded_base.'''
    out = bytearray.fromhex(target['entry'])
    delta = loaded_base - target['base']
    for offset, value in target.get('relocations', []):
        moved = struct.pack('<I', (value + delta) & 0xffffffff)
        for i in range(4):
            if 0 <= offset + i < len(out):
                out[offset + i] = moved[i]
    return bytes(out)


def keyboard_address(refs):
    '''The live address of keyboardCallback, its bytes checked against the
    file's (cached in pillarwatch-target.json by size and time); 0 if they
    differ (hooked or another build): it is then left alone.'''
    import ctypes
    k = ctypes.WinDLL('kernel32')
    k.GetModuleHandleW.restype = ctypes.c_void_p
    k.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
    k.GetModuleFileNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_ulong]
    name = ctypes.create_unicode_buffer(32768)
    if not k.GetModuleFileNameW(None, name, len(name)):
        return 0
    base = k.GetModuleHandleW(None)
    info = os.stat(name.value)
    try:
        with open(KB_TARGET) as f:
            target = json.load(f)
    except Exception:
        target = {}
    if target.get('size') != info.st_size or target.get('mtime') != info.st_mtime:
        target = pe_symbol(name.value, KB_SYMBOL)
        if not target:
            return 0
        target.update(size=info.st_size, mtime=info.st_mtime)
        try:
            with open(KB_TARGET + '.tmp', 'w') as f:
                json.dump(target, f)
            os.replace(KB_TARGET + '.tmp', KB_TARGET)
        except Exception:
            pass
    address = base + target['rva']
    live = bytes(ffi.buffer(ffi.cast('char *', address), KB_ENTRY))
    return address if live == expected_entry(target, base) else 0


def install_keyboard(refs, address):
    '''One subhook on keyboardCallback for the process, in Rapid Skein's
    shape (refs._rapid_skein_keyboard / refs._rapid_skein_consumer), so
    whichever plugin loads first installs it and the other reuses it.'''
    state = refs.get('_rapid_skein_keyboard')
    if state is None:
        if not address:
            return None
        box = {}

        def on_key(down, key, user):
            consumed = False
            consumer = refs.get('_rapid_skein_consumer')
            if consumer is not None:
                try:
                    consumed = bool(consumer(down, key))
                except BaseException:
                    consumed = False
                    refs['_rapid_skein_consumer'] = None
            if not consumed:
                box['original'](down, key, user)
        callback = ffi.callback('void(int, int, void *)', on_key)
        hook = lib.subhook_new(ffi.cast('void *', address), ffi.cast('void *', callback), 0)
        if hook == ffi.NULL:
            return None
        trampoline = lib.subhook_get_trampoline(hook)
        if trampoline == ffi.NULL:
            lib.subhook_free(hook)
            return None
        box['original'] = ffi.cast('void(*)(int, int, void *)', trampoline)
        state = refs['_rapid_skein_keyboard'] = {'hook': hook, 'callback': callback, 'box': box, 'on_key': on_key}
    if not lib.subhook_is_installed(state['hook']):
        if lib.subhook_install(state['hook']) != 0 or not lib.subhook_is_installed(state['hook']):
            return None
    return state


def cow_string(s, utf32=False):
    '''A libstdc++ (COW) string of this 32-bit client: the length is the
    word 12 bytes before the characters (chat_capture.py).'''
    if s == ffi.NULL or s.s == ffi.NULL:
        return ''
    n = int(ffi.cast('uint32_t *', s.s - 12)[0])
    if n > 4096:
        return ''
    return ffi.buffer(s.s, n * (4 if utf32 else 1))[:].decode('utf-32-le' if utf32 else 'utf-8', 'replace')


class Plugin(PluginBase):
    def onInit(self):
        self.config.option('visible', True, 'bool')
        self.config.option('hide_in_menu', True, 'bool')
        self.config.option('publish', True, 'bool')      # write counts while in Eschaton
        self.config.option('share_paths', DEFAULT_SHARE, 'str')
        # -- net mode: shared Eschaton Eye Tracker relay ---------------------
        # These defaults make the plugin work the moment it is dropped in - no
        # config needed. A [plugin_pillarwatch] block in config.ini overrides
        # any of them (e.g. net = no to turn sharing off, or a different group).
        self.config.option('net', True, 'bool')           # share over the relay
        self.config.option(
            'url',
            'https://script.google.com/macros/s/'
            'AKfycbxH_aAoa1a0zJkZ36DG4RzHbTqNLv2mH2QdrHe0NfY2PlkESDpenPuH_'
            '58CWtP90qJH/exec', 'str')                     # Eschaton Eye Tracker
        self.config.option('key', 'z85h6nrdf33pwbzeyckq', 'str')
        self.config.option('group', 'nicky', 'str')       # everyone shares this
        self.config.option('net_read_s', 4, 'int')        # fetch newest this often
        self.config.option('net_pub_s', 3, 'int')         # min gap between posts
        self.config.option('below_keytracker', True, 'bool')
        self.config.option('px', 0.0, 'float')            # used when below_keytracker is off
        self.config.option('py', 0.62, 'float')
        self.config.option('gap', 6, 'int')
        self.config.option('size', 14, 'int')
        self.config.option('spacing', 2, 'int')
        self.config.option('stale_s', 15, 'int')          # older data shows its age
        self.config.option('flash_time', 4.0, 'float')
        self.config.option('color', 0xffffffff, 'color')
        self.config.option('color_full', 0xff808080, 'color')
        self.config.option('color_gain', 0xff40ff40, 'color')
        self.config.option('color_title', 0xffffd040, 'color')
        self.config.option('color_stale', 0xffff8040, 'color')
        self.config.option('color_sc', 0xffd080ff, 'color')
        self.config.option('color_dim', 0xffa0a0a0, 'color')
        # -- Eschaton Eye: bots in Eschaton publish both realms' pillars ------
        self.config.option('eye', True, 'bool')
        self.config.option('eye_url', EYE_URL, 'str')
        self.config.option('eye_read_s', 5, 'int')
        self.config.option('keys_command', True, 'bool')  # /keys in chat (Windows)
        self.config.option('keys_show_s', 12, 'int')      # how long /keys shows

        self.nextPub = 0.0
        self.lastWrite = 0.0
        self.lastPub = None
        self.nextRead = 0.0
        self.data = None          # {'t':..., 'pillars': {key: [used, total]}}
        self.prevUsed = {}        # key -> used (for flashes)
        self.flash = {}           # key -> (time, delta)
        self.lines = {}
        self.mapping = dict(KNOWN)
        self.loadMap()
        self.myKeys = None
        self.keyDrops = []        # (time, slot, n) own key drops in Eschaton
        self.pillarRises = []     # (time, key, n) pillar rises seen locally
        self.localUsed = {}
        # net mode
        self.nextNetRead = 0.0
        self.nextNetPub = 0.0
        self.netLock = threading.Lock()
        self.netDoc = None        # newest doc pulled from the relay
        self.lastNetSent = None   # last pillars dict posted (skip no-op posts)
        self.readBusy = False     # a GET thread is in flight
        self.pubBusy = False      # a POST thread is in flight
        # Eschaton Eye
        self.eyeDoc = None        # newest eye_parse() result
        self.eyeBusy = False
        self.nextEye = 0.0
        self.eyeRealm = None      # the realm the panel follows (its eye entry)
        self.keysUntil = 0.0      # /keys panel shown until (perf_counter)
        self.keysFilter = None
        self.keysReady = False
        self.officialNow = False
        if self.config.keys_command:
            try:
                self.setupKeys()
            except Exception:
                self.keysReady = False

    # -- key type per pillar --------------------------------------------
    def loadMap(self):
        try:
            with open(MAPFILE, encoding='utf-8') as f:
                for k, v in json.load(f).items():
                    if k not in KNOWN:
                        self.mapping[k] = int(v)
        except Exception:
            pass

    def saveMap(self):
        try:
            tmp = MAPFILE + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(self.mapping, f)
            os.replace(tmp, MAPFILE)
        except Exception:
            pass

    def learn(self, now):
        '''an own key drop of n and one pillar rise of n within 3 s = that
        pillar takes that key'''
        self.keyDrops = [e for e in self.keyDrops if now - e[0] < 3]
        self.pillarRises = [e for e in self.pillarRises if now - e[0] < 3]
        for drop in list(self.keyDrops):
            rises = [r for r in self.pillarRises if r[2] == drop[2]]
            if len(rises) == 1:
                key, slot = rises[0][1], drop[1]
                # the user's names (KNOWN) are never overwritten by learning
                if key not in KNOWN and slot not in KNOWN.values() and self.mapping.get(key) != slot:
                    for k in [k for k, s in self.mapping.items() if s == slot and k != key]:
                        del self.mapping[k]
                    self.mapping[key] = slot
                    self.saveMap()
                self.keyDrops.remove(drop)
                self.pillarRises.remove(rises[0])

    # -- publishing (in Eschaton) -----------------------------------------
    def publish(self, cw, now):
        pillars = read_pillars(cw)
        if not pillars:
            return
        cur = {k: [u, t] for k, u, t, vid in pillars}
        for k, (u, t) in cur.items():
            old = self.localUsed.get(k)
            if old is not None and u > old:
                self.pillarRises.append((now, k, u - old))
            self.localUsed[k] = u
        plr = cw.player
        if util.getClassName(plr) in self.refs.CASTABLE['PlayerCharacter']:
            keys = list(ffi.cast('struct PlayerCharacter *', plr).keys)
            if self.myKeys is not None:
                for s in ORDER:
                    if keys[s] < self.myKeys[s]:
                        self.keyDrops.append((now, s, self.myKeys[s] - keys[s]))
            self.myKeys = keys
        self.learn(now)
        wall = time.time()
        if cur != self.lastPub or wall - self.lastWrite > 5:
            doc = dict(t=wall, pillars=cur, map=self.mapping)
            try:
                tmp = OUT + '.tmp'
                with open(tmp, 'w', encoding='utf-8') as f:
                    json.dump(doc, f)
                os.replace(tmp, OUT)
                self.lastWrite = wall
                self.lastPub = cur
            except Exception:
                pass
        self.data = dict(t=wall, pillars=cur, map=self.mapping)
        self.netPublish(cur, wall, now)

    # -- net mode: POST while in Eschaton, GET the newest anywhere ----------
    def netPublish(self, cur, wall, now):
        '''Hand the current snapshot to a background POST, throttled, only when
        it changed. Caller is on the game thread; the POST is not.'''
        cfg = self.config
        if not cfg.net or not cfg.url.strip() or self.pubBusy:
            return
        if now < self.nextNetPub or cur == self.lastNetSent:
            return
        self.nextNetPub = now + max(1, cfg.net_pub_s)
        doc = dict(t=wall, pillars=dict(cur), map=dict(self.mapping))
        url, key, group = cfg.url.strip(), cfg.key.strip(), (cfg.group or '')
        self.pubBusy = True
        try:
            t = threading.Thread(target=self._postWorker,
                                 args=(url, key, group, doc, dict(cur)))
            t.daemon = True
            t.start()
        except Exception:
            self.pubBusy = False   # spawn failed: let the next tick retry

    def _postWorker(self, url, key, group, doc, cur):
        try:
            # only remember it as sent if the relay acknowledged, so a failed
            # POST re-posts next tick instead of being dropped
            if net_post(url, key, group, doc):
                self.lastNetSent = cur
        finally:
            self.pubBusy = False

    def netFetch(self, now):
        '''Kick a background GET of the newest shared doc, throttled.'''
        cfg = self.config
        if not cfg.net or not cfg.url.strip() or self.readBusy:
            return
        if now < self.nextNetRead:
            return
        self.nextNetRead = now + max(1, cfg.net_read_s)
        url, key, group = cfg.url.strip(), cfg.key.strip(), (cfg.group or '')
        self.readBusy = True
        try:
            t = threading.Thread(target=self._readWorker,
                                 args=(url, key, group))
            t.daemon = True
            t.start()
        except Exception:
            self.readBusy = False   # spawn failed: let the next tick retry

    def _readWorker(self, url, key, group):
        try:
            doc = net_get(url, key, group)
            if doc is not None:
                with self.netLock:
                    self.netDoc = doc
        finally:
            self.readBusy = False

    def mergeNet(self):
        '''Show the relay's doc if it is newer than what we have locally.'''
        with self.netLock:
            nd = self.netDoc
        if nd is None:
            return
        if self.data is None or nd.get('t', 0) > self.data.get('t', 0):
            self.data = nd
            for k, v in (nd.get('map') or {}).items():
                if k not in self.mapping:
                    try:
                        self.mapping[k] = int(v)
                    except (TypeError, ValueError):
                        pass

    # -- Eschaton Eye ----------------------------------------------------------
    def eyeFetch(self, now):
        cfg = self.config
        if not cfg.eye or not cfg.eye_url.strip() or self.eyeBusy or now < self.nextEye:
            return
        self.nextEye = now + max(2, cfg.eye_read_s)
        self.eyeBusy = True
        try:
            t = threading.Thread(target=self._eyeWorker, args=(cfg.eye_url.strip(),))
            t.daemon = True
            t.start()
        except Exception:
            self.eyeBusy = False

    def _eyeWorker(self, url):
        try:
            doc = eye_get(url)
            if doc is not None:
                with self.netLock:
                    self.eyeDoc = doc
        finally:
            self.eyeBusy = False

    def mergeEye(self, host):
        '''Follow the realm we are in; its pillars win when they are newer.'''
        with self.netLock:
            doc = self.eyeDoc
        r = eye_realm(doc, host)
        self.eyeRealm = r
        if r is None or not r['pillars'] or not r['live']:
            return
        d = eye_data(r)
        if self.data is None or d['t'] > self.data.get('t', 0):
            self.data = d

    # -- /keys --------------------------------------------------------------
    def setupKeys(self):
        if platform.system() != 'Windows' or ffi.sizeof('void *') != 4:
            return
        state = self.refs.get('_rapid_skein_keyboard')
        address = 0 if state is not None else keyboard_address(self.refs)
        state = install_keyboard(self.refs, address)
        if state is None:
            return
        box = state['box']

        def keys_filter(down, key):
            if not down or key not in (SDLK_RETURN, SDLK_KP_ENTER) or not self.officialNow:
                return False
            text = self.chatText()
            if text is None or text.strip().lower() != '/keys':
                return False
            stage = ffi.cast('void *', self.refs.stage[0])
            # erase the line with the game's own keys (cursor anywhere), then
            # let this Enter through: an empty line is never sent
            for k in [SDLK_BACKSPACE] * len(text) + [SDLK_DELETE] * len(text):
                box['original'](1, k, stage)
                box['original'](0, k, stage)
            self.keysUntil = time.perf_counter() + max(3, self.config.keys_show_s)
            # never let /keys reach the server: if the line is not empty
            # now, swallow this Enter (the text stays for you to clear)
            left = self.chatText()
            return bool(left and left.strip())
        keys_filter.pillarwatch = True
        self.keysFilter = keys_filter
        self.keysReady = True

    def chainKeys(self):
        '''Keep our filter first in the shared consumer slot (Rapid Skein
        sets its own when it loads), and the shared hook installed (Rapid
        Skein removes it when it unloads).'''
        state = self.refs.get('_rapid_skein_keyboard')
        if state is not None and not lib.subhook_is_installed(state['hook']):
            lib.subhook_install(state['hook'])
        cur = self.refs.get('_rapid_skein_consumer')
        if cur is not None and getattr(cur, 'pillarwatch_chain', None) is self.keysFilter:
            return
        # drop the chain of an earlier load of this plugin
        while cur is not None and getattr(cur, 'pillarwatch_chain', None) is not None:
            cur = cur.inner
        inner, mine = cur, self.keysFilter

        def chain(down, key):
            try:
                if mine(down, key):
                    return True
            except Exception:
                pass
            return bool(inner(down, key)) if inner is not None else False
        chain.pillarwatch_chain = mine
        chain.inner = inner
        self.refs['_rapid_skein_consumer'] = chain

    def onUnload(self):
        cur = self.refs.get('_rapid_skein_consumer')
        if cur is not None and getattr(cur, 'pillarwatch_chain', None) is not None:
            self.refs['_rapid_skein_consumer'] = cur.inner
        self.keysReady = False

    def chatText(self):
        '''The chat line being typed, or None when chat is not open.'''
        try:
            gc = self.refs.GameClient
            stage = self.refs.stage[0]
            if gc == ffi.NULL or stage == ffi.NULL or gc.chatInput == ffi.NULL:
                return None
            if stage.textInputTarget != ffi.cast('struct UIElement *', gc.chatInput):
                return None
            return cow_string(ffi.addressof(gc.chatInput.asTextInputField.buffer, 'utf32'), utf32=True)
        except Exception:
            return None

    # -- reading the newest shared file -------------------------------------
    def readShared(self):
        best = None
        for p in (self.config.share_paths or '').split(';'):
            p = p.strip()
            if not p:
                continue
            try:
                with open(p, encoding='utf-8') as f:
                    doc = json.load(f)
            except Exception:
                continue
            if isinstance(doc, dict) and isinstance(doc.get('pillars'), dict) and \
                    (best is None or doc.get('t', 0) > best.get('t', 0)):
                best = doc
        if best is not None and (self.data is None or best.get('t', 0) > self.data.get('t', 0)):
            self.data = best
            for k, v in (best.get('map') or {}).items():   # learned on another client
                if k not in self.mapping:
                    self.mapping[k] = int(v)

    # -- frame ---------------------------------------------------------------
    def onPresent(self):
        now = time.perf_counter()
        # official servers only: anywhere else, do nothing at all
        host = server_host(self.refs)
        self.officialNow = is_official(host)
        if self.keysReady:
            try:
                self.chainKeys()
            except Exception:
                pass
        if not self.officialNow:
            self.myKeys = None
            self.localUsed = {}
            return
        cw = self.refs.ClientWorld
        inLobby = False
        if cw != ffi.NULL and cw.player != ffi.NULL:
            zone = util.getstr(cw.asWorld.props.zone) or util.getstr(cw.asWorld.props.music)
            inLobby = (zone or '').lower() == 'lobby'
        else:
            self.myKeys = None
        if inLobby and self.config.publish and now >= self.nextPub:
            self.nextPub = now + 1.0
            try:
                self.publish(cw, now)
            except Exception:
                pass
        if not inLobby:
            self.myKeys = None
            self.localUsed = {}
        if now >= self.nextRead:
            self.nextRead = now + 1.0
            self.readShared()
        # the sharing + draw tail must never take down a frame: even with the
        # ingress sanitizing (sanitize_doc), a bad local file or unforeseen
        # shape should fail quietly, not freeze the render thread
        try:
            self.netFetch(now)
            self.mergeNet()
            self.eyeFetch(now)
            self.mergeEye(host)
            self.trackFlashes(now)
            if self.config.visible:
                self.draw(cw, now)
            if now < self.keysUntil:
                self.drawKeys(now)
        except Exception:
            pass

    def trackFlashes(self, now):
        if not self.data:
            return
        for k, (u, t) in self.data['pillars'].items():
            old = self.prevUsed.get(k)
            if old is not None and u > old:
                ch = self.flash.get(k)
                self.flash[k] = (now, u - old + (ch[1] if ch else 0))
            self.prevUsed[k] = u
        for k, ch in list(self.flash.items()):
            if now - ch[0] >= self.config.flash_time:
                del self.flash[k]

    def text(self, key):
        t = self.lines.get(key)
        if t is None:
            t = self.lines[key] = util.PlainText(font='HemiHeadBold')
        return t

    def keytrackerBottom(self, cw):
        '''y just under keytracker's panel (its default layout)'''
        size, sp, pad = 14, 2, 4
        rows = len(KEYTRACKER_SLOTS)
        if cw != ffi.NULL and cw.player != ffi.NULL and \
                util.getClassName(cw.player) in self.refs.CASTABLE['PlayerCharacter']:
            keys = list(ffi.cast('struct PlayerCharacter *', cw.player).keys)
            rows += sum(1 for s, c in enumerate(keys) if c > 0 and s not in KEYTRACKER_SLOTS)
        probe = self.text('_probe')
        probe.text, probe.size = 'Cave: 0', size
        if probe._dirty:
            probe.updateTexture()
            probe._dirty = False
        h = rows * (probe.h + sp) - sp + pad * 2
        y = round((self.refs.windowH - h) * 0.35)
        return y + h

    def draw(self, cw, now):
        wc = self.refs.WorldClient
        if self.config.hide_in_menu and wc != ffi.NULL and wc.overlay != ffi.NULL:
            return
        if not self.data:
            return
        age = time.time() - self.data.get('t', 0)
        size = self.config.size
        items = []
        realm = self.eyeRealm
        wall = time.time()
        title = self.text('_title')
        title.text = 'Key pillars' + (' - ' + realm['realm'] if realm else '') + ('' if age < self.config.stale_s else
                                      '  ({} ago)'.format(self.ago(age)))
        title.size = size
        title.color = self.config.color_title if age < self.config.stale_s else self.config.color_stale
        items.append(title)
        if realm and realm['sc_closes'] > wall:
            # the Star Cathedral is open here: its portal instead of the (empty) pillars
            for i, (line, kind) in enumerate(sc_lines(realm, wall)):
                t = self.text('_sc%d' % i)
                t.text, t.size, t.color = line, size, self.kindColor(kind)
                items.append(t)
            pillars = {}
        else:
            pillars = self.data['pillars']
        bySlot = {}
        unknown = []
        for k in pillars:
            s = self.mapping.get(k)
            if s in LABEL and s not in bySlot:
                bySlot[s] = k
            else:
                unknown.append(k)
        rows = [(LABEL[s], bySlot[s]) for s in ORDER if s in bySlot]
        rows += [('Pillar @' + k.replace(' ', ','), k) for k in sorted(unknown)]
        for label, k in rows:
            u, t = pillars[k]
            txt = self.text(k)
            s = '{}: {}'.format(label, 'FULL' if u >= t else '{}/{}'.format(u, t))
            color = self.config.color_full if u >= t else self.config.color
            ch = self.flash.get(k)
            if ch is not None:
                s += ' (+{})'.format(ch[1])
                color = self.config.color_gain
            txt.text, txt.size, txt.color = s, size, color
            items.append(txt)
        self.layout(items)
        pad, sp = 4, self.config.spacing
        w = max(t.w for t in items) + pad * 2
        h = sum(t.h + sp for t in items) - sp + pad * 2
        if self.config.below_keytracker:
            x = 0
            y = self.keytrackerBottom(cw) + self.config.gap
        else:
            x = round((self.refs.windowW - w) * self.config.px)
            y = round((self.refs.windowH - h) * self.config.py)
        ty = y + pad
        for t in items:
            t.draw(x + pad, ty)
            ty += t.h + sp

    def kindColor(self, kind):
        c = self.config
        return {'sc': c.color_sc, 'title': c.color_title, 'dim': c.color_dim, 'stale': c.color_stale,
                'full': c.color_full}.get(kind, c.color)

    @staticmethod
    def layout(items):
        for t in items:
            if t._dirty:
                t.updateTexture()
                t._dirty = False

    def keysRows(self, wall):
        '''/keys: every realm the Eye knows, as (text, kind).'''
        with self.netLock:
            doc = self.eyeDoc
        rows = [('Eschaton Eye', 'title')]
        if not doc or not doc['realms']:
            return rows + [('no data from the Eye yet', 'dim')]
        order = sorted(doc['realms'], key=lambda r: REALM_ORDER.index(r['realm']) if r['realm'] in REALM_ORDER else 9)
        for r in order:
            rows.append(realm_line(r))
            if r['sc_closes'] > wall:
                rows += [('   ' + line, kind) for line, kind in sc_lines(r, wall)]
            elif r['live'] and r['pillars']:
                for slot in ORDER:
                    v = r['pillars'].get(slot)
                    if v:
                        full = v[0] >= v[1]
                        rows.append(('   {}: {}'.format(LABEL[slot], 'FULL' if full else '{}/{}'.format(*v)), 'full' if full else 'text'))
                if r['keys'] >= 0:
                    rows.append(('   Total: {}/2000'.format(r['keys']), 'title'))
        return rows

    def drawKeys(self, now):
        size = self.config.size
        items = []
        for i, (line, kind) in enumerate(self.keysRows(time.time())):
            t = self.text('_keys%d' % i)
            t.text, t.size, t.color = line, size, self.kindColor(kind)
            items.append(t)
        self.layout(items)
        sp = self.config.spacing
        h = sum(t.h + sp for t in items) - sp
        x = round(self.refs.windowW / 2 - max(t.w for t in items) / 2)
        y = round(self.refs.windowH * 0.18)
        for t in items:
            t.draw(x, y)
            y += t.h + sp

    @staticmethod
    def ago(s):
        s = int(s)
        if s < 120:
            return '{}s'.format(s)
        if s < 7200:
            return '{}m'.format(s // 60)
        return '{}h'.format(s // 3600)
