"""Incremental, process-local work similarity for opt-in graph requests."""
import json
import math
import re
import threading
import time
import unicodedata
from collections import Counter


def description(row):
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
        self.cached = (None, None, None)

    def observe(self, snapshot):
        # Only use already projected public rows. Never initiate peer traffic.
        self.peers = (time.monotonic(), snapshot.get("agents", ()))

    def project(self, nodes):
        rows = {r["name"]: r for r in nodes if r.get("running") and "@" not in r["name"]}
        stamp, peers = self.peers
        if time.monotonic() - stamp < 30:
            for r in peers:
                if (r.get("isLocal") is False and r.get("shareable") is True
                        and r.get("running") and not r.get("stale") and r.get("qualified_name")):
                    rows[r["qualified_name"]] = r
        text = {name: value for name, row in rows.items() if (value := description(row))}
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

    def answer(self, body, name=""):
        # The existing display cache shares graph bytes. Keep at most one
        # projection, including serialization, across simultaneous viewers.
        prior, prior_peers, encoded = self.cached
        peers = self.peers
        if not name and body is prior and peers is prior_peers and (
                not peers[1] or time.monotonic() - peers[0] < 30):
            return encoded
        graph = json.loads(body)
        result = self.project(graph.get("nodes", ()))
        if name:
            matches = [(b if a == name else a, s) for a, b, s in result["pairs"] if name in (a, b)]
            reply = {"name": name, "eligible": name in result["eligible"],
                     "matches": sorted(matches, key=lambda item: -item[1])[:5]}
            return json.dumps(reply, ensure_ascii=False).encode()
        graph["similarity"] = result
        encoded = json.dumps(graph, ensure_ascii=False, separators=(",", ":")).encode()
        self.cached = (body, peers, encoded)
        return encoded


similarity = Similarity()
