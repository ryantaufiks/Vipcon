# Device onboarding SOP: from a blank SD card to a device in the client's room

The standard procedure for every VIPCON appliance. Follow the sections in order; each ends with a
check you must see before moving on.

| Who | Where | What |
|---|---|---|
| Superadmin | Console (`https://console.<root domain>`) | Registers the device, client and contract; publishes releases |
| Technician | Workstation and the Raspberry Pi | Builds the release, sets the Pi up with one command, checks and locks it |
| Client Admin | The meeting room | Connects the network, activates the device, runs meetings |

`<root domain>` is the control plane's `ROOT_DOMAIN` (for example `xrostr.com`).

---

## 0. What you need

**Per device**
- Raspberry Pi 4 Model B (2 GB or more), the original case, a good 5 V / 3 A USB-C power supply.
- Waveshare 3.5" (B) touch screen.
- A 32 GB (or larger) A1/A2 microSD card.
- Ethernet if the room has it (preferred for meetings); Wi-Fi works too.

**Once, for the team**
- **Release key** (`~/.config/vipcon/release-key.pem`, made by `scripts/release-key.sh`): signs every
  release. It lives only on the build machine, with an **offline backup**. Without it no new
  release can be published; a new key means re-installing every device's public key.
- **Tailscale auth key**: reusable, pre-approved and tagged (for example `tag:vipcon-device`), made in
  the Tailscale admin console. Saved in a file, never typed on a command line.
- **Support SSH public key(s)**: the keys the support team uses over Tailscale after handover.

## 1. Register the device (superadmin)

1. **Plans**: make sure a plan exists. It sets the limits (participants, users, concurrent
   meetings), the price, internet access and the E2EE default.
2. **Devices → New device**: enter a label (for example "Boardroom, Level 12"). The next page
   appears **only once**:
   - **Download `device.json`** and keep it private. It holds the device secret and the claim
     code; neither can be shown again. Lost before installation: register a new device.
   - **Print the label** and stick it on the device (activation QR, device ID, local address).
3. **Clients → New client**, then **Contracts → New contract** (client, this device, plan, dates,
   status **active**). Without an active contract the licence is `no_contract` and the device
   refuses new meetings (activation still works).
4. **The device's page → Settings**: client and plan; optional **Site ID** (`acme` gives
   `https://acme.lan.<root domain>`; without one the device uses `dev-<id>.lan.<root domain>`).
5. **Internet access** (if the plan includes it): tick **Allow internet access**. Guests outside the
   office then join through the device's public link and the VIPCON media relay.
6. **Branding** (optional): logo and tagline, global or per client.

**Check:** the device's page shows the client, plan and an active licence.

## 2. Build the release (technician, on the build machine)

```bash
scripts/make-release.sh
```

This builds the web app, packs the device bundle and signs it:
`dist/vipcon-device-<version>.tar.gz` and `.sig`. The **same files** install a new Pi and update
devices over the air (section 7). Use the version currently rolled out on the console's
**Releases** page unless you are testing a new one.

**Check:** the script ends with `signed: dist/vipcon-device-<version>.tar.gz.sig`.

## 3. Set the Pi up with one command (technician)

1. Flash **Raspberry Pi OS (64-bit)**, Bookworm or Trixie, with Raspberry Pi Imager. In its
   settings: hostname, a technician user, **SSH with your public key** (no password), Wi-Fi only if
   there is no cable at the bench, time zone.
2. Boot the Pi (screen attached), then copy the files to it:
   ```bash
   scp dist/vipcon-device-<version>.tar.gz device.json ts.key <user>@<pi>:~
   ssh <user>@<pi> 'chmod 600 ~/device.json ~/ts.key && tar xzf vipcon-device-<version>.tar.gz'
   ```
3. Run the setup:
   ```bash
   ssh <user>@<pi>
   sudo ~/vipcon-device/setup-pi.sh --device-json ~/device.json --tailscale-authkey-file ~/ts.key
   ```
   It installs Docker, joins Tailscale (as `vipcon-dev-<id>`), installs the LCD driver, the
   VIPCON stack, the firewall, the WireGuard relay tunnel, OS hardening and the update timer,
   provisions the device from `device.json` (then shreds every copy of it) and runs the self-test.
   The first run takes 10–20 minutes, mostly building container images.
4. If it ends with **"Reboot needed"** (first LCD install): `sudo reboot`, then
   `sudo vipcon-selftest --wait`.

**Check:** the setup ends with the self-test.

## 4. Check the device (technician)

