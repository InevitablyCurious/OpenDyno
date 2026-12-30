"""Egress contract for sandboxed bench worker cells.

Single source of truth for the worker/egress-sidecar network contract
(WO-BENCH-WORKER-SANDBOX-HARDENING).

Contract:
- The worker container runs on EGRESS_NETWORK, a Docker network created with
  ``--internal``: it has ZERO internet route and no direct host access.
- The worker reaches the model API, and the variant's server in a
  variant B run, ONLY through a per-run egress sidecar container whose name is
  ``egress_container_name(run_label)``. The sidecar is attached to BOTH
  EGRESS_NETWORK and the routable bench network.
- The sidecar forwards its listening ports to allowlisted upstreams (the
  port->upstream map is duplicated verbatim in
  images/sidecar/egress-sidecar.js, which this module defines the contract
  for):
    EGRESS_MODEL_PORT       (4545) -> the origin in EGRESS_MODEL_UPSTREAM_ENV
                                      (the run's model endpoint, from its
                                      model card)
    EGRESS_VARIANT_PORT     (4560) -> the origin in EGRESS_VARIANT_UPSTREAM_ENV
                                      (the variant's server; only when
                                      set, which only variant B cells do)
- Ingress forward (WO-25): when EGRESS_INGRESS_CELL_HOST_ENV is set, the
  sidecar additionally listens on EGRESS_INGRESS_PORT_ENV and forwards to the
  named cell container's serve port, so host :8719 reaches the cell's
  live-view `opencode serve` while the cell stays internal-only.
- Worker-facing URLs are plain HTTP to the sidecar; TLS to the endpoint starts
  at the sidecar.

Stdlib only by design: importable from any harness context without deps.
"""

import hashlib
import ipaddress
from urllib.parse import urlsplit

EGRESS_NETWORK = "bench-internal"

# Model route: the sidecar listens on EGRESS_MODEL_PORT and forwards to the one
# endpoint of the run, whose origin (scheme://host[:port], as the sidecar sees
# it) it reads from this env var. There is no default: a run without an endpoint
# has no way out.
EGRESS_MODEL_PORT = 4545
EGRESS_MODEL_UPSTREAM_ENV = "BENCH_MODEL_UPSTREAM"

# What a container calls the machine it runs on.
_HOST_FROM_A_CONTAINER = "host.docker.internal"

# Variant route: the sidecar listens on EGRESS_VARIANT_PORT and forwards to the
# variant's server, whose origin (scheme://host:port, as the sidecar sees
# it, e.g. http://host.docker.internal:8000) it reads from this env var. The
# harness sets it on variant B cells only, so an A cell has no route to the variant.
EGRESS_VARIANT_PORT = 4560
EGRESS_VARIANT_UPSTREAM_ENV = "BENCH_VARIANT_UPSTREAM"

# Ingress forward (WO-25): the sidecar publishes host serve_host_port -> the
# cell's serve_container_port, so the live-view `opencode serve` stays reachable
# while the cell itself remains on the --internal network only. Read by
# images/sidecar/egress-sidecar.js via env (names MUST match the JS literals).
EGRESS_INGRESS_CELL_HOST_ENV = "BENCH_INGRESS_CELL_HOST"
EGRESS_INGRESS_PORT_ENV = "BENCH_INGRESS_PORT"


def egress_container_name(run_label: str) -> str:
    """Deterministic DNS-safe sidecar container name for a run."""
    return f"bench-egress-{hashlib.sha256(run_label.encode('utf-8')).hexdigest()[:12]}"


def _is_this_machine(host: str) -> bool:
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_loopback or address.is_unspecified


def model_upstream(base_url: str) -> str:
    """The endpoint's origin as the sidecar sees it.

    A server on this machine is ``localhost`` to the person who wrote the address
    down, and ``host.docker.internal`` to a container.
    """
    parts = urlsplit(base_url)
    host = parts.hostname or ""
    if _is_this_machine(host):
        host = _HOST_FROM_A_CONTAINER
    elif ":" in host:
        host = f"[{host}]"
    port = f":{parts.port}" if parts.port else ""
    return f"{parts.scheme}://{host}{port}"


def worker_model_base_url(run_label: str, base_url: str) -> str:
    """The model's base URL as the worker calls it: the sidecar, same path."""
    path = urlsplit(base_url).path.rstrip("/")
    return f"http://{egress_container_name(run_label)}:{EGRESS_MODEL_PORT}{path}"
