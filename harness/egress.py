"""Egress contract for sandboxed bench worker cells.

Single source of truth for the worker/egress-sidecar network contract
(WO-BENCH-WORKER-SANDBOX-HARDENING).

Contract:
- The worker container runs on EGRESS_NETWORK, a Docker network created with
  ``--internal``: it has ZERO internet route and no direct host access.
- The worker reaches its models, and the one server a setup may name, ONLY
  through a per-run egress sidecar container whose name is
  ``egress_container_name(run_label)``. The sidecar is attached to BOTH
  EGRESS_NETWORK and the routable bench network.
- The sidecar forwards its listening ports to what the run names, nothing else
  (images/sidecar/egress-sidecar.js reads the same two variables):
    EGRESS_MODEL_PORT, and the ports after it: one per address the run's models
        live at, from EGRESS_UPSTREAMS_ENV, a JSON list of
        {"port", "origin", "key"}
    EGRESS_TOOLS_PORT: the server the setup's tools need, from
        EGRESS_TOOLS_UPSTREAM_ENV; only when the setup names one
- Ingress forward (WO-25): when EGRESS_INGRESS_CELL_HOST_ENV is set, the
  sidecar additionally listens on EGRESS_INGRESS_PORT_ENV and forwards to the
  named cell container's serve port, so host :8719 reaches the cell's
  live-view `opencode serve` while the cell stays internal-only.
- Worker-facing URLs are plain HTTP to the sidecar; TLS to the endpoint starts
  at the sidecar.
- The sidecar holds the keys, never the worker container: it puts each route's
  key into the request on the way out. A route without a key passes the request
  on as it came.

Stdlib only by design: importable from any harness context without deps.
"""

import hashlib
import ipaddress
import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from urllib.parse import urlsplit

EGRESS_NETWORK = "bench-internal"

# The first model route; the run's other addresses take the ports after it.
EGRESS_MODEL_PORT = 4545
# Every model route with its key. The value holds keys: it goes to the sidecar by
# name, never in a command line.
EGRESS_UPSTREAMS_ENV = "BENCH_UPSTREAMS"

# What a container calls the machine it runs on.
_HOST_FROM_A_CONTAINER = "host.docker.internal"

# The server a setup's tools need outside the container (UPSTREAM= in its .env), and
# what the tools find its address under inside: the same name.
EGRESS_TOOLS_PORT = 4560
EGRESS_TOOLS_UPSTREAM_ENV = "BENCH_TOOLS_UPSTREAM"
TOOLS_UPSTREAM_ENV = "UPSTREAM"
#: The ``.env`` key whose value is the tools upstream's secret (host/sidecar only).
TOOLS_UPSTREAM_KEY_ENV = "UPSTREAM_KEY"
#: The ``.env`` key overriding the auth header form sent for the tools upstream.
TOOLS_UPSTREAM_HEADER_ENV = "UPSTREAM_HEADER"
#: The sidecar env carrying the tools key (value never logs).
EGRESS_TOOLS_UPSTREAM_KEY_ENV = "BENCH_TOOLS_UPSTREAM_KEY"
#: The sidecar env carrying the header template (``{key}`` placeholder).
EGRESS_TOOLS_UPSTREAM_HEADER_ENV = "BENCH_TOOLS_UPSTREAM_HEADER"
#: The default auth header the sidecar sends for the tools upstream.
TOOLS_AUTH_HEADER_DEFAULT = "Authorization: Bearer {key}"

# Ingress forward (WO-25): the sidecar publishes host serve_host_port -> the
# cell's serve_container_port, so the live-view `opencode serve` stays reachable
# while the cell itself remains on the --internal network only. Read by
# images/sidecar/egress-sidecar.js via env (names MUST match the JS literals).
EGRESS_INGRESS_CELL_HOST_ENV = "BENCH_INGRESS_CELL_HOST"
EGRESS_INGRESS_PORT_ENV = "BENCH_INGRESS_PORT"


@dataclass(frozen=True)
class ModelRoute:
    """A port of the sidecar, the address it leads to, and that address's key."""

    port: int
    origin: str
    key: str | None = field(default=None, repr=False)


def routes_json(routes: Iterable[ModelRoute]) -> str:
    """The value of EGRESS_UPSTREAMS_ENV. It holds the keys."""
    return json.dumps(
        [{"port": r.port, "origin": r.origin, "key": r.key} for r in routes]
    )


def egress_container_name(run_label: str) -> str:
    """Deterministic DNS-safe sidecar container name for a run."""
    return f"bench-egress-{hashlib.sha256(run_label.encode('utf-8')).hexdigest()[:12]}"


def is_this_machine(host: str) -> bool:
    if host in ("localhost", _HOST_FROM_A_CONTAINER) or host.endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_loopback or address.is_unspecified


#: What an address on this computer is called wherever it is only said, not used.
OWN_COMPUTER = "own computer"


def public_address(url: str) -> str:
    """An address as it means something to somebody else. A server on this computer is
    on one port here and on another there, and that says nothing about it."""
    return OWN_COMPUTER if is_this_machine(urlsplit(url).hostname or "") else url


def model_upstream(base_url: str) -> str:
    """An address's origin (scheme://host[:port]) as the sidecar sees it.

    A server on this machine is ``localhost`` to the person who wrote the address
    down, and ``host.docker.internal`` to a container.
    """
    parts = urlsplit(base_url)
    host = parts.hostname or ""
    if is_this_machine(host):
        host = _HOST_FROM_A_CONTAINER
    elif ":" in host:
        host = f"[{host}]"
    port = f":{parts.port}" if parts.port else ""
    return f"{parts.scheme}://{host}{port}"


def through_the_sidecar(sidecar: str, address: str, port: int) -> str:
    """An address as the worker calls it: the sidecar's port, same path."""
    return f"http://{sidecar}:{port}{urlsplit(address).path.rstrip('/')}"


def worker_model_base_url(
    run_label: str, base_url: str, port: int = EGRESS_MODEL_PORT
) -> str:
    """The model's base URL as the worker calls it."""
    return through_the_sidecar(egress_container_name(run_label), base_url, port)
