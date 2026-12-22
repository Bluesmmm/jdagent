#!/bin/zsh
# Sets up or updates the Hong Kong relay from this Mac: copies deploy/hk-relay/ to /root/hk-relay on that machine and
# runs setup.sh there (HAProxy only; no SSH, password, firewall or other security changes). docs/hong-kong-relay.md
# has the whole procedure; run this only at its step for it.
# Usage: deploy/deploy-hk.sh   (needs an aliyun-hk entry in ~/.ssh/config)
set -euo pipefail
cd "$(dirname "$0")/.."

host=$(ssh -G aliyun-hk | awk '$1 == "hostname" {print $2}')
if [[ $host == aliyun-hk || -z $host ]]; then
  echo "no aliyun-hk entry in ~/.ssh/config yet (docs/hong-kong-relay.md, step 3)" >&2
  exit 1
fi
if ! grep -q "allow $host/32" deploy/Caddyfile; then
  echo "note: deploy/Caddyfile doesn't trust $host yet: Singapore will drop its PROXY headers and see this relay's" >&2
  echo "      own address for everyone who comes through it (docs/hong-kong-relay.md, step 5)" >&2
fi

tar -C deploy/hk-relay -cf - haproxy.cfg setup.sh \
  | ssh aliyun-hk 'set -e; rm -rf /root/hk-relay; mkdir -m 700 /root/hk-relay; tar -C /root/hk-relay -xf -
      bash /root/hk-relay/setup.sh'
