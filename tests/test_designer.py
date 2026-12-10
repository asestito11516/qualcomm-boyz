"""Tests for the cluster designer's link to the station configuration
(SCRUM-53): designer.py, the /api/designer address, and nodes picking up
the station limits the designer saved into cluster.json.
"""

import json
import shutil
from pathlib import Path

import pytest

from teststation.cluster.contract import ROLES
from teststation.designer import LayoutError, cluster_from_layout, load_state, save_layout
from teststation.server import create_app

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def config(tmp_path):
    shutil.copytree(ROOT / "config", tmp_path / "config")
    # Start without a saved layout, whatever the repository's config holds.
    (tmp_path / "config" / "designer.json").unlink(missing_ok=True)
    # A "bind" the designer does not edit, which saving must keep.
    path = tmp_path / "config" / "cluster.json"
    cluster = json.loads(path.read_text())
    cluster["executor"]["bind"] = "0.0.0.0"
    path.write_text(json.dumps(cluster))
    return tmp_path / "config"


@pytest.fixture
def client(config, tmp_path):
    (tmp_path / "presets").mkdir()
    (tmp_path / "runs").mkdir()
    return create_app(tmp_path / "presets", tmp_path / "runs", config).test_client()


def node(node_id, role=None, host="127.0.0.1", port="8711", limits="", kind="builtin"):
    impl = {"kind": kind, "role": role} if kind == "builtin" else {"kind": kind}
    return {"id": node_id, "name": node_id.title(), "type": "custom", "host": host, "port": port,
            "limits": limits, "impl": impl, "inputs": [{"id": f"in-{node_id}", "name": "in"}]}


def layout(**changes):
    """The four roles on ports 9001-9004, plus one custom node; `changes`
    replaces a role's node fields."""
    nodes = [node(role, role, **{"port": str(9001 + i), **changes.get(role, {})}) for i, role in enumerate(ROLES)]
    nodes.append(node("probe", kind="none", host="", port=""))
    edges = [{"id": "e1", "from": "executor", "to": "probe", "toPort": "in-probe", "label": ""}]
    return {"nodes": nodes, "edges": edges}


def test_cluster_from_layout_maps_roles_and_keeps_extra_keys():
    current = {"executor": {"host": "old", "port": 1, "bind": "0.0.0.0"}}
    cluster = cluster_from_layout(layout(executor={"limits": "station_2.json"}), ROOT / "config" / "stations", current)
    assert list(cluster) == list(ROLES)
    assert cluster["executor"] == {"host": "127.0.0.1", "port": 9001, "bind": "0.0.0.0",
                                   "limits": "stations/station_2.json"}
    assert cluster["monitor"] == {"host": "127.0.0.1", "port": 9002}


@pytest.mark.parametrize("changes, expected", [
    ({"monitor": {"kind": "none"}}, "no node runs the monitor role"),
    ({"triage": {"port": "99999"}}, "port must be a number from 1 to 65535"),
    ({"triage": {"host": "http://x"}}, "host must be a host name or IP address"),
    ({"triage": {"port": "9001"}}, "share 127.0.0.1:9001"),
    ({"executor": {"limits": "../cluster.json"}}, "is not a station limits file name"),
    ({"executor": {"limits": "station_9.json"}}, "station limits station_9.json cannot be used"),
])
def test_cluster_from_layout_refuses_bad_layouts(changes, expected):
    with pytest.raises(LayoutError) as error:
        cluster_from_layout(layout(**changes), ROOT / "config" / "stations")
    assert any(expected in p for p in error.value.problems), error.value.problems


def test_two_nodes_with_one_role_are_refused():
    bad = layout()
    bad["nodes"].append(node("again", "triage", port="9100"))
    with pytest.raises(LayoutError, match="2 nodes run the triage role"):
        cluster_from_layout(bad, ROOT / "config" / "stations")


def test_wires_must_join_nodes_of_the_layout():
    bad = layout()
    bad["edges"].append({"id": "e2", "from": "executor", "to": "ghost"})
    with pytest.raises(LayoutError, match="does not join two nodes"):
        cluster_from_layout(bad, ROOT / "config" / "stations")


def test_save_writes_both_files(config):
    state = save_layout(config, layout(executor={"limits": "station_1.json"}))
    saved = json.loads((config / "designer.json").read_text())
    assert [n["id"] for n in saved["nodes"]][-1] == "probe"
    cluster = json.loads((config / "cluster.json").read_text())
    assert cluster["executor"]["limits"] == "stations/station_1.json"
    assert cluster["executor"]["bind"] == "0.0.0.0"
    assert state == load_state(config)


def test_refused_save_changes_nothing(config):
    before = (config / "cluster.json").read_text()
    with pytest.raises(LayoutError):
        save_layout(config, layout(monitor={"kind": "none"}))
    assert (config / "cluster.json").read_text() == before
    assert not (config / "designer.json").exists()


# The /api/designer address


def test_get_opens_with_cluster_json_and_no_layout(client):
    state = client.get("/api/designer").get_json()
    assert state["layout"] is None
    assert state["cluster"]["executor"]["port"] == 8711
    assert state["version"]


def test_put_saves_and_returns_new_version(client, config):
    version = client.get("/api/designer").get_json()["version"]
    response = client.put("/api/designer", json={"layout": layout(), "version": version})
    assert response.status_code == 200
    state = response.get_json()
    assert state["version"] != version
    assert state["cluster"]["triage"]["port"] == 9003
    assert json.loads((config / "cluster.json").read_text())["triage"]["port"] == 9003


def test_put_refuses_invalid_layout_with_problems(client):
    version = client.get("/api/designer").get_json()["version"]
    response = client.put("/api/designer", json={"layout": layout(monitor={"kind": "none"}), "version": version})
    assert response.status_code == 422
    assert "no node runs the monitor role" in response.get_json()["problems"]


def test_put_refuses_a_stale_version(client, config):
    version = client.get("/api/designer").get_json()["version"]
    # Someone edits cluster.json by hand after the page loaded it.
    (config / "cluster.json").write_text((config / "cluster.json").read_text() + "\n")
    response = client.put("/api/designer", json={"layout": layout(), "version": version})
    assert response.status_code == 409
    assert not (config / "designer.json").exists()


def test_put_refuses_a_body_that_is_not_a_layout(client):
    version = client.get("/api/designer").get_json()["version"]
    assert client.put("/api/designer", json={"layout": [], "version": version}).status_code == 422
    assert client.put("/api/designer", data="nope", content_type="application/json").status_code == 400


# Nodes run under the limits the designer saved


def test_node_reads_limits_from_cluster_json(config, tmp_path, monkeypatch):
    from teststation.cluster import node as node_module

    save_layout(config, layout(executor={"limits": "station_3.json"}))
    seen = {}

    class Stop(Exception):
        pass

    def fake_node(role, database, peers, limits=None, **kwargs):
        seen["limits"] = limits
        raise Stop

    monkeypatch.setattr(node_module, "Node", fake_node)
    with pytest.raises(Stop):
        node_module.main(["--role", "executor", "--config", str(config / "cluster.json"),
                          "--data-dir", str(tmp_path / "nodes")])
    assert seen["limits"].station_id == "station-3"
