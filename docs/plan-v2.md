# VIPCON v2: stabil, tahan jaringan sulit, siap diserahkan sekali pasang

Rencana pengembangan VIPCON berikutnya. Dokumen ini menggantikan draf "Vipcon v2: LiveKit
Replacement Blueprint" (29-11-2026). Tujuannya tetap sama dengan draf itu: lebih stabil, lebih
tahan CGNAT dan firewall, aman, dan tidak bisa "dikunci" oleh pihak ketiga. Caranya berbeda:
**LiveKit dipertahankan** sebagai media engine, dan bagian terbaik draf itu (terowongan
WireGuard, firewall, buffer UDP, monitoring, uji beban) diterapkan di sekelilingnya.

## 1. Keputusan

| Keputusan | Alasan singkat |
|---|---|
| LiveKit tetap dipakai, versi dikunci (sekarang v1.13.11) | Open source (Apache 2.0), berjalan sepenuhnya di Pi, tanpa layanan pihak ketiga dan tanpa lisensi berbayar. Bagian tersulit WebRTC (kontrol kemacetan, NACK/PLI, simulcast, reconnect, Safari) sudah matang. Kalau perlu, bisa di-fork. |
| Tidak membangun SFU sendiri sekarang | Perkiraan 4–9 bulan kerja engineer WebRTC untuk setara produksi; selama itu kualitas meeting turun. Penghematan RAM kecil (LiveKit ±52 MB di Pi). |
| Terowongan **WireGuard** keluar dari Pi ke server relay | Menutup tiga celah yang masih terbuka: CGNAT, IP publik kantor yang berubah, dan restart LiveKit karena perubahan IP. |
| Cloudflare Tunnel dan Tailscale tetap wajib | Cloudflare: link publik untuk halaman dan signaling. Tailscale: jalur dukungan teknis. |
| Pintu tetap terbuka untuk engine lain | Lapisan `vipcon-rtc` di frontend dan `livekit_admin.py` di backend menjadi satu-satunya tempat yang tahu soal LiveKit. |

## 2. Yang sudah berjalan (per `main` 28c7a91, 29-11-2026)

| Area | Kondisi |
|---|---|
| Media | LiveKit di Pi: **satu port UDP (7882) untuk semua rapat** + TCP 7881; API dan signaling hanya di localhost lewat Caddy |
| Akses internet | Cloudflare Tunnel per device (`<site>.<root>`), hanya halaman meeting dan API tamu |
| Relay media | coturn di server: UDP/TCP 3478 dan **TLS 443**, kredensial TURN REST 4 jam; relay ke device **lewat terowongan WireGuard** (Fase 1) |
| Enkripsi | DTLS-SRTP selalu; **E2EE opsional** per rapat (LiveKit E2EE, kunci hanya di fragmen link undangan) |
| Akun | Client Admin, Host, Member; 2FA (TOTP); pemulihan admin dan Recovery Kit |
| Data | Tanpa rekaman; backup terenkripsi opsional dengan kunci milik klien |
| Moderasi | Lobby, admit/tolak, mute, mute semua, kunci rapat, keluarkan (tidak bisa langsung masuk lagi) |
| Device | Kiosk LCD, setup Wi-Fi lewat hotspot, port LAN hanya 80/443/7881/7882 (+22 untuk dukungan) |

## 3. Masalah nyata yang ingin diselesaikan

1. **Kantor di belakang CGNAT atau IP publik yang berubah.** Relay saat ini menjangkau Pi lewat
   IP publik kantor yang dicari agent dengan STUN dan ditulis ke `node_ip` LiveKit. IP yang
   berubah baru diterapkan saat tidak ada rapat (LiveKit harus restart); di antaranya tamu luar
   bisa gagal mendapat media. Belum teruji di belakang CGNAT.
2. **Buffer UDP kernel terlalu kecil.** LiveKit memperingatkan "UDP receive buffer is too small"
   (425 KB, disarankan 5 MB): risiko paket hilang saat ramai.
3. **Kapasitas belum terukur.** Belum ada angka resmi berapa rapat dan peserta yang sanggup
   ditangani Pi 4 sebelum suhu atau CPU menjadi batas.
4. **Kesehatan tidak terlihat.** Admin klien dan superadmin tidak bisa melihat kualitas rapat
   (bitrate, paket hilang) atau beban device.
5. **Device tidak bisa disentuh setelah diserahkan.** Update dan perbaikan harus bisa sampai tanpa
   SSH (lihat Fase 0).

## 4. Arsitektur target

