# fleet/ (wireguard-tools)

The systems [wireguard-tools](https://github.com/cgmckeever/wireguard-tools)
manages from this machine. `wgt-ctl`, tunnel-puck's `tpk-ctl` and `wrt-ctl` keep it
up to date: change it through them rather than by hand.

- `servers/<server>/`: one server each. `login` is how `wgt-ctl` reaches it,
  `backups/` holds archives fetched from it (they hold private keys), and
  `carriers/` holds jump files waiting to be pushed to it.
- `appliances/<name>/`: one box you own and place (a Raspberry Pi, an OpenWrt
  router), whatever it does:
  - `README.md`: your notes about it; `tpk-ctl` and `wrt-ctl` keep one marked block
    in it (model, OS, ports, roles), and leave the rest alone.
  - `wifi.conf`: the Wi-Fi it joins, `name::password` lines, one list whatever its roles
    (a line starting with `!` is saved on the box, never joined).
  - `ap.conf` (OpenWrt): the Wi-Fi it broadcasts, the same kind of lines; the first is on (unless another listed one is on now).
  - `puck/`: it's a tunnel-puck (`tpk-ctl`): `puck.conf`, and `gateways/<gateway>.conf`
    for each server whose clients can exit through it.
  - `log/`: its log as fetched (`wrt-ctl <name> log`), the newest few.
  - `router/`: it routes its LAN through WireGuard (`wrt-ctl`): `router.conf` (how to
    reach it, and the box's own settings), and `backups/` for copies of its settings
    (they hold private keys). Its tunnels are that device's configs in
    `../devices/<name>/config/`.
- `device-list.json`: each device's static number, the same on every server.
- `server-list.json`: each server's number (its device network, `10.9.<number>.0/24`), never given twice.
- `pucknet.json`: pucknet, the link between your boxes when one is cabled into another:
  its secret (every box's pucknet key comes from it, so back it up, and never copy it to
  a box) and each box's slot (`10.102.0.<slot>`), never given twice.

The client configs the servers issue go to `../devices/<device>/config/`
(see `README-tools.md` there).

wireguard-tools writes this file when it's missing, and replaces it only while it's
an earlier version you haven't edited.
