#!/usr/bin/env bash
# Mock verifier: deterministic, fast, no GPU.
set -euo pipefail
tier="${1:-smoke}"
exec python3 .swarm/verify.py "$tier"