```mermaid
graph TB
    subgraph Kantor["Kantor klien (LAN)"]
        PL["Peserta di kantor"]
        subgraph Pi["VIPCON Pi"]
            Caddy["Caddy :443"]
            App["Device app (FastAPI)"]
            LK["LiveKit (pinned)<br/>UDP 7882 / TCP 7881"]
            CF["cloudflared"]
            WG["wg-vipcon<br/>10.88.x.y"]
            Agent["agent"]
        end
    end
    subgraph Cloud["Server VIPCON"]
        CP["Control plane"]
        WGS["WireGuard 51820/udp<br/>10.88.0.1"]
        TURN["coturn 3478 + TLS 443"]
    end
    subgraph Luar["Internet"]
        PR["Tamu dari luar"]
        CFE["Cloudflare"]
    end

    PL -- "HTTPS / WSS" --> Caddy
    PL <-- "media langsung (LAN)" --> LK
    PR -- "halaman + signaling" --> CFE -- "tunnel" --> CF --> Caddy
    PR <-- "media (UDP/TCP/TLS)" --> TURN
    TURN <-- "media lewat 10.88.0.0/16" --> WGS
    WGS == "terowongan keluar dari Pi<br/>(tanpa port forwarding)" ==> WG
    WG --- LK
    Agent -. "heartbeat, config, update" .-> CP
```

Perubahan utamanya hanya satu jalur: **relay → WireGuard → Pi**, menggantikan relay → IP
publik kantor → Pi. Pi membuka terowongan keluar (UDP 51820) dan menjaganya tetap hidup, jadi
CGNAT, firewall yang hanya mengizinkan koneksi keluar, dan IP yang berubah tidak lagi berpengaruh.

## 5. Fase

### Fase 0 — Siap diserahkan sekali pasang (selesai)

Branch `feat/fase0` (pekerjaan `feat/handover-ready`, disusun ulang di atas `main`).

- [x] `setup-pi.sh`: satu perintah dari Raspberry Pi OS bersih (Docker, Tailscale, driver LCD,
      stack, self-test)
- [x] `harden-os.sh`: batas log, watchdog, pembersihan mingguan
- [x] `vipcon-selftest` dan `vipcon-handover`, disesuaikan dengan Fase 1–3: handover tidak lagi
      membuat firewall sendiri (namanya bentrok dengan firewall Fase 2), self-test memeriksa firewall,
      netcheck, WireGuard, dan health summary. Di Pi uji: 43 PASS, 0 WARN, 0 FAIL.
