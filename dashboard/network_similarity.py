"""Incremental, process-local work similarity for opt-in graph requests."""
import json
import math
import re
import threading
import time
import unicodedata
from collections import Counter


def description(row):
    if row.get("program") == "agentstack-selftest":
        return ""
    annot = row["annot"] if isinstance(row.get("annot"), dict) else {}
    parts = (annot.get(k) or row.get(k) or "" for k in ("role", "task"))
    return " ".join(str(p).strip()[:512] for p in parts).strip()


def vector(text):
    words = re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", text).casefold())
    counts = Counter(word[i:i+n] for word in words for n in (2, 3)
                     for i in range(len(word) - n + 1))
    weights = {k: 1 + math.log(v) for k, v in counts.items()}
    norm = math.hypot(*weights.values())
    return {k: v / norm for k, v in weights.items()}


def cosine(a, b):
    if len(a) > len(b):
        a, b = b, a
    return round(min(1., sum(v * b[k] for k, v in a.items() if k in b)), 5)


class Similarity:
    def __init__(self):
        self.lock = threading.Lock()
        self.peers = (0, ())
        self.text = {}
        self.vectors = {}
        self.result = {}
        self.cached = (None, None, None, {})

    def observe(self, snapshot):
        # Only use already projected public rows. Never initiate peer traffic.
        self.peers = (time.monotonic(), snapshot.get("agents", ()))

    def _peer_text(self):
        # Read one snapshot. A newer timestamp extends freshness but is not
        # part of the cache key. Presence counters and local rows are irrelevant.
        stamp, peers = self.peers
        if time.monotonic() - stamp >= 30:
            return {}
        return {r["qualified_name"]: value for r in peers
                if r.get("isLocal") is False and r.get("shareable") is True
                and r.get("running") and not r.get("stale") and r.get("qualified_name")
                and (value := description(r))}

    def project(self, nodes, peer_text=None):
        text = {r["name"]: value for r in nodes
                if r.get("running") and "@" not in r["name"] and (value := description(r))}
        text.update(self._peer_text() if peer_text is None else peer_text)
        with self.lock:
            if text == self.text and self.result:
                return self.result
            changed = {k for k, v in text.items() if self.text.get(k) != v}
            vectors = {k: vector(v) if k in changed else self.vectors[k] for k, v in text.items()}
            eligible = sorted(k for k, v in vectors.items() if v)
            pairs = [(a, b, s) for a, b, s in self.result.get("pairs", ())
                     if a in text and b in text and a not in changed and b not in changed]
            for a in changed:
                if not vectors[a]:
                    continue
                for b in eligible:
                    if a == b or (b in changed and b < a):
                        continue
                    score = cosine(vectors[a], vectors[b])
                    if score:
                        pairs.append((min(a, b), max(a, b), score))
            self.text, self.vectors = text, vectors
            self.result = {"eligible": eligible, "pairs": sorted(pairs), "version": str(time.time_ns())}
            return self.result

    def answer(self, body, name="", *, only=False):
        # Both representations share a projection of the display cache's bytes.
        prior, prior_peers, result, replies = self.cached
        peers = self._peer_text()
        graph = None
        if body is not prior or peers != prior_peers:
            graph = json.loads(body)
            result = self.project(graph.get("nodes", ()), peers)
            replies = {}
            self.cached = (body, peers, result, replies)
        if name:
            matches = [(b if a == name else a, s) for a, b, s in result["pairs"] if name in (a, b)]
            reply = {"name": name, "eligible": name in result["eligible"],
                     "matches": sorted(matches, key=lambda item: -item[1])[:5]}
            return json.dumps(reply, ensure_ascii=False).encode()
        if only not in replies:
            reply = {} if only else (graph if graph is not None else json.loads(body))
            reply["similarity"] = result
            replies[only] = json.dumps(reply, ensure_ascii=False, separators=(",", ":")).encode()
        return replies[only]


similarity = Similarity()
