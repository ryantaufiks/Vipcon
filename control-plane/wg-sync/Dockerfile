FROM alpine:3.20
RUN apk add --no-cache wireguard-tools-wg iproute2 jq
COPY sync.sh /sync.sh
ENTRYPOINT ["sh", "/sync.sh"]
HEALTHCHECK --interval=10s --timeout=3s CMD ip link show wg0 >/dev/null && test -s /wg/server.pub