- [x] **Update OTA bertanda tangan** (lihat "Hasil OTA" di bawah)
- [x] Sesuaikan dengan pemulihan admin yang sudah ada (PR #12, #14): handover tidak menyentuh kode
      reset layar; catatan serah terima dan kartu menjelaskan jalur pemulihan (Recovery Kit, admin
      kedua, layar device) tanpa reset dari vendor; `factory-reset.sh` kini juga menghapus kunci
      WireGuard, status, update yang tertunda, dan catatan serah terima.
- [x] SOP onboarding (`docs/device-onboarding.md`, ditulis ulang untuk alur baru) dan **kartu serah
      terima** yang bisa dicetak dari console (Device → Handover card, A5, tanpa rahasia)

**Selesai bila:** device baru dari kartu SD kosong sampai PASS dengan satu perintah, dan satu
rilis bisa sampai ke device tanpa SSH, termasuk rollback saat gagal.

**Hasil OTA (29-11-2026): lulus.**

| Bagian | Isi |
|---|---|
| Kunci rilis | Ed25519, dibuat `scripts/release-key.sh` di mesin build (`~/.config/vipcon/release-key.pem`, harus dicadangkan offline). Hanya kunci publik yang ada di repo, di control plane, dan di device. |
| Paket | `scripts/make-release.sh`: bundle device (sekitar 0,4 MB) dan `.sig`. |
| Console | Halaman **Releases**: unggah (tanda tangan diperiksa sebelum disimpan), roll out, urgent, retry, hapus; pin versi per device; status update per device beserta alasannya. |
| Agent | Mengunduh rilis yang ditawarkan heartbeat, memeriksa SHA-256 dan tanda tangan, lalu menaruhnya di `/etc/appliance/update`. Versi yang di-rollback tidak diunduh lagi sampai Retry. |
| `vipcon-update` (host) | Timer 10 menit. Pasang hanya bila tidak ada rapat, pukul 01:00–05:00 (atau segera bila urgent). Cek versi, 4 container, meeting server, dan heartbeat baru selama 5 menit; bila gagal, bundle sebelumnya dipasang ulang. `--from` untuk USB. |

Uji di Pi (`client1`):

| Rilis | Hasil |
|---|---|
| A | dipasang sebagai basis (bundle disimpan di `/var/lib/vipcon/releases`) |
| B (urgent) | diunduh dan diverifikasi oleh agent, terpasang dalam sekitar 3,5 menit, sehat; console: *installed 2026.11.29-b* |
| C (sengaja rusak: image LiveKit tidak ada) | installer gagal, otomatis kembali ke B dalam sekitar 5 menit; console: *rolled back*, alasan dan "back on 2026.11.29-b"; C tidak diunduh ulang |

Catatan: pemasangan masih membangun image app dan agent serta menarik image LiveKit dan Caddy dari
Docker Hub. Gangguan jaringan berujung rollback, bukan device rusak. Menyertakan image siap pakai di
dalam paket bisa jadi langkah berikutnya.

### Fase 1 — Terowongan WireGuard untuk media (berjalan di produksi; sisa uji jaringan sulit)

> **Status 29-11-2026:** dibangun, di-merge ke `main` (`28c7a91`), dan berjalan di control plane
> produksi serta Pi uji `client1`. Uji tamu dari data seluler lulus dua arah. Yang belum: tiga uji
> jaringan sulit di bawah. Lihat "Hasil produksi" di akhir bagian ini.

**Server**
- `wg0` di server, `10.88.0.1/16`, UDP 51820 (buka di firewall Lighthouse).
- Layanan kecil `wg-sync` (container dengan `NET_ADMIN`, host network) menyamakan peer `wg0`
  dengan daftar device di database (`wg syncconf`, tanpa memutus peer lain).
- coturn: `allowed-peer-ip=10.88.0.0-10.88.255.255` (sekarang 10.0.0.0/8 ditolak; aturan izin
  lebih spesifik), sehingga relay hanya bisa meneruskan ke device lewat terowongan.
- coturn: **`relay-ip=10.88.0.1`** dengan `external-ip=43.134.177.211/10.88.0.1`. Socket relay
  harus berada di jaringan WireGuard, supaya paket relay → Pi **dan** Pi → relay sama-sama lewat
  terowongan (lihat "Jalur balik" di bawah). Browser tetap melihat alamat relay publik.

**Control plane**
- Kolom device: `wg_pubkey`, `wg_ip` (dialokasikan dari 10.88.0.0/16, tidak pernah dipakai ulang).
- Endpoint bertanda tangan `POST /api/v1/wireguard`: device mengirim public key-nya, menerima
  `wg_ip`, public key server, endpoint. **Private key dibuat di Pi dan tidak pernah keluar.**

**Device**
- Unit host `vipcon-wg.service` (`wg-quick@wg-vipcon` dari `/etc/appliance/wg/`), dimulai
  **sebelum** `appliance.service` (LiveKit hanya membaca daftar interface saat mulai),
  `PersistentKeepalive = 25`.
- Agent: buat key sekali, daftarkan, tulis config; host yang menyalakan interface (pola yang sama
  dengan `vipcon-livekit-restart.path`).
- LiveKit: `node_ip` = IP LAN **dan `advertise_internal_ip: true`** (wajib). Dengan `node_ip`
  terisi dan opsi ini `false`, LiveKit *mengganti* semua kandidat host dengan `node_ip`, sehingga
  `10.88.x.y` hilang. Dengan `true`, kandidat *ditambahkan*: IP LAN untuk peserta di gedung,
  `10.88.x.y` untuk relay. Setelah terbukti, alur STUN dan `node_ip` publik di agent dihapus,
  sehingga tidak ada lagi restart LiveKit karena perubahan IP.
- LiveKit hanya membuka socket UDP 7882 per interface **saat start** (teruji pada v1.13.11):
  `wg-vipcon` harus sudah ada sebelum `appliance.service` (lihat di atas). `vipcon-selftest`
  memeriksa bahwa 7882 terikat ke IP `10.88.x.y`.
- Media LAN hanya lewat IPv4: IPv6 dikecualikan di `rtc.ips` LiveKit (lihat Fase 2).
- Tanpa internet: terowongan diam, rapat di LAN tetap jalan (sudah begitu sekarang).

**Jalur balik (penyebab audio/video satu arah bila salah)**

```
tamu ──TURN──▶ coturn [relay 10.88.0.1:p] ──wg0──▶ Pi 10.88.x.y:7882   (cek ICE dari tamu)
tamu ◀─TURN─── coturn [relay 10.88.0.1:p] ◀─wg0── Pi 10.88.x.y:7882   (jawaban Pi: rute 10.88/16)
```

- Pi menerima cek ICE dari `10.88.0.1:p` (kandidat peer-reflexive) dan menjawab ke alamat itu;
  rute `10.88.0.0/16` di `wg-vipcon` membawanya lewat terowongan. Tidak perlu policy routing di Pi.
- Cek ICE yang Pi kirim ke alamat relay *publik* gagal (keluar lewat router kantor dengan alamat
  sumber `10.88.x.y`). Itu wajar: satu arah ICE yang berhasil sudah cukup untuk pasangan kandidat.
- Yang **salah**: coturn me-relay dari IP privat server (`10.3.0.15`, seperti sekarang). Jawaban Pi
  ke `10.3.0.15` tidak punya rute lewat terowongan, dan AllowedIPs di kedua sisi menolaknya.

**Migrasi**: satu coturn tidak bisa me-relay rapi ke device lama (IP publik kantor, relay dari
`10.3.0.15`) dan device baru (WireGuard, relay dari `10.88.0.1`) sekaligus. Pilihan: pindahkan semua
device dalam satu jendela perawatan, atau sementara jalankan instance coturn kedua (port lain)
khusus jalur WireGuard, lalu control plane mengirim alamat relay yang sesuai per device.

**Prototipe dulu** (sebelum membangun `wg-sync` dan endpoint): WireGuard manual antara server dan
satu Pi uji, coturn kedua dengan `relay-ip=10.88.0.1`, satu tamu dari data seluler. Lulus bila
audio dan video berjalan **dua arah** dan `chrome://webrtc-internals` menunjukkan pasangan
kandidat relay ↔ `10.88.x.y`.

**Uji:** tamu dari data seluler dengan Pi di belakang CGNAT (hotspot HP), IP kantor diganti di
tengah hari, dan jaringan yang hanya membuka 443.

**Selesai bila:** tamu luar mendapat media **dua arah** di ketiga kondisi itu tanpa restart
LiveKit, dan peserta di gedung tetap memakai jalur LAN langsung (bukan relay).

**Hasil prototipe (29-11-2026): lulus.** WireGuard manual server (`10.88.0.1`) ↔ Pi uji
(`10.88.0.2`, LiveKit 1.13.11 dengan `advertise_internal_ip: true`), coturn kedua dengan
`relay-ip=10.88.0.1` dan coturn lama dihentikan selama uji (jalur WireGuard satu-satunya).
Host di laptop pada Wi-Fi kantor, tamu di HP dengan data seluler.

| Ukuran | Hasil |
|---|---|
| Terowongan | handshake OK, ping server → Pi ±35 ms |
| Pi → server (media host ke tamu) | 10,2 MB |
| Server → Pi (media tamu ke host) | 4,0 MB |
| Error / drop di `wg-vipcon` | 0 |
| Kandidat LAN dan Tailscale Pi | ditolak coturn (sesuai `allowed-peer-ip`) |
| Audio dan video | lancar dua arah (dinilai pengguna) |

Belum diuji di prototipe: Pi di belakang CGNAT, IP kantor berubah di tengah rapat, jaringan yang
hanya membuka 443 (TURN-TLS lewat terowongan), dan device lama + baru pada satu coturn.

**Hasil produksi (29-11-2026): lulus untuk tamu dari data seluler.**

Implementasi akhir, dan bedanya dengan rancangan di atas:

| Bagian | Yang dibangun |
|---|---|
| Alamat device | Diturunkan dari ID device: `10.88.0.0 + id + 1` (client1 = `10.88.0.2`). Hanya satu kolom baru, `wg_public_key`; tidak perlu tabel alokasi karena ID tidak pernah dipakai ulang. |
| Konfigurasi | Heartbeat mengembalikan blok `wireguard` (alamat, jaringan, key server, endpoint, keepalive 25) bila TURN, DNS publik, dan akses internet aktif. `POST /api/v1/wireguard` hanya mendaftarkan public key (422 key tidak valid, 409 key milik device lain, dicatat di audit). |
| Server | Container `wg-sync` memegang `wg0` dan private key server (hanya root). App (uid 10001) menulis daftar peer ke folder sendiri `/wg/peers`; `wg-sync` menerapkannya tiap 10 detik dengan `wg syncconf`. |
| coturn | `relay-ip=10.88.0.1`, `external-ip=<publik>/10.88.0.1`, `allowed-peer-ip=10.88.0.0-10.88.255.255`; dimulai setelah `wg-sync` sehat. |
| Device | Agent membuat key (mode 600), mendaftarkan public key, menulis config; `vipcon-wg.path` → `wg-apply.sh` menyalakan `wg-quick@wg-vipcon` (sebelum `appliance.service`). Config kosong = terowongan dimatikan. |
| LiveKit | Dengan terowongan aktif: `node_ip` = IP LAN, `advertise_internal_ip: true`, tanpa STUN. Restart untuk mengikat `wg-vipcon` dibatasi sekali per 10 menit. |
| Migrasi | Hanya ada satu device, jadi coturn produksi langsung dipindah ke relay `10.88.0.1`; coturn kedua tidak diperlukan. |

Bug yang ditemukan saat deploy dan sudah diperbaiki: app control plane berjalan non-root dan gagal
diam-diam menulis daftar peer ke `/wg` milik root (0 peer di `wg0`). Sekarang app punya subfolder
sendiri, kegagalan menulis dicatat di log, dan sudah diuji dengan uid produksi.

Uji: host di laptop pada Wi-Fi kantor, tamu di HP dengan data seluler, relay produksi (bukan coturn
uji).

| Ukuran | Hasil |
|---|---|
| Peer di `wg0` | 1 (client1), diterapkan otomatis dari database |
| Pi → server (media host ke tamu) | 68,3 MiB |
| Server → Pi (media tamu ke host) | 17,3 MiB |
| Error di `wg-vipcon` | 0 (3 paket drop dari ±66 ribu) |
| Kandidat LAN dan Tailscale Pi | ditolak coturn (sesuai `allowed-peer-ip`) |
| Audio dan video | lancar dua arah |

Sisa sebelum Fase 1 dinyatakan selesai:
- [ ] Pi di belakang CGNAT (hotspot HP).
- [ ] IP publik kantor berubah di tengah rapat.
- [ ] Jaringan tamu yang hanya membuka 443 (TURN-TLS).
- [ ] `vipcon-selftest` memeriksa 7882 terikat ke `10.88.x.y` (menunggu Fase 0 di-rebase ke `main`).
- [ ] Peserta di gedung tetap memakai jalur LAN langsung (cek `chrome://webrtc-internals`).

### Fase 2 — Hardening jaringan device (berjalan di produksi; sisa Caddy dan selftest)

> **Status 29-11-2026:** firewall, pengecualian IPv6/Tailscale di LiveKit dan buffer UDP
> di-merge ke `main` dan berjalan di Pi uji `client1`. Lihat "Hasil" di akhir bagian ini.

- `sysctl` (`/etc/sysctl.d/90-vipcon-net.conf`): `net.core.rmem_max` dan `wmem_max` 5 MB,
  `rmem_default` 1 MB; peringatan LiveKit hilang.
- Firewall nftables **statis** milik VIPCON (tabel sendiri, aturan Docker tidak disentuh):

  | Port | LAN (`eth0`, `wlan0`) | `wg-vipcon` | `tailscale0` | Lainnya / IPv6 global |
  |---|---|---|---|---|
  | 80, 443/tcp, 443/udp | izinkan | tolak | tolak | tolak |
  | 7882/udp, 7881/tcp | izinkan (IPv4) | izinkan | tolak | **tolak** |
  | 22/tcp | tolak | tolak | izinkan | tolak |
  | 51820/udp (balasan WireGuard) | lewat aturan koneksi *established* | — | — | — |

  Aturan memakai nama interface (`iifname`), bukan alamat, supaya tetap benar saat IP berubah.
  Lalu lintas keluar dan koneksi *established/related* selalu diizinkan.
- **Temuan saat ini:** LiveKit di Pi juga mendengarkan 7882/udp di **alamat IPv6 global** dan di IP
  Tailscale. Bila router kantor meneruskan IPv6 masuk, port media terjangkau langsung dari
  internet. Perbaikan: kecualikan IPv6 di `rtc.ips` LiveKit (media LAN cukup IPv4) dan tolak di
  firewall seperti tabel di atas.
- Batas laju join dan passcode di Caddy untuk jalur publik (melengkapi batas di app).

**Selesai bila:** `vipcon-selftest` memeriksa buffer, firewall dan alamat yang diikat LiveKit;
pemindaian dari LAN hanya melihat port di tabel; 7882 tidak terikat ke IPv6 global atau
`tailscale0`.

**Hasil (29-11-2026): lulus.**

| Bagian | Yang dibangun |
|---|---|
| Firewall | `device/firewall/vipcon.nft`, tabel `inet vipcon` dengan input default **drop**; dimuat awal oleh `vipcon-firewall.service` (setelah `nftables.service`, bila diaktifkan). LAN dikenali dari nama `eth*`, `end*`, `enx*`, `wlan*`, hanya IPv4. Tambahan di luar tabel: ICMP/ICMPv6, balasan DHCP/DHCPv6, UDP 41641 (koneksi langsung Tailscale), dan DHCP+DNS di `wlan*` untuk hotspot setup Wi-Fi. |
| LiveKit | `interfaces.excludes` + `tailscale0`, `ips.excludes: "::/0"`. Device lama dimigrasikan oleh `migrate-livekit.sh`. |
| Buffer UDP | `rmem_max`/`wmem_max` 5 MB, `rmem_default` 1 MB |
| Pemeriksaan | `vipcon-netcheck`: firewall, buffer, dan alamat 7882 (bukan IPv6, bukan Tailscale, terikat ke terowongan) |
| CI | ruleset divalidasi dengan `nft -c`; tes aturan per interface dan migrasi `livekit.yaml` |

| Ukuran | Hasil |
|---|---|
| 7882/udp terikat ke | sebelum: 5 alamat (termasuk IPv6 global dan Tailscale); sesudah: hanya LAN IPv4 dan `10.88.0.2` |
| Scan lewat Tailscale | hanya 22 terbuka |
| Scan lewat terowongan | hanya 7881 terbuka (7882/udp terbukti oleh media relay) |
| Peserta di kantor (2 perangkat) | LAN langsung, `192.168.1.x` ↔ `192.168.1.23:7882` |
| Tamu dari data seluler | relay `10.88.0.1` ↔ `10.88.0.2:7882`; ±150 MB lewat terowongan, 0 error |
| `vipcon-netcheck` | 6/6 ok |

Catatan: SSH dari LAN kini ditolak (hanya lewat Tailscale), dan console tidak terbuka lewat Tailscale.

Sisa:
- [ ] Batas laju join dan passcode di Caddy untuk jalur publik.
- [ ] `vipcon-selftest` memanggil `vipcon-netcheck` (menunggu Fase 0 di-rebase ke `main`).
- [ ] Uji firewall saat Pi dalam mode hotspot setup Wi-Fi di perangkat nyata.

### Fase 3 — Monitoring dan kesehatan (berjalan di produksi; sisa notifikasi)

> **Status 29-11-2026:** di-merge ke `main` dan berjalan di control plane serta Pi uji `client1`.
> Lihat "Hasil" di akhir bagian ini.

- LiveKit: metrik Prometheus di `127.0.0.1` dan webhook ke device app.
- Panel **Kesehatan** di `/admin`: rapat aktif, peserta, bitrate, paket hilang per peserta, CPU,
  suhu, ruang disk, status internet (tunnel, relay, WireGuard).
- Heartbeat mengirim ringkasan tanpa data pribadi (jumlah rapat/peserta, suhu, paket hilang
  rata-rata, versi) agar superadmin melihat seluruh armada di console, dengan peringatan bila
  device panas, disk hampir penuh, atau offline.

**Selesai bila:** gangguan kualitas rapat terlihat di console tanpa SSH.

**Hasil (29-11-2026): lulus.**

Bedanya dengan rancangan: data kualitas diambil dari **browser peserta**, bukan metrik Prometheus atau
webhook LiveKit. Metrik server LiveKit hanya berupa total per server, tanpa rincian per peserta atau
rapat, dan webhook tidak membawa data kualitas.

| Bagian | Yang dibangun |
|---|---|
| Browser peserta | `stats.js`: tiap 10 detik mengirim kualitas koneksi, jalur (langsung/relay), paket hilang masuk/keluar, RTT, dan bitrate ke `POST /api/v1/stats`. Dibuktikan dengan token meeting (boleh kedaluwarsa, maksimal 12 jam); juga terbuka lewat Cloudflare untuk tamu. Disimpan di memori saja dan hilang 35 detik setelah laporan berhenti. |
| Halaman Health (`/admin`, Client Admin) | Suhu, beban CPU, memori, disk, uptime, *throttling*; status layanan VIPCON, Cloudflare, relay, dan handshake WireGuard; tabel peserta per rapat dengan yang bermasalah di atas. Diperbarui tiap 5 detik. |
| Heartbeat | Ringkasan angka saja: jumlah rapat/peserta, koneksi buruk, peserta lewat relay, paket hilang rata-rata/maks, RTT, LiveKit hidup, beban CPU, *throttling*. |
| Console superadmin | Kolom Health dan "In meetings" di daftar device; kartu "Needs attention" di Overview; kartu Health dengan 4 grafik 2 jam di halaman device. Umur handshake WireGuard dibaca dari `wg-sync` di server. |
| Peringatan | Offline, panas (≥75/80 °C), disk (≥85/95%), *throttling*, LiveKit mati, tunnel internet putus, WireGuard tanpa handshake >3 menit, peserta berkoneksi buruk, paket hilang ≥10%. |

Koneksi dianggap buruk bila browser melaporkannya buruk, paket hilang ≥5%, atau RTT ≥400 ms.

Temuan saat deploy: kernel 6.18 di Pi tidak lagi menyediakan `get_throttled`. *Throttling* kini dibaca
dari sensor tegangan `rpi_volt` dan batas suhu 80 °C.

Uji di produksi: 2 rapat, 7 peserta. Setelah browser di-reload, 4 peserta melapor; heartbeat mencatat
koneksi buruk, paket hilang, dan RTT 73–90 ms. Pi pada 71–75 °C dengan beban CPU 44–135%.

Sisa:
- [ ] Notifikasi (email/Telegram) saat ada peringatan.
- [ ] Cari tahu kenapa sebagian peserta tidak melapor (tab di latar belakang di HP, browser tertentu).
- [ ] Deploy yang me-restart LiveKit memutus rapat sebentar: tunggu sampai tidak ada rapat (OTA di Fase 0).

### Fase 4 — Uji beban dan batas resmi

- Alat uji beban LiveKit (`lk load-test`) dari mesin di LAN yang sama dan lewat relay.
- Skenario: 1, 3, 5 rapat bersamaan; 4–20 peserta; kamera 720p dan screen share; E2EE nyala dan
  mati; Pi 4 dengan casing aslinya (cek throttling suhu).
- Hasil: angka resmi per plan (Standard, Pro, Enterprise) dan rekomendasi hardware (Pi 4, Pi 5,
  Orange Pi 5); batas ditegakkan oleh lisensi (`max_participants`, `max_concurrent_meetings`).

**Selesai bila:** batas di landing page dan di lisensi berasal dari hasil uji, bukan perkiraan.

### Fase 5 — Lapisan `vipcon-rtc` (selesai)

> **Status 29-11-2026:** selesai. Hanya `device/web/src/rtc/livekit.js` yang mengimpor
> `livekit-client`, dan hanya `device/app/livekit_admin.py` yang tahu API, token, dan bentuk data
> LiveKit. Lihat "Hasil" di akhir bagian ini.

- Modul kecil `device/web/src/rtc/` yang membungkus `livekit-client`: sambung, terbitkan
  kamera/mic/layar, daftar peserta, event, E2EE. `Room.jsx`, `VideoTile.jsx`, `Panels.jsx`,
  `e2ee.js` hanya memakai modul ini.
- Backend: `livekit_admin.py` sudah menjadi lapisan serupa; semua akses LiveKit lewat situ.

**Selesai bila:** tidak ada import `livekit-client` di luar `rtc/`. Mengganti engine nantinya
hanya menyentuh dua lapisan ini.

**Hasil (29-11-2026):**

| Lapisan | Isi |
|---|---|
| Browser: `rtc/index.js` | Kontrak netral: `createCall({url, token, e2eeKey})` dengan `connect`, `disconnect`, `participants()`, `setMic`, `setCamera`, `setScreenShare`, `send`, `sample()`, dan event (`change`, `joined`, `screen-share`, `muted-by-host`, `data`, `e2ee-error`, `reconnecting`, `reconnected`, `ended`). Peserta: `id`, `identity`, `name`, `isLocal`, `isHost`, `has()`, `isOn()`, `attach()`, `onChange()`. |
| Browser: `rtc/livekit.js` | Satu-satunya file yang mengimpor `livekit-client`. Juga memegang E2EE (key provider, worker) dan pembacaan statistik WebRTC. |
| Pemakai | `Room.jsx`, `VideoTile.jsx`, `Panels.jsx`, `e2ee.js`, `stats.js` hanya memakai kontrak di atas. |
| Backend: `livekit_admin.py` | Ditambah `join_token`, `verify_join_token`, `active_rooms`, `participants`, `close_room`; `main.py` hanya memakai fungsi netral lewat `import livekit_admin as rtc`. Format Twirp (camelCase/snake_case), `metadata`, dan klaim token tidak lagi muncul di `main.py`. |

Uji: tes backend (33 lulus, termasuk tes batas yang gagal bila format LiveKit bocor ke `main.py`);
rapat nyata di lokal dengan LiveKit 1.13.11 dan peserta dummy `lk load-test`: video peserta tampil,
panel People, keluarkan peserta, statistik Health dari browser, dan akhiri rapat (room benar-benar
tertutup).

Yang sengaja dibiarkan: nama field `livekit_ok` di API Health dan kolom heartbeat (kontrak data
dengan console; berarti "media server hidup"), dan agent yang mengatur `livekit.yaml` (infrastruktur
device, bukan aplikasi).

### Fase 6 — Evaluasi engine lain (hanya bila ada pemicu)

Pemicu: hasil Fase 4 menunjukkan batas yang tidak bisa diatasi dengan hardware, fitur wajib
yang tidak didukung LiveKit, atau perubahan lisensi LiveKit.
Metode: prototipe (Pion/Go) di belakang `vipcon-rtc`, dijalankan berdampingan di device uji,
dibandingkan dengan skenario Fase 4. Pindah hanya bila lebih baik di semua skenario.

### Lanjutan E2EE (setelah Fase 3)

- Kunci diganti saat peserta dikeluarkan (peserta yang dikeluarkan tidak bisa mendekripsi rapat
  berikutnya), memakai rotasi kunci LiveKit E2EE.
- MLS hanya bila ada klien yang mensyaratkan; belum ada library browser yang matang.

## 6. Yang sengaja tidak diambil dari draf sebelumnya

| Usulan draf | Alasan tidak diambil |
|---|---|
| SFU sendiri (Rust/Go) pengganti LiveKit | Lihat Keputusan; jadi Fase 6 bersyarat |
| Port UDP acak per rapat (40001–40005) dan "stealth mode" | Sekarang satu port untuk semua rapat; port hanya terbuka di LAN dan hanya menjawab STUN dengan kredensial ICE yang valid. Aturan nftables dinamis menambah titik gagal. |
| Blokir otomatis IP setelah >5 paket tidak valid/detik | Semua tamu luar datang dari **satu IP relay**; satu blokir memutus semuanya (DoS buatan sendiri). Firewall statis (Fase 2) sudah membatasi siapa yang bisa mengirim. |
| MLS untuk pertukaran kunci | Belum ada library browser yang matang; E2EE saat ini sudah menutup akses device dan relay |
| RAM idle < 150 MB untuk seluruh sistem | Tidak realistis dengan Docker, FastAPI, Caddy dan OS (sekarang ±430 MB, cukup lega di Pi 4 GB) |
| TURN di port 5349 | Diblokir di jaringan yang hanya membuka 443; sudah memakai TLS 443 |

## 7. Risiko

| Risiko | Mitigasi |
|---|---|
| Satu server relay = satu titik gagal untuk tamu luar | Rapat di LAN tidak terdampak; Fase 3 memberi peringatan; relay kedua di region lain bila jumlah klien bertambah (konfigurasi, bukan kode) |
| Kuota traffic server | Metering relay per device di Fase 3; batas per plan |
| Update OTA gagal di lokasi klien | Rollback otomatis + health-check; paket bertanda tangan; update hanya saat tidak ada rapat |
| Audio/video satu arah lewat terowongan | coturn me-relay dari `10.88.0.1`; prototipe dua arah sebelum Fase 1 dibangun penuh; self-test memeriksa kandidat `10.88.x.y` |
| Port media terbuka lewat IPv6 global | IPv6 dikecualikan di LiveKit + firewall per interface (Fase 2) |
| Versi LiveKit tertinggal | Update LiveKit lewat OTA setelah lolos skenario Fase 4 di device uji |

## 8. Urutan dan perkiraan

| Fase | Perkiraan |
|---|---|
| 0. Sekali pasang + OTA | 1–2 minggu (**selesai**) |
| 1. WireGuard | 1–2 minggu (**berjalan di produksi**; sisa uji jaringan sulit) |
| 2. Hardening jaringan | 2–3 hari (**berjalan di produksi**; sisa Caddy dan selftest) |
| 3. Monitoring | 1–2 minggu (**berjalan di produksi**; sisa notifikasi) |
| 4. Uji beban | 3–5 hari |
| 5. `vipcon-rtc` | 3–5 hari (**selesai**) |
| 6. Engine lain | hanya bila dipicu |

Fase 2 kecil dan bisa disisipkan kapan saja; Fase 1 sebaiknya sebelum device kedua dipasang di
lokasi klien.