```bash
sudo vipcon-selftest --wait     # retries the network checks for up to 5 minutes
```

Every line must be **PASS** (INFO is fine). It checks, among others:

| Group | What it proves |
|---|---|
| Services | Docker, the stack, kiosk, network setup, **firewall**, **WireGuard path**, Tailscale, the 4 containers, the device app, the meeting server, the health summary |
| Device | Provisioned, release version, secrets root-only |
| Control plane | Heartbeat answered within 2 minutes, licence active |
| Office network | Device name, DNS → LAN IP, Let's Encrypt certificate, trusted HTTPS |
| Internet access | Cloudflare tunnel, public link, media relay, **WireGuard handshake** (only with internet access) |
| Network | Firewall loaded (default drop), UDP buffers, media port not on IPv6 or Tailscale, bound to the relay tunnel |
| Hardware | LCD, touch, temperature, free disk, throttling |
| Hardening | Log limits, journal limit, hardware watchdog |

Also in the console: the device is **online**, its page shows the running release under
**Software**, and **Health** has no alerts.

**Check:** `… passed, 0 warnings, 0 failed -> ready`.

## 5. Lock and pack (technician)

1. Add the support team's SSH public key(s) to `~/.ssh/authorized_keys` on the Pi.
2. Lock the device:
   ```bash
   sudo vipcon-handover
   ```
   It runs the self-test (stops on any FAIL), sets SSH to keys only (no passwords, no root),
   requires the firewall's rule that keeps SSH to Tailscale only, removes installation leftovers
   (bundles, `device.json`, the Tailscale key, shell history) and writes
   `/etc/appliance/handover.txt`. Keep a copy of the printed record with the order.
3. Console → the device → **Handover card** → **Print** (A5). It explains connect, activate,
   recovery and support to the client, and holds no secrets.
4. `sudo poweroff`, pack the device, power supply, the label (if not on the device) and the card.

**Check:** `vipcon-handover` ends with "Ready" and the console shows the device online until poweroff.

## 6. At the client site (Client Admin, with the handover card)

1. **Network**
   - **Ethernet**: plug it in; the device connects by itself.
   - **Wi-Fi**: power on and wait. After about 90 seconds without a network the screen shows a Wi-Fi
     QR for a temporary hotspot (`Vipcon-Setup-XXXX`). Scan it, choose the office Wi-Fi, enter its
     password. A saved network or a cable ends setup on its own.
2. **Activate**: on a phone on the **same network**, touch the screen and scan the activation QR.
   Create the Client Admin account (once only). Save the **Recovery Kit** (8 one-time codes, shown
   once).
3. **Meet**: sign in at `https://<name>.lan.<root domain>/admin`, create meetings, share links.
   People in the room touch the screen and scan its QR to join. With internet access, links and the
   QR use the public name and work from any network.

**Moving a device**: switch it off and on at the new site. It keeps users, meetings and licence; its
`.lan` name follows the new IP within a minute or two.

## 7. Updates over the air (superadmin)

1. Build and sign the release (section 2).
2. Console → **Releases** → upload the `.tar.gz` and its `.sig`. The signature is checked against the
   release key before anything is stored.
