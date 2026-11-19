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
import json
import os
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
        if not is_official(server_host(self.refs)):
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
            self.trackFlashes(now)
            if self.config.visible:
                self.draw(cw, now)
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
        title = self.text('_title')
        title.text = 'Key pillars' + ('' if age < self.config.stale_s else
                                      '  ({} ago)'.format(self.ago(age)))
        title.size = size
        title.color = self.config.color_title if age < self.config.stale_s else self.config.color_stale
        items.append(title)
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
        for t in items:
            if t._dirty:
                t.updateTexture()
                t._dirty = False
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

    @staticmethod
    def ago(s):
        s = int(s)
        if s < 120:
            return '{}s'.format(s)
        if s < 7200:
            return '{}m'.format(s // 60)
        return '{}h'.format(s // 3600)
