#!/usr/bin/env python3
"""Replay all commits of a source git repo into the CURRENT repo via fast-import.

Usage: (cd <target repo> && python3 replay.py <source-git-dir>)
Preserves file modes/contents, messages, author/committer identity+dates,
linear topology. Works across object hash algorithms because fast-import
re-hashes objects into the destination format.
"""
import subprocess
import sys

src = sys.argv[1]


def git(*args, binary=False):
    r = subprocess.run(["git", "-C", src, *args], capture_output=True, check=True)
    return r.stdout if binary else r.stdout.decode("utf-8", "replace")


commits = git("rev-list", "--topo-order", "--reverse", "--all").split()
if len(commits) != len(set(commits)):
    sys.exit("non-linear/duplicate commits not supported")

proc = subprocess.Popen(["git", "fast-import", "--quiet", "--done"], stdin=subprocess.PIPE)


def w(b: bytes):
    proc.stdin.write(b)


def quote_path(p: bytes) -> bytes:
    if b"\n" in p or p.startswith(b'"') or b"\"" in p:
        out = bytearray(b'"')
        for ch in p:
            if ch in (b'"'[0], b"\\"[0], b"\n"[0]):
                out += b"\\" + bytes([ch if ch != 10 else ord("n")])
            else:
                out += bytes([ch])
        return bytes(out) + b'"'
    return p


blob_cache: dict[str, bytes] = {}
mark_of_blob: dict[str, int] = {}
mark_of_commit: dict[str, int] = {}
mark = 0

for c in commits:
    an, ae, at, cn, ce, ct, parents = git(
        "show", "-s", "--format=%an%x00%ae%x00%at%x00%cn%x00%ce%x00%ct%x00%P", c
    ).split("\x00")
    parents = parents.split()
    tree = git("rev-parse", c + "^{tree}").strip()
    entries = git("ls-tree", "-r", "-z", tree, binary=True).split(b"\x00")

    parsed = []
    for e in entries:
        if not e:
            continue
        head, path = e.split(b"\t", 1)
        mode, typ, sha = head.split(b" ", 2)
        if typ != b"blob":
            print("skip", typ.decode(), path, file=sys.stderr)
            continue
        parsed.append((mode, sha.decode(), path))

    # batch-fetch any unseen blob contents
    need = [sha for _, sha, _ in parsed if sha not in blob_cache]
    if need:
        r = subprocess.run(
            ["git", "-C", src, "cat-file", "--batch"],
            input=("\n".join(need) + "\n").encode(),
            capture_output=True, check=True,
        )
        out = r.stdout
        pos = 0
        for sha in need:
            nl = out.index(b"\n", pos)
            hdr = out[pos:nl].split(b" ")
            if len(hdr) < 3 or hdr[1] != b"blob":
                sys.exit(f"cat-file batch parse failure at {pos}")
            size = int(hdr[2])
            data = out[nl + 1: nl + 1 + size]
            blob_cache[sha] = data
            pos = nl + 1 + size + 1

    # 1) top-level blob commands for new files
    for _, sha, _ in parsed:
        if sha not in mark_of_blob:
            mark += 1
            mark_of_blob[sha] = mark
            data = blob_cache[sha]
            w(b"blob\nmark :" + str(mark).encode() + b"\ndata " + str(len(data)).encode() + b"\n")
            w(data + b"\n")

    # 2) commit command: author, committer, from, message data, then M lines
    mark += 1
    commit_mark = mark
    w(b"commit refs/heads/main\n")
    w(f"mark :{commit_mark}\n".encode())
    w(f"author {an} <{ae}> {at} +0800\n".encode())
    w(f"committer {cn} <{ce}> {ct} +0800\n".encode())
    msg = git("show", "-s", "--format=%B", c, binary=True).rstrip(b"\n")
    w(b"data " + str(len(msg)).encode() + b"\n" + msg + b"\n")
    if parents and parents[0] in mark_of_commit:
        w(f"from :{mark_of_commit[parents[0]]}\n".encode())
    for mode, sha, path in parsed:
        w(b"M " + mode + b" :" + str(mark_of_blob[sha]).encode() + b" " + quote_path(path) + b"\n")
    mark_of_commit[c] = commit_mark

w(b"done\n")
proc.stdin.close()
rc = proc.wait()
print("fast-import rc:", rc, "commits replayed:", len(commits))
sys.exit(rc)
