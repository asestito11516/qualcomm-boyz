"""Small static-membership Raft journal for the lab cluster.

Votes, terms, log entries and commit index are durable before replying. Only
majority-committed commands reach the application. No clock-based leader lease
is used: every write and consistent read requires a fresh quorum round.
"""
from concurrent.futures import ThreadPoolExecutor
import copy
import hashlib
import json
import random
import sqlite3
import threading
import time
import urllib.request
from pathlib import Path

from .protocol import decode, station_endpoints

MAX_RPC_BYTES = 8 * 1024 * 1024


class Unavailable(OSError):
    pass


def rpc(url, body=None, timeout=0.5):
    raw = None if body is None else json.dumps(body, allow_nan=False).encode()
    if raw is not None and len(raw) > MAX_RPC_BYTES:
        raise ValueError("cluster RPC too large; archive completed runs before continuing")
    req = urllib.request.Request(url, data=raw, headers={"Content-Type": "application/json"})
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=timeout) as response:
        data = response.read(MAX_RPC_BYTES + 1)
    if len(data) > MAX_RPC_BYTES:
        raise ValueError("cluster response too large")
    return decode(data)


class Journal:
    def __init__(self, node_id, members, database, apply, cluster_name="teststation",
                 election_timeout=(1.2, 2.0), request_timeout=0.35, stable_peer_identity=False):
        self.members = station_endpoints(members)
        if node_id not in self.members or len(self.members) < 3:
            raise ValueError("a distributed cluster requires at least three configured peers")
        self.node_id = node_id
        self.cluster_id = hashlib.sha256(json.dumps(
            [cluster_name, sorted(self.members) if stable_peer_identity else self.members], sort_keys=True).encode()).hexdigest()
        self.majority = len(self.members) // 2 + 1
        self.apply = apply
        self.election_timeout, self.request_timeout = election_timeout, request_timeout
        self.lock, self.proposal_lock = threading.RLock(), threading.Lock()
        self.stop = threading.Event()
        Path(database).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(database, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("CREATE TABLE IF NOT EXISTS journal (id INTEGER PRIMARY KEY CHECK(id=1), body TEXT NOT NULL)")
        row = self.db.execute("SELECT body FROM journal WHERE id=1").fetchone()
        saved = json.loads(row[0]) if row else {}
        if saved and (saved["node_id"] != node_id or saved["cluster_id"] != self.cluster_id):
            self.db.close()
            raise ValueError("database belongs to a different peer or cluster configuration")
        self.term, self.vote = saved.get("term", 0), saved.get("vote")
        self.log, self.commit = saved.get("log", []), saved.get("commit", 0)
        self.applied, self.leader, self.mode = 0, None, "follower"
        self.next_index, self.match_index, self.live = {}, {}, {node_id}
        self.last_probe = 0
        self._reset_deadline()
        self._apply()
        self._save()

    def _reset_deadline(self):
        self.deadline = time.monotonic() + random.uniform(*self.election_timeout)

    def _save(self):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO journal VALUES (1,?)", (json.dumps({
                "node_id": self.node_id, "cluster_id": self.cluster_id, "term": self.term,
                "vote": self.vote, "log": self.log, "commit": self.commit}),))

    def _apply(self):
        while self.applied < self.commit:
            self.apply(copy.deepcopy(self.log[self.applied]["command"]))
            self.applied += 1

    def _follow(self, term, leader=None):
        changed = term > self.term
        if changed:
            self.term, self.vote = term, None
        self.mode, self.leader = "follower", leader
        self._reset_deadline()
        if changed:
            self._save()

    def _term_at(self, index):
        return self.log[index - 1]["term"] if index else 0

    def _identity(self, message):
        if message.get("cluster_id") != self.cluster_id or message.get("sender") not in self.members:
            raise ValueError("unknown cluster or peer")
        if type(message.get("term")) is not int or message["term"] < 0:
            raise ValueError("invalid term")

    def vote_for(self, message):
        with self.lock:
            self._identity(message)
            if message["term"] > self.term:
                self._follow(message["term"])
            last = (self._term_at(len(self.log)), len(self.log))
            candidate = (message["last_term"], message["last_index"])
            granted = (message["term"] == self.term and candidate >= last
                       and self.vote in (None, message["sender"]))
            if granted:
                self.vote = message["sender"]
                self._reset_deadline()
                self._save()
            return {"term": self.term, "granted": granted}

    def append(self, message):
        with self.lock:
            self._identity(message)
            if message["term"] < self.term:
                return {"term": self.term, "ok": False}
            self._follow(message["term"], message["sender"])
            prev = message["prev_index"]
            if not 0 <= prev <= len(self.log) or self._term_at(prev) != message["prev_term"]:
                return {"term": self.term, "ok": False}
            entries = message["entries"]
            changed = False
            for offset, entry in enumerate(entries):
                index = prev + offset
                if index < len(self.log) and self.log[index] != entry:
                    if index < self.commit:
                        raise ValueError("cannot overwrite committed log")
                    self.log = self.log[:index]
                    changed = True
                if index == len(self.log):
                    self.log.append(entry)
                    changed = True
            commit = max(self.commit, min(message["commit"], prev + len(entries)))
            changed = changed or commit != self.commit
            self.commit = commit
            # Empty, unchanged heartbeats need no SQLite fsync. Actual term,
            # vote, log and commit changes are still durable before the ACK.
            if changed:
                self._save()
            self._apply()
            return {"term": self.term, "ok": True, "index": prev + len(entries)}

    def call(self, peer, path, message=None, timeout=None):
        error = None
        urls = self.members[peer]
        for url in urls:
            try:
                return rpc(url + path, message, (timeout or self.request_timeout) / len(urls))
            except (OSError, ValueError) as exc:
                error = exc
        raise Unavailable(str(error))

    def _broadcast(self, function, peers=None):
        peers = [peer for peer in (self.members if peers is None else peers) if peer != self.node_id]
        with ThreadPoolExecutor(max_workers=len(peers)) as pool:
            return list(pool.map(function, peers))

    def elect(self):
        with self.proposal_lock:
            with self.lock:
                if self.mode == "leader" or time.monotonic() < self.deadline:
                    return
                self.term += 1
                term = self.term
                self.mode, self.vote, self.leader = "candidate", self.node_id, None
                self._reset_deadline()
                self._save()
                message = {"cluster_id": self.cluster_id, "sender": self.node_id, "term": term,
                           "last_index": len(self.log), "last_term": self._term_at(len(self.log))}
            def ask(peer):
                try:
                    reply = self.call(peer, "/raft/vote", message)
                    with self.lock:
                        if reply["term"] > self.term:
                            self._follow(reply["term"])
                    return reply.get("granted") is True and reply["term"] == term
                except (OSError, ValueError):
                    return False
            votes = 1 + sum(self._broadcast(ask))
            with self.lock:
                if self.term != term or self.mode != "candidate" or votes < self.majority:
                    return
                self.mode, self.leader = "leader", self.node_id
                self.next_index = {p: len(self.log) for p in self.members if p != self.node_id}
                self.match_index = {}
                # Current-term entry commits any inherited entries before serving clients.
                self.log.append({"term": term, "command": {"op": "noop"}})
                self._save()
            self._replicate()

    def _replicate(self):
        with self.lock:
            if self.mode != "leader":
                raise Unavailable("leader election in progress")
            term = self.term
            # Do not put a known dead peer's socket timeout on every read/write.
            # Probe it periodically so restarts still catch up automatically.
            if len(self.live) < self.majority or time.monotonic() - self.last_probe > 1:
                peers = list(self.members)
                self.last_probe = time.monotonic()
            else:
                peers = list(self.live)
        def send(peer):
            # Conflict backtracking is bounded by the local log, never by wall-clock assumptions.
            while True:
                with self.lock:
                    if self.mode != "leader" or self.term != term:
                        return None
                    prev = self.next_index.get(peer, len(self.log))
                    message = {"cluster_id": self.cluster_id, "sender": self.node_id, "term": term,
                               "prev_index": prev, "prev_term": self._term_at(prev),
                               "entries": copy.deepcopy(self.log[prev:]), "commit": self.commit}
                try:
                    reply = self.call(peer, "/raft/append", message)
                except (OSError, ValueError):
                    return None
                with self.lock:
                    if reply["term"] > self.term:
                        self._follow(reply["term"])
                    if self.term != term or self.mode != "leader":
                        return None
                    if reply.get("ok"):
                        self.next_index[peer] = max(self.next_index.get(peer, 0), reply["index"])
                        self.match_index[peer] = max(self.match_index.get(peer, 0), reply["index"])
                        return peer
                    if prev == 0:
                        return None
                    self.next_index[peer] = prev - 1
        reached = {p for p in self._broadcast(send, peers) if p is not None} | {self.node_id}
        with self.lock:
            self.live = reached
            if self.term != term or self.mode != "leader" or len(reached) < self.majority:
                raise Unavailable("no majority available; no work acknowledged or dispatched")
            matches = [len(self.log)] + [self.match_index.get(p, 0) for p in self.members if p != self.node_id]
            index = sorted(matches, reverse=True)[self.majority - 1]
            if index > self.commit and self._term_at(index) == term:
                self.commit = index
                self._save()
                self._apply()

    def propose(self, command):
        with self.proposal_lock:
            with self.lock:
                if self.mode != "leader":
                    raise Unavailable("send request to a live peer after election")
                term = self.term
                self.log.append({"term": term, "command": copy.deepcopy(command)})
                index = len(self.log)
                self._save()
            self._replicate()
            with self.lock:
                if self.term != term or self.commit < index:
                    raise Unavailable("command was not committed; retry with the same ID")
            return index

    def barrier(self):
        with self.proposal_lock:
            self._replicate()
            with self.lock:
                if not self.commit or self._term_at(self.commit) != self.term:
                    raise Unavailable("new leader is catching up")

    def work(self):
        while not self.stop.is_set():
            try:
                with self.lock:
                    leader = self.mode == "leader"
                if leader:
                    # Heartbeats must not queue behind client proposals or worker verification.
                    self._replicate()
                else:
                    self.elect()
            except (OSError, ValueError):
                pass
            self.stop.wait(0.12)

    def close(self):
        self.stop.set()
        with self.lock:
            self.db.close()
