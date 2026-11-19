# pillarwatch

An SBPE plugin that shows the live counts of Eschaton's eight key pillars on your HUD, wherever you are in the game.

It only reads from the game. It never presses keys and never sends anything to the game server.

It works only on the official StarBreak servers (`prod.sbmach.com` and its `*.sbmach.com` world servers). On any other server, in singleplayer or at the title menu it does nothing: no panel, no files, no relay traffic.

## How it works

- **In Eschaton:** once a second it reads each pillar's count (keys used / keys needed) and writes it to `pillarwatch.json` in your SBPE folder.
- **Anywhere else:** it shows the newest counts it can find, from the files listed in `share_paths` or from the relay. Counts older than `stale_s` seconds show their age.
- **Pillar labels:** which key each pillar takes is built in. It is also learned from your own donations (your count for a key drops while one pillar rises by the same amount) and saved in `pillarwatch_map.json`.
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

## Notes

- The relay key in the file is shared: anyone who has it can post counts to the same group.
