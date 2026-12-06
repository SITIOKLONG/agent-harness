#!/usr/bin/env bash
# Template verifier. Replace the body with your real evaluation.
set -euo pipefail
tier="${1:-smoke}"
exec python3 .swarm/verify.py "$tier"
