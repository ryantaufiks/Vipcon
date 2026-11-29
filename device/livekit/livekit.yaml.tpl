port: 7880
# API and signalling on localhost only: browsers reach /rtc through Caddy. Media ports
# (rtc.tcp_port, rtc.udp_port) still listen on the LAN.
bind_addresses:
  - "127.0.0.1"
rtc:
  # Never offer the Docker bridge (every container uses the host network) or Tailscale (support
  # access only) to browsers, and keep media off IPv6: on the LAN it is IPv4 only, so a router that
  # forwards IPv6 cannot expose the media port to the internet.
  interfaces:
    excludes:
      - docker0
      - tailscale0
  ips:
    excludes:
      - "::/0"
  tcp_port: 7881
  udp_port: 7882
  use_external_ip: false
  node_ip: __LAN_IP__
keys:
  __LIVEKIT_KEY__: __LIVEKIT_SECRET__
logging:
  level: info
room:
  empty_timeout: 300
