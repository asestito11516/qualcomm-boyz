"""The cluster designer's link to the station configuration (SCRUM-53).

The designer page lays the cluster out as nodes and wires. Saving it
writes two files in the config folder:

    designer.json   the whole layout (positions, wires, notes, custom
                    nodes), so the page opens where it was left
    cluster.json    the address of each of the four built-in roles, and
                    the station limits file the role runs under; this is
                    the file the nodes, the health check and the server
                    actually read

Only nodes whose implementation is a built-in role reach cluster.json.
Every role must appear exactly once, with a host and port of its own.
Custom nodes and the wiring are kept in designer.json only: the nodes
still pass a run along the fixed executor -> monitor -> triage ->
reasoner_reporter pipeline.

Anything already in a cluster.json entry that the designer does not edit
(e.g. "bind") is kept as it was.
"""

import hashlib
import json
import os
import re
from pathlib import Path

from .cluster.contract import ROLES
from .safety import LimitsConfigError, load_limits

LAYOUT_FILE = "designer.json"
CLUSTER_FILE = "cluster.json"
STATIONS_DIR = "stations"

# A host name or IPv4 address; no scheme, path or spaces.
_HOST = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")
# A station limits file name inside config/stations/.
_LIMITS_FILE = re.compile(r"^[A-Za-z0-9_.-]+\.json$")


class LayoutError(ValueError):
    """The layout cannot be saved; `problems` says why, one line each."""

    def __init__(self, problems):
        super().__init__("; ".join(problems))
        self.problems = problems


#####################################################
# Reads a JSON file, or None if it is not there.
#
#####################################################
def _read_json(path):
    path = Path(path)
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


#####################################################
# Writes JSON through a temporary file, so a reader never sees half a file.
#
#####################################################
def _write_json(path, data):
    path = Path(path)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)


#####################################################
# A fingerprint of the saved files, so a save based on an older copy
# (another tab, or a hand edit of cluster.json) is refused instead of
# silently overwriting it.
#
# In:  config_dir - the folder holding cluster.json and designer.json
# Out: a short hex string
#
#####################################################
def version(config_dir):
    digest = hashlib.sha256()
    for name in (CLUSTER_FILE, LAYOUT_FILE):
        path = Path(config_dir) / name
        digest.update(path.read_bytes() if path.is_file() else b"-")
        digest.update(b"\0")
    return digest.hexdigest()[:16]


#####################################################
# What the designer page needs to open.
#
# In:  config_dir - the folder holding cluster.json, designer.json and
#                   stations/
# Out: {"layout": the saved layout or None, "cluster": cluster.json as a
#      dict, "version": see version()}
#
#####################################################
def load_state(config_dir):
    config_dir = Path(config_dir)
    return {
        "layout": _read_json(config_dir / LAYOUT_FILE),
        "cluster": _read_json(config_dir / CLUSTER_FILE) or {},
        "version": version(config_dir),
    }


#####################################################
# Checks the layout's shape: the parts the server relies on.
#
#####################################################
def _check_shape(layout):
    if not isinstance(layout, dict) or not isinstance(layout.get("nodes"), list) \
            or not isinstance(layout.get("edges"), list):
        raise LayoutError(["send {\"layout\": {\"nodes\": [...], \"edges\": [...]}}"])
    problems = []
    ids = set()
    for i, node in enumerate(layout["nodes"]):
        if not isinstance(node, dict) or not isinstance(node.get("id"), str) or not node["id"]:
            problems.append(f"node {i + 1} has no id")
            continue
        if node["id"] in ids:
            problems.append(f"two nodes share the id {node['id']}")
        ids.add(node["id"])
        if not isinstance(node.get("impl"), dict):
            problems.append(f"node {node['id']} has no implementation")
    for i, edge in enumerate(layout["edges"]):
        if not isinstance(edge, dict) or edge.get("from") not in ids or edge.get("to") not in ids:
            problems.append(f"wire {i + 1} does not join two nodes of this layout")
    if problems:
        raise LayoutError(problems)


#####################################################
# Works out cluster.json from a layout.
#
# In:  layout       - {"nodes": [...], "edges": [...]} as the page sends it
#      stations_dir - the folder of station_N.json limits files
#      current      - the cluster.json there now (a dict), whose extra keys
#                     such as "bind" are kept
# Out: the new cluster.json as a dict, roles in pipeline order; raises
#      LayoutError listing every problem if it cannot be saved
#
#####################################################
def cluster_from_layout(layout, stations_dir, current=None):
    _check_shape(layout)
    current = current or {}
    problems = []
    by_role = {}
    for node in layout["nodes"]:
        impl = node["impl"]
        if impl.get("kind") != "builtin" or not impl.get("role"):
            continue
        role = impl["role"]
        if role not in ROLES:
            problems.append(f"{node.get('name') or node['id']}: unknown role {role}")
            continue
        by_role.setdefault(role, []).append(node)

    cluster = {}
    addresses = {}
    for role in ROLES:
        nodes = by_role.get(role, [])
        if not nodes:
            problems.append(f"no node runs the {role} role")
            continue
        if len(nodes) > 1:
            problems.append(f"{len(nodes)} nodes run the {role} role; it needs exactly one")
            continue
        node = nodes[0]
        name = node.get("name") or node["id"]
        host = str(node.get("host") or "").strip()
        port = str(node.get("port") or "").strip()
        if not _HOST.match(host):
            problems.append(f"{name}: host must be a host name or IP address")
        if not port.isdigit() or not 1 <= int(port) <= 65535:
            problems.append(f"{name}: port must be a number from 1 to 65535")
        else:
            key = f"{host}:{int(port)}"
            if key in addresses:
                problems.append(f"{name} and {addresses[key]} share {key}")
            addresses[key] = name

        # Keep what the designer does not edit, e.g. "bind".
        entry = {k: v for k, v in (current.get(role) or {}).items() if k not in ("host", "port", "limits")}
        entry = {"host": host, "port": int(port) if port.isdigit() else port, **entry}

        limits = node.get("limits") or ""
        if limits:
            if not isinstance(limits, str) or not _LIMITS_FILE.match(limits):
                problems.append(f"{name}: {limits!r} is not a station limits file name")
            else:
                try:
                    load_limits(Path(stations_dir) / limits)
                except LimitsConfigError as e:
                    problems.append(f"{name}: station limits {limits} cannot be used: {e}")
                else:
                    entry["limits"] = f"{STATIONS_DIR}/{limits}"
        cluster[role] = entry

    if problems:
        raise LayoutError(problems)
    return cluster


#####################################################
# Saves a layout: designer.json, and cluster.json worked out from it.
#
# In:  config_dir - the folder holding cluster.json, designer.json and
#                   stations/
#      layout     - the layout from the page
# Out: the new state, as load_state() returns it; raises LayoutError if
#      the layout cannot be saved, in which case neither file changes
#
#####################################################
def save_layout(config_dir, layout):
    config_dir = Path(config_dir)
    current = _read_json(config_dir / CLUSTER_FILE) or {}
    cluster = cluster_from_layout(layout, config_dir / STATIONS_DIR, current)
    saved = {"nodes": layout["nodes"], "edges": layout["edges"]}
    config_dir.mkdir(parents=True, exist_ok=True)
    _write_json(config_dir / LAYOUT_FILE, saved)
    _write_json(config_dir / CLUSTER_FILE, cluster)
    return load_state(config_dir)
