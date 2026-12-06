# pillarwatch

An SBPE plugin that shows the live counts of Eschaton's eight key pillars on your HUD, wherever you are in the game.

It never sends anything to the game server. It reads the game, plus one local chat command: `/keys` (Windows), which it erases from your chat line before Enter so it never reaches the server.

It works only on the official StarBreak servers (`prod.sbmach.com` and its `*.sbmach.com` world servers). On any other server, in singleplayer or at the title menu it does nothing: no panel, no files, no relay traffic.

## How it works

- **In Eschaton:** once a second it reads each pillar's count (keys used / keys needed) and writes it to `pillarwatch.json` in your SBPE folder.
- **Anywhere else:** it shows the newest counts it can find, from the files listed in `share_paths` or from the relay. Counts older than `stale_s` seconds show their age.
- **Pillar labels:** which key each pillar takes is built in. It is also learned from your own donations (your count for a key drops while one pillar rises by the same amount) and saved in `pillarwatch_map.json`.
- **Eschaton Eye:** two bots stand in Eschaton on the official servers around the clock, one per realm (West and East), and publish each realm's pillars, players, whether it is open, full or closed, and an open Star Cathedral (which portal, its players, when it closes) at `eye_url`. The panel follows the realm you are connected to (matched by its world server's host), else the first realm a bot is watching. The newest of the Eye, the relay and your own reads is shown. While that realm's Star Cathedral is open, the panel shows the portal and its countdown instead of the pillars. The only traffic is a plain GET of that page every `eye_read_s` seconds.
- **`/keys` (Windows SBPE):** type `/keys` in chat and press Enter to see every realm for `keys_show_s` seconds: open/full/closed, players, all eight pillars and their total, or the Star Cathedral. The plugin hooks the game's keyboard callback (sharing Rapid Skein's hook if that plugin is loaded). On Enter it erases the line with the game's own Backspace/Delete and lets Enter through on the empty line, which the game never sends. If the line is somehow not empty after that, it swallows the Enter instead, so `/keys` is never sent.
- **Relay sharing (net mode):** while you're in Eschaton it posts the pillar counts to a Google Apps Script relay. Everyone with the plugin fetches the newest counts from it, so the panel stays live for all of them as long as one player is in Eschaton. Only pillar counts, pillar positions and the key mapping are sent: no account or character name. Network calls run on background threads and never block a frame.

The panel sits under keytracker's panel by default.

## Install

Copy `pillarwatch.py` into your SBPE `plugins` folder. If you run two SBPE copies (for example a leader and a sandboxed follower), put the same file in both.

## Settings

Override any of these in a `[plugin_pillarwatch]` block in `config.ini`:

| Option | Default | What it does |
| --- | --- | --- |
| `visible` | yes | Show the panel |
| `hide_in_menu` | yes | Hide it while a menu is open |
| `publish` | yes | Write counts while in Eschaton |
| `share_paths` | (see file) | `;`-separated list of `pillarwatch.json` files to read |
| `net` | yes | Share over the relay. **On by default**; set `net = no` to turn it off |
| `url`, `key`, `group` | (see file) | Relay address, write key and group |
| `net_read_s` / `net_pub_s` | 4 / 3 | Seconds between relay fetches / posts |
| `below_keytracker` | yes | Place the panel under keytracker's; otherwise use `px`, `py` |
| `size`, `spacing`, `gap` | 14, 2, 6 | Text size and layout |
| `stale_s` | 15 | Seconds before counts show their age |
| `flash_time` | 4.0 | Seconds a rising count stays highlighted |
| `eye` | yes | Read the Eschaton Eye |
| `eye_url` | `http://132.145.170.171:8787/keys` | The Eye's read-only API |
| `eye_read_s` | 5 | Seconds between Eye reads |
| `keys_command` | yes | The `/keys` chat command (Windows) |
| `keys_show_s` | 12 | Seconds the `/keys` panel stays up |

## Notes

- The relay key in the file is shared: anyone who has it can post counts to the same group.
- The Eye API is read-only and public; it carries no account or player names.
- `/keys` needs the stock 32-bit Windows client (SBPE 1.7.0): it finds `keyboardCallback` by its symbol in the game's own exe (cached in `pillarwatch-target.json`) and leaves it alone if the live bytes differ. Without that, the rest of the plugin works as before.