3. **Roll out** to all devices (or pin a version on one device's page, under **Software**). Mark it
   **Urgent** only for fixes that cannot wait for the night.
4. Each device downloads it, checks the SHA-256 and the signature, and installs it **only when no
   meeting runs**: between 01:00 and 05:00 device time, or straight away if urgent. It then checks
   its version, containers, meeting server and heartbeat for 5 minutes. If anything fails it
   **reinstalls the previous release by itself** and reports why.
5. Follow it on the **Releases** page (Devices table) or the device's **Software** card:
   `waiting` → `installing` → `installed`, or `rolled back` with the reason. A rolled-back version is
   not tried again until you press **Retry** (after fixing the cause).

**Offline device** (sovereign or no internet): copy both files to a USB stick, then on the device
(over Tailscale or at a keyboard):
```bash
sudo vipcon-update --from /media/<user>/<stick>/vipcon-device-<version>.tar.gz
```
It waits for meetings to end (add `--now` to skip waiting), with the same signature check and rollback.
`sudo vipcon-update --status` shows what runs, what waits and what happened last.

## 8. Support

Support works over **Tailscale only** (SSH with the support keys; port 22 is closed on the client's
network). Find the device as `vipcon-dev-<id>` in the Tailscale admin console.

| Symptom | Likely cause | What to do |
|---|---|---|
| Console alert **Offline** | Power, network, or the site lost internet | Ask the client to check power and cable/Wi-Fi; meetings in the room keep working offline |
| **Hot** / **Throttled** | Case in a closed cabinet, weak power supply (under-voltage) | Move it to open air; use the 5 V / 3 A supply |
| **On a poor connection** / packet loss | That participant's network (Health page shows who and the path) | Ask them to move closer to Wi-Fi or use a cable |
| **Media relay tunnel (WireGuard) down** | UDP 51820 out blocked at the site, or the server's wg-sync | Check the site firewall allows outgoing UDP; `wg show wg0` on the server |
| **Internet tunnel down** | Outgoing HTTPS/QUIC blocked | Ask the site to allow outgoing 443/7844 |
| Update **rolled back** | Shown in the reason (often: a download from Docker Hub failed) | Fix the cause, then **Retry** on the Releases page |
| Phone can't reach the `.lan` link | Phone not on the office network, or the router blocks private-IP DNS answers | Join the office Wi-Fi; or enable internet access; or allow `lan.<root domain>` in the router |
| Certificate warning | Certificate not installed yet, or the link uses the IP | Wait a few minutes after the first heartbeat |
| Can't start meetings | No active contract | Create or renew the contract |
| Activation code lost or used | — | Console → **New claim QR**, then over Tailscale put the code in `/etc/appliance/claim_code` (root-only) and `sudo systemctl restart vipcon-kiosk` |

## 9. Account recovery (no vendor reset, by design)

Nobody outside the building can reset a password, VIPCON included.

1. **Change password**: any user, signed in (account menu → Change password).
2. **An admin resets a user**: People → the user → Reset password.
3. **Recovery Kit**: 8 one-time codes per Client Admin, shown at activation, renewable on the
   **Security** page. Sign-in page → Forgot password → Recovery code.
4. **Device screen**: hold the screen for 8 seconds; it shows an 8-digit code (10 minutes; a tap
   cancels it; five wrong tries burn it) and a QR to the reset page. Office network only; a Client
   Admin can switch it off on the Security page.

Every reset ends the account's other sessions and is listed under **Recent security events**.

## 10. Encrypted off-site backup (opt-in)

Console (device) → **Security** → **Turn on backup** (admin password). The device makes a **Backup
Key** (`VBK1-…`), shows it once, and backs up daily: accounts, meetings, settings and the audit log
(meeting media is never recorded). Each backup is sealed on the device (AES-256-GCM); the control
plane keeps the 7 newest sealed copies and cannot read them. Lose the key and the backups cannot
be restored.

- **Restore** (after a wipe or on a replacement device, after its activation): Security → Restore
  from backup → Backup Key + the admin password. Everyone is signed out.
- **Turn off**: deletes the off-site copies; the device forgets the key.

## 11. Resetting a device

- **Wipe users and meetings, keep the identity**: in `/opt/appliance`:
  `sudo docker compose stop app && sudo docker compose rm -f app && sudo docker volume rm appliance_appdata && sudo docker compose up -d app`.
- **Factory reset** (removes identity, WireGuard key, data, certificates, licence; the screen shows
  "Device not ready"): `sudo /opt/appliance/factory-reset.sh --yes`. Keeps the installed release,
  firewall, Tailscale and hardening. Provision again with a new `device.json`:
  `sudo /var/lib/vipcon/current/provisioning/install-appliance.sh ~/device.json`.

## Appendix: what is reachable on the device

The firewall (`vipcon-firewall`, nftables table `inet vipcon`) drops everything not listed.

| Port | From | What |
|---|---|---|
| 80, 443/tcp, 443/udp | Office LAN (IPv4) | Caddy: web app, `/api`, `/rtc` signalling (80 redirects) |
| 7881/tcp, 7882/udp | Office LAN (IPv4) and the relay tunnel (`wg-vipcon`) | Meeting media |
| 22/tcp | Tailscale only | SSH for support (keys only after handover) |
| 41641/udp | Any | Tailscale direct connections |
| 67/udp, 53 | Wi-Fi setup hotspot only | DHCP and DNS for the phone setting up Wi-Fi |
| 8000, 7880, 8081, 2019, 20241/tcp | Localhost only | Device app, LiveKit API, Cloudflare tunnel listener, Caddy admin, cloudflared metrics |

Outgoing: HTTPS to the control plane and Docker Hub, Cloudflare tunnel (443/7844), WireGuard
(UDP 51820 to the relay server), Tailscale, NTP.
