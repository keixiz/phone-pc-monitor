#!/usr/bin/env bash
# 公网中转（服务器端）启动脚本。适用于有公网 IP 的 Linux 服务器，最小依赖只有 aiohttp。
# 用法: ./run_tunnel_server.sh <强随机token> [控制端口] [公网访问端口]
# 例:   ./run_tunnel_server.sh MyLongToken123 7001 8000
set -e
cd "$(dirname "$0")"
if [ -z "${1:-}" ]; then
  echo "用法: $0 <强随机token> [控制端口默认7001] [公网访问端口默认8000]"
  echo "电脑端也要填同一个 token；公网访问端口就是手机访问的端口。"
  exit 1
fi
TOKEN="$1"
CPORT="${2:-7001}"
PPORT="${3:-8000}"
python3 -m pip install --quiet -r requirements-tunnel.txt
exec python3 monitor-lan.py --tunnel-server --tunnel-token "$TOKEN" \
  --tunnel-control-port "$CPORT" --tunnel-public-port "$PPORT"
