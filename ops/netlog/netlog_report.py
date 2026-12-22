#!/usr/bin/env python3
# Passive Monitor — Copyright (c) 2026 SirTophamMatt. All rights reserved.
"""netlog — what went into and out of this server.

Reads the two logs written by the netlog services (ops/netlog/install.sh):

  connections.log  ``conntrack -E -e NEW,DESTROY -o timestamp``: every
                   connection the kernel tracks, the host's AND every Docker
                   container's, with the bytes sent each way once it closes.
  dns.log          ``tcpdump -tt`` of DNS traffic, so each address in the
                   connection log can be named by the lookup that returned it.

and reports on a window (default: the last 24 hours):

  * OUTBOUND: every address this server connected to, named by DNS, with
    connections and bytes sent/received. Anything not on the expected list
    (expected.conf beside this script + /etc/netlog/expected.local.conf) is
    flagged, and so is a large upload even to an expected destination.
  * INBOUND: connections per local port, answered vs never answered. The
    internet's constant port scanning is summarised, not listed.
  * DNS lookups of names that are not on the expected list.
  * Whether the logs were being written at all. A silent log is reported:
    silence is a finding, never a quiet day.

What it cannot see: the CONTENT of encrypted connections (nearly all of them),
and which of several names sharing one address (a CDN) a connection was for.
That is why every unexpected name LOOKED UP is listed too.

Standard library only, Python 3.10+ (the host's own python3). This is not part
of the app or its Docker image.

    sudo netlog                       report on the last 24 hours
    sudo netlog --hours 2             the last 2 hours
    sudo netlog --since "2026-12-21 18:00" --until "2026-12-21 20:00"
    sudo netlog --show 45.9.20.1      every connection + lookup for an address
    sudo netlog --show github.com     ... or for a name (substring match)
"""
from __future__ import annotations

import argparse
import gzip
import ipaddress
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache
from itertools import islice

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover - 3.9+ always has it
    ZoneInfo = None

HERE = os.path.dirname(os.path.abspath(__file__))

LOG_DIR = "/var/log/netlog"
CONN_LOG = "connections.log"
DNS_LOG = "dns.log"
REPORT_DIR = "reports"
CONF_FILE = "/etc/netlog/netlog.conf"
SHIPPED_EXPECTED = os.path.join(HERE, "expected.conf")
LOCAL_EXPECTED = "/etc/netlog/expected.local.conf"
RESOLV_FILES = ("/etc/resolv.conf", "/run/systemd/resolve/resolv.conf")
SERVICES = ("netlog-conntrack.service", "netlog-dns.service")

# Names come from lookups up to this long BEFORE the window too: a program may
# connect to an address it looked up (and cached) earlier.
DNS_LEAD_HOURS = 24
# A log with no line for this long is reported. The dashboard's collectors
# connect out every few minutes, so an hour of nothing means logging stopped.
SILENCE_MINUTES = 60
# Bytes sent to ONE destination in the window that are worth a look even when
# the destination is expected: an allowed host can still carry data out.
SENT_ALERT_MB = 100
# A connection still open this long after it started was answered: a SYN
# nobody answers is closed by the kernel after 120 s.
LONG_OPEN_SECONDS = 300
REPORT_KEEP_DAYS = 90
RDNS_LIMIT = 25
RDNS_TIMEOUT = 3
SHOW_LIMIT = 500
FINDINGS_IN_ALERT = 10

# --------------------------------------------------------------------------
# Small helpers


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


@lru_cache(maxsize=65536)
def _ip(text):
    try:
        return ipaddress.ip_address(text)
    except ValueError:
        return None


def is_public(text):
    """A real internet address (not private, Docker, loopback, link-local, …)."""
    a = _ip(text)
    return bool(a) and a.is_global and not a.is_multicast


def fmt_bytes(n):
    if n is None:
        return "?"
    n = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{int(n)} B" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"  # pragma: no cover


def fmt_time(ts, tz, fmt="%d %b %H:%M"):
    if ts is None:
        return "-"
    return datetime.fromtimestamp(ts, tz).strftime(fmt)


def get_tz(name):
    if name and ZoneInfo is not None:
        try:
            return ZoneInfo(name)
        except Exception:  # noqa: BLE001 - unknown zone: fall back to local
            pass
    return datetime.now().astimezone().tzinfo


def plural(n, word, many=None):
    return f"{n:,} {word if n == 1 else (many or word + 's')}"


def _table(headers, rows, right=()):
    """Plain-text table; columns in `right` are right-aligned."""
    rows = [[str(c) for c in r] for r in rows]
    widths = [max([len(h)] + [len(r[i]) for r in rows]) for i, h in enumerate(headers)]

    def line(cells):
        out = []
        for i, c in enumerate(cells):
            out.append(c.rjust(widths[i]) if i in right else c.ljust(widths[i]))
        return "  " + "  ".join(out).rstrip()

    return [line(headers), line(["-" * w for w in widths])] + [line(r) for r in rows]


# --------------------------------------------------------------------------
# Settings


def read_conf(path=None):
    """KEY=VALUE lines of /etc/netlog/netlog.conf (quotes optional)."""
    out = {}
    try:
        with open(path or CONF_FILE, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return out
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        out[key.strip()] = value
    return out


def setting(conf, key, default=""):
    """An environment variable wins over netlog.conf, which wins over the default."""
    return os.environ.get(key) or conf.get(key) or default


def app_settings(path):
    """The dashboard's webhook and SMTP server, from its config.json. Only
    those: the file also holds passwords, which are never read here."""
    if not path:
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            cfg = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(cfg, dict):
        return None
    notify = cfg.get("notify") if isinstance(cfg.get("notify"), dict) else {}
    smtp = cfg.get("smtp") if isinstance(cfg.get("smtp"), dict) else {}
    return {
        "webhook_url": str(notify.get("webhook_url") or "").strip(),
        "webhook_format": str(notify.get("webhook_format") or "auto"),
        "smtp_host": str(smtp.get("host") or "").strip(),
    }


def nameservers(path):
    out = []
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) >= 2 and parts[0] == "nameserver" and _ip(parts[1]):
                    out.append(parts[1])
    except OSError:
        pass
    return out


# --------------------------------------------------------------------------
# The expected list

_NAME_RE = re.compile(r"^[a-z0-9_-]+(\.[a-z0-9_-]+)+$")


@dataclass
class Expected:
    names: list = field(default_factory=list)   # (suffix, note)
    nets: list = field(default_factory=list)    # (network, note)
    ports: dict = field(default_factory=dict)   # inbound port -> note
    problems: list = field(default_factory=list)

    def add_name(self, name, note):
        name = (name or "").strip().lower().rstrip(".")
        if name.startswith("*."):
            name = name[2:]
        if not _NAME_RE.match(name):
            return False
        self.names.append((name, note or name))
        return True

    def add_net(self, text, note):
        try:
            net = ipaddress.ip_network(text, strict=False)
        except ValueError:
            return False
        self.nets.append((net, note or str(net)))
        return True

    def name_note(self, name):
        """Why `name` is expected (the most specific entry), else None."""
        name = (name or "").lower().rstrip(".")
        best = None
        for suffix, note in self.names:
            if name == suffix or name.endswith("." + suffix):
                if best is None or len(suffix) > len(best[0]):
                    best = (suffix, note)
        return best[1] if best else None

    def addr_note(self, addr):
        a = _ip(addr)
        if a is None:
            return None
        for net, note in self.nets:
            if a.version == net.version and a in net:
                return note
        return None


def load_expected(paths):
    """Parse expected-list files. Format, one entry per line (# comments):

        emergency.vic.gov.au   VicEmergency feed     a name, and all names under it
        203.0.113.0/24         backup server         an address or network
        port 443               Caddy (the website)   an inbound port meant to be open

    A bare top-level word ("com") is refused: it would expect half the internet."""
    exp = Expected()
    for path in paths:
        try:
            with open(path, encoding="utf-8") as fh:
                lines = fh.read().splitlines()
        except FileNotFoundError:
            continue
        except OSError as e:
            exp.problems.append(f"{path}: {e}")
            continue
        for n, raw in enumerate(lines, 1):
            line = raw.split("#", 1)[0].strip()
            if not line:
                continue
            head, *rest = line.split()
            if head.lower() == "port":
                port = _int(rest[0].split("/")[0]) if rest else None
                if port is None or not 0 < port < 65536:
                    exp.problems.append(f"{path}:{n}: needs a port number: {line}")
                    continue
                exp.ports[port] = " ".join(rest[1:]) or f"port {port}"
                continue
            note = " ".join(rest)
            if exp.add_net(head, note) or exp.add_name(head, note):
                continue
            exp.problems.append(f"{path}:{n}: not understood (or too broad): {head}")
    return exp


def add_runtime_expected(exp, app=None, own_webhook=""):
    """Entries that come from this machine's settings, not from a file: its DNS
    resolvers, and the dashboard's webhook + SMTP server (so the expected list
    follows the Settings page instead of naming every chat service there is)."""
    for path in RESOLV_FILES:
        for ns in nameservers(path):
            exp.add_net(ns, f"DNS resolver ({path})")
    if app:
        host = urllib.parse.urlsplit(app.get("webhook_url") or "").hostname
        if host:
            exp.add_name(host, "notification webhook (dashboard Settings)")
        if app.get("smtp_host"):
            exp.add_name(app["smtp_host"], "email server (dashboard Settings)")
    host = urllib.parse.urlsplit(own_webhook or "").hostname
    if host:
        exp.add_name(host, "netlog alert webhook")
    return exp


# --------------------------------------------------------------------------
# Reading the logs


def log_files(log_dir, base, since):
    """`base` and its rotations (base.1, base.2.gz, …) that were written to at or
    after `since`, oldest first. A file last written before `since` cannot hold
    a line inside the window."""
    found = []
    try:
        names = os.listdir(log_dir)
    except OSError:
        return []
    for name in names:
        if name == base:
            index = 0
        elif name.startswith(base + "."):
            index = _int(name[len(base) + 1:].split(".")[0])
            if index is None:
                continue
        else:
            continue
        path = os.path.join(log_dir, name)
        try:
            if os.path.getmtime(path) < since:
                continue
        except OSError:
            continue
        found.append((-index, path))
    found.sort()
    return [p for _, p in found]


def read_lines(paths):
    for path in paths:
        opener = gzip.open if path.endswith(".gz") else open
        try:
            with opener(path, "rt", encoding="utf-8", errors="replace") as fh:
                yield from fh
        except (OSError, EOFError) as e:
            print(f"netlog: cannot read {path}: {e}", file=sys.stderr)


# --------------------------------------------------------------------------
# conntrack

_CT_HEAD = re.compile(r"^\s*\[(\d+(?:\.\d+)?)\]\s+\[(NEW|DESTROY|UPDATE)\]\s+(\S+)\s+(.*)$")
_TUPLE_KEYS = {"src", "dst", "sport", "dport", "packets", "bytes", "type", "code", "id"}


@dataclass
class CtEvent:
    ts: float
    kind: str            # NEW | DESTROY | UPDATE
    proto: str
    orig: dict           # the first packet's direction
    reply: dict          # the answer's direction (after NAT)
    flags: frozenset     # ASSURED, UNREPLIED, …


def parse_conntrack(line):
    """One `conntrack -E -o timestamp` line, e.g.

    [1797903950.313564]	[DESTROY] tcp      6 CLOSE src=192.0.2.2 dst=151.101.64.223
        sport=58774 dport=443 packets=10 bytes=2259 src=151.101.64.223
        dst=192.0.2.2 sport=443 dport=58774 packets=7 bytes=6406 [ASSURED]
    """
    m = _CT_HEAD.match(line)
    if not m:
        return None
    ts, kind, proto, rest = m.groups()
    tuples, flags = [], set()
    for tok in rest.split():
        if tok[:1] == "[" and tok[-1:] == "]":
            flags.add(tok[1:-1])
            continue
        key, sep, value = tok.partition("=")
        if not sep:
            continue
        if key == "src":
            if len(tuples) == 2:
                break
            tuples.append({})
        if tuples and key in _TUPLE_KEYS and key not in tuples[-1]:
            tuples[-1][key] = value
    if not tuples or "src" not in tuples[0] or "dst" not in tuples[0]:
        return None
    return CtEvent(float(ts), kind, proto.lower(), tuples[0],
                   tuples[1] if len(tuples) > 1 else {}, frozenset(flags))


def orient(ev):
    """(initiator, responder, service port, swapped).

    conntrack's "original" direction is the first packet it SAW. For a
    connection already open when logging started it can be the reply
    (src=remote:443 dst=us:49648). The well-known port is the service side,
    so a privileged source port talking to an unprivileged one is turned round."""
    o = ev.orig
    sport, dport = _int(o.get("sport")), _int(o.get("dport"))
    if sport is not None and dport is not None and sport < 1024 <= dport:
        return o["dst"], o["src"], sport, True
    return o["src"], o["dst"], dport, False


def answered(ev):
    """Did the other side answer? TCP: the handshake completed (ASSURED).
    Otherwise: packets came back."""
    if "UNREPLIED" in ev.flags:
        return False
    if ev.proto == "tcp":
        return "ASSURED" in ev.flags
    packets = _int(ev.reply.get("packets"))
    return True if packets is None else packets > 0


@dataclass
class Agg:
    conns: int = 0
    answered: int = 0
    unanswered: int = 0
    long_open: int = 0       # never seen to close, open > LONG_OPEN_SECONDS
    recent_open: int = 0     # never seen to close, opened just before the end
    sent: int = 0            # initiator -> responder
    received: int = 0
    bytes_known: bool = False
    first: float | None = None
    last: float | None = None

    def touch(self, ts):
        if self.first is None or ts < self.first:
            self.first = ts
        if self.last is None or ts > self.last:
            self.last = ts

    def merge(self, other):
        for name in ("conns", "answered", "unanswered", "long_open", "recent_open",
                     "sent", "received"):
            setattr(self, name, getattr(self, name) + getattr(other, name))
        self.bytes_known = self.bytes_known or other.bytes_known
        for ts in (other.first, other.last):
            if ts is not None:
                self.touch(ts)

    @property
    def reached(self):
        """Answered, or open so long it must have been."""
        return self.answered + self.long_open


class Coverage:
    """When a log was written: first/last line in the window and silent spans."""

    def __init__(self, since, until):
        self.since, self.until = since, until
        self.earliest = None      # any line at all, window or not
        self.first = self.last = None
        self.count = 0
        self.gaps = []            # (start, end) inside the window, longest first
        self._prev = None

    def see(self, ts):
        if self.earliest is None or ts < self.earliest:
            self.earliest = ts
        if ts < self.since or ts > self.until:
            return
        self.count += 1
        if self.first is None or ts < self.first:
            self.first = ts
        if self.last is None or ts > self.last:
            self.last = ts
        if self._prev is not None and ts > self._prev:
            self.gaps.append((self._prev, ts))
            if len(self.gaps) > 64:
                self.gaps.sort(key=lambda g: g[1] - g[0], reverse=True)
                del self.gaps[16:]
        self._prev = ts if self._prev is None else max(self._prev, ts)

    def silences(self, threshold):
        """Silent spans longer than `threshold` seconds, longest first. The
        window's start only counts when the log existed before it (otherwise
        logging simply started later; see `started_late`)."""
        spans = [g for g in self.gaps if g[1] - g[0] > threshold]
        if self.count == 0:
            if self.earliest is not None and self.earliest < self.since:
                spans.append((self.since, self.until))
            return spans
        if self.earliest < self.since and self.first - self.since > threshold:
            spans.append((self.since, self.first))
        if self.until - self.last > threshold:
            spans.append((self.last, self.until))
        spans.sort(key=lambda g: g[1] - g[0], reverse=True)
        return spans

    @property
    def started_late(self):
        """Logging began inside the window (e.g. it was just installed)."""
        return self.earliest is not None and self.earliest >= self.since


@dataclass
class ConnResult:
    flows: dict              # (proto, initiator, responder, port) -> Agg
    coverage: Coverage
    learned: set             # our public addresses, learned from outbound NAT
    bytes_seen: bool         # a DESTROY carried byte counters (accounting on)


def analyse_connections(lines, since, until):
    flows = {}
    open_ = {}               # raw original tuple -> (agg key, opened at)
    learned = set()
    bytes_seen = False
    cov = Coverage(since, until)
    for line in lines:
        ev = parse_conntrack(line)
        if ev is None:
            continue
        cov.see(ev.ts)
        if ev.ts < since or ev.ts > until or ev.kind == "UPDATE":
            continue
        o, r = ev.orig, ev.reply
        # Outbound NAT: a private source answered at a public address that is
        # not the source -- that address is this server's own.
        if (r.get("dst") and not is_public(o["src"]) and is_public(o["dst"])
                and is_public(r["dst"]) and r["dst"] != o["src"]):
            learned.add(r["dst"])
        raw = (ev.proto, o.get("src"), o.get("sport"), o.get("dst"), o.get("dport"), o.get("id"))
        initiator, responder, port, swapped = orient(ev)
        key = (ev.proto, initiator, responder, port)
        agg = flows.setdefault(key, Agg())
        agg.touch(ev.ts)
        if ev.kind == "NEW":
            agg.conns += 1
            open_[raw] = (key, ev.ts)
            continue
        if open_.pop(raw, None) is None:
            agg.conns += 1          # opened before the window (or the NEW was lost)
        sent, received = _int(o.get("bytes")), _int(r.get("bytes"))
        if sent is not None or received is not None:
            agg.bytes_known = bytes_seen = True
        sent, received = sent or 0, received or 0
        if swapped:
            sent, received = received, sent
        agg.sent += sent
        agg.received += received
        if answered(ev):
            agg.answered += 1
        else:
            agg.unanswered += 1
    for key, opened in open_.values():
        if until - opened > LONG_OPEN_SECONDS:
            flows[key].long_open += 1
        else:
            flows[key].recent_open += 1
    return ConnResult(flows, cov, learned, bytes_seen)


# --------------------------------------------------------------------------
# DNS (tcpdump -tt)

_DNS_LINE = re.compile(
    r"^\s*(\d+(?:\.\d+)?)\s+"                # -tt: epoch seconds
    r"(?:\S+\s+(?:In|Out|M|B|P)\s+)?"        # -i any (tcpdump >= 4.99): iface + direction
    r"IP6?\s+(\S+)\s+>\s+(\S+):\s+(.*?)\s*$")
_COUNTS = re.compile(r"^\d+/\d+/\d+$")
_RCODES = {"nxdomain": "NXDomain", "servfail": "ServFail", "refused": "Refused"}


@dataclass
class DnsRecord:
    ts: float
    response: bool
    client: str
    cport: str
    server: str
    qid: str
    name: str | None = None      # always on a query; on a response only with -v
    qtype: str | None = None
    rcode: str | None = None
    ips: list = field(default_factory=list)
    cnames: list = field(default_factory=list)


def _split_addr(text):
    addr, _, port = text.rpartition(".")
    return addr, port


def _query_part(tokens):
    """('A', 'github.com') from [..., 'A?', 'github.com.', ...]."""
    for i, tok in enumerate(tokens):
        if tok.endswith("?") and len(tok) > 1 and i + 1 < len(tokens):
            return tok[:-1], tokens[i + 1].rstrip(".").lower()
    return None, None


def parse_dns(line):
    """One tcpdump line of DNS, query or response:

    1797903908.206 eth0  Out IP 192.0.2.2.48217 > 203.0.113.53.53: 13348+ [1au] A? github.com. (51)
    1797903908.248 eth0  In  IP 203.0.113.53.53 > 192.0.2.2.48217: 13348 1/0/1 A 140.82.114.4 (55)
    """
    m = _DNS_LINE.match(line)
    if not m:
        return None
    ts, src, dst, body = m.groups()
    s_addr, s_port = _split_addr(src)
    d_addr, d_port = _split_addr(dst)
    tokens = body.split()
    if not tokens:
        return None
    qid = re.match(r"\d+", tokens[0])
    if not qid:
        return None                  # TCP segment headers etc.
    qid = qid.group()
    if s_port == "53" and d_port != "53":
        rec = DnsRecord(float(ts), True, d_addr, d_port, s_addr, qid)
        counts = next((i for i, t in enumerate(tokens) if _COUNTS.match(t)), None)
        if counts is None:
            return None
        for tok in tokens[1:counts]:
            if tok.lower() in _RCODES:
                rec.rcode = _RCODES[tok.lower()]
        rec.qtype, rec.name = _query_part(tokens[1:counts])   # "q: A? name." with -v
        answers = " ".join(tokens[counts + 1:])
        answers = re.sub(r"\s*\(\d+\)$", "", answers)
        for ans in answers.split(", "):
            parts = ans.split()
            if len(parts) >= 2 and parts[0] in ("A", "AAAA") and _ip(parts[1]):
                rec.ips.append(parts[1])
            elif len(parts) >= 2 and parts[0] == "CNAME":
                rec.cnames.append(parts[1].rstrip(".").lower())
        return rec
    if d_port == "53":
        qtype, name = _query_part(tokens[1:])
        if not name:
            return None
        return DnsRecord(float(ts), False, s_addr, s_port, d_addr, qid, name, qtype)
    return None


@dataclass
class Lookup:
    count: int = 0
    nx: int = 0
    empty: int = 0
    qtypes: Counter = field(default_factory=Counter)
    ips: set = field(default_factory=set)
    first: float | None = None
    last: float | None = None


class DnsIndex:
    """Lookups paired query -> response, and which names each address came from."""

    PENDING_MAX = 20000

    def __init__(self, since, until):
        self.since, self.until = since, until
        self.coverage = Coverage(since, until)
        self.pending = {}
        self.names_by_ip = defaultdict(Counter)    # address -> Counter(name)
        self.ips_by_name = defaultdict(set)
        self.lookups = {}                          # name -> Lookup (window only)
        self._seen = set()

    def feed_lines(self, lines):
        for line in lines:
            rec = parse_dns(line)
            if rec is not None:
                self.feed(rec)
        return self

    def feed(self, rec):
        if rec.ts > self.until:
            return
        self.coverage.see(rec.ts)
        key = (rec.client, rec.cport, rec.qid)
        if not rec.response:
            self.pending[key] = rec
            if len(self.pending) > self.PENDING_MAX:
                for stale in list(islice(self.pending, self.PENDING_MAX // 4)):
                    del self.pending[stale]
            return
        query = self.pending.pop(key, None)
        name = rec.name or (query.name if query else None)
        if not name:
            return
        qtype = rec.qtype or (query.qtype if query else "?")
        for ip in rec.ips:
            self.names_by_ip[ip][name] += 1
            self.ips_by_name[name].add(ip)
        if rec.ts < self.since:
            return
        # One lookup is seen several times: on each interface it crosses
        # (container veth, bridge, eth0) and, for the host's own programs, once
        # to the local stub resolver and again upstream (a new query id).
        seen = (name, qtype, int(rec.ts))
        if seen in self._seen:
            return
        self._seen.add(seen)
        look = self.lookups.setdefault(name, Lookup())
        look.count += 1
        look.qtypes[qtype] += 1
        look.ips.update(rec.ips)
        if rec.rcode == "NXDomain":
            look.nx += 1
        elif not rec.ips and not rec.cnames:
            look.empty += 1
        look.first = rec.ts if look.first is None else min(look.first, rec.ts)
        look.last = rec.ts if look.last is None else max(look.last, rec.ts)

    def names(self, ip):
        return [n for n, _ in self.names_by_ip.get(ip, Counter()).most_common()]


# --------------------------------------------------------------------------
# This machine


def local_addresses(extra=()):
    """This server's own addresses: `hostname -I`, the address the kernel would
    use to reach the internet (a UDP connect sends nothing), and any given."""
    found = set(a for a in extra if _ip(a))
    try:
        out = subprocess.run(["hostname", "-I"], capture_output=True, text=True,
                             timeout=5).stdout
        found.update(a for a in out.split() if _ip(a))
    except (OSError, subprocess.SubprocessError):
        pass
    for family, target in ((socket.AF_INET, "192.88.99.1"), (socket.AF_INET6, "2001:4860::1")):
        try:
            with socket.socket(family, socket.SOCK_DGRAM) as s:
                s.connect((target, 53))
                found.add(s.getsockname()[0].split("%")[0])
        except OSError:
            pass
    return found


def docker_names(timeout=5):
    """Container address -> container name, for the containers running now."""
    names = {}
    try:
        ids = subprocess.run(["docker", "ps", "-q"], capture_output=True, text=True,
                             timeout=timeout).stdout.split()
        if not ids:
            return names
        out = subprocess.run(
            ["docker", "inspect", "-f",
             "{{.Name}}{{range .NetworkSettings.Networks}} {{.IPAddress}}{{end}}", *ids],
            capture_output=True, text=True, timeout=timeout).stdout
    except (OSError, subprocess.SubprocessError):
        return names
    for line in out.splitlines():
        parts = line.split()
        for ip in parts[1:]:
            names[ip] = parts[0].lstrip("/")
    return names


def service_states():
    try:
        out = subprocess.run(["systemctl", "is-active", *SERVICES], capture_output=True,
                             text=True, timeout=5).stdout.split()
    except (OSError, subprocess.SubprocessError):
        return {}
    return dict(zip(SERVICES, out)) if len(out) == len(SERVICES) else {}


def accounting_on():
    try:
        with open("/proc/sys/net/netfilter/nf_conntrack_acct", encoding="ascii") as fh:
            return fh.read().strip() != "0"
    except OSError:
        return None


def reverse_dns(addrs, limit=RDNS_LIMIT, timeout=RDNS_TIMEOUT):
    """PTR names, as a HINT only: whoever owns an address chooses its PTR name."""
    addrs = list(addrs)[:limit]
    if not addrs:
        return {}

    def one(addr):
        try:
            return addr, socket.gethostbyaddr(addr)[0]
        except (OSError, UnicodeError):
            return addr, None

    pool = ThreadPoolExecutor(max_workers=8)
    futures = [pool.submit(one, a) for a in addrs]
    done, _ = wait(futures, timeout=timeout + 1)
    pool.shutdown(wait=False)
    return {k: v for k, v in (f.result() for f in done) if v}


# --------------------------------------------------------------------------
# The report


@dataclass
class OutRow:
    label: str                 # the DNS name, or the address when there is none
    addrs: set = field(default_factory=set)
    other_names: set = field(default_factory=set)
    ports: Counter = field(default_factory=Counter)
    initiators: Counter = field(default_factory=Counter)
    agg: Agg = field(default_factory=Agg)
    note: str | None = None    # why it is expected; None = not expected
    reason: str = ""


@dataclass
class InRow:
    proto: str
    port: int | None
    agg: Agg = field(default_factory=Agg)
    sources: Counter = field(default_factory=Counter)
    note: str | None = None


@dataclass
class Finding:
    title: str
    detail: list = field(default_factory=list)


@dataclass
class Report:
    host: str
    since: float
    until: float
    tz: object
    outbound: list
    inbound: list
    probes: InRow
    internal: Agg
    internal_pairs: Counter
    unclassified: list
    odd_lookups: list          # (name, Lookup) not on the expected list
    ptr_lookups: int
    findings: list
    notes: list
    conn_cov: Coverage
    dns_cov: Coverage
    local: set
    expected: Expected
    services: dict


def _port_label(proto, port):
    return f"{port}/{proto}" if port is not None else proto


def build_report(conn, dns, expected, local, *, tz, host="", containers=None,
                 services=None, accounting=None, sent_alert_mb=SENT_ALERT_MB,
                 rdns=None, silence_minutes=SILENCE_MINUTES):
    containers = containers or {}
    services = services or {}
    since, until = conn.coverage.since, conn.coverage.until
    local = set(local) | conn.learned

    def is_local(addr):
        return addr in local or not is_public(addr)

    def who(addr):
        if addr in containers:
            return containers[addr]
        return "host" if addr in local else addr

    remotes = {}                       # address -> (Agg, ports, initiators)
    inbound = {}
    internal, internal_pairs = Agg(), Counter()
    unclassified = {}
    for (proto, initiator, responder, port), agg in conn.flows.items():
        il, rl = is_local(initiator), is_local(responder)
        if il and rl:
            internal.merge(agg)
            internal_pairs[(who(initiator), who(responder), _port_label(proto, port))] += agg.conns
        elif il:
            r = remotes.setdefault(responder, [Agg(), Counter(), Counter()])
            r[0].merge(agg)
            r[1][_port_label(proto, port)] += agg.conns
            r[2][who(initiator)] += agg.conns
        elif rl:
            row = inbound.setdefault((proto, port), InRow(proto, port))
            row.agg.merge(agg)
            row.sources[initiator] += agg.conns
        else:
            row = unclassified.setdefault((initiator, responder), Agg())
            row.merge(agg)

    # Outbound, grouped by the name each address was looked up as.
    rows = {}
    for addr, (agg, ports, initiators) in remotes.items():
        names = dns.names(addr)          # most looked-up first
        label = names[0] if names else addr
        note = expected.addr_note(addr)
        if note is None:
            for name in names:
                if expected.name_note(name):
                    # Shared (CDN) address: label it by the name that explains it.
                    # Any other name looked up for it is in the DNS section.
                    label, note = name, expected.name_note(name)
                    break
        row = rows.setdefault((label, note is not None), OutRow(label))
        row.addrs.add(addr)
        row.other_names.update(names[1:])
        row.ports.update(ports)
        row.initiators.update(initiators)
        row.agg.merge(agg)
        row.note = note if note is not None else row.note
        if note is None:
            row.reason = ("no DNS lookup returned this address" if not names
                          else "name not on the expected list")
    outbound = sorted(rows.values(), key=lambda r: (r.note is not None, -r.agg.sent, -r.agg.conns))

    # Inbound: ports something answered on are listed; the rest is scanning.
    probes = InRow("any", None)
    probe_ports = Counter()
    in_rows = []
    for (proto, port), row in inbound.items():
        if proto not in ("tcp", "udp"):
            row.note = f"ping / {proto}"
            in_rows.append(row)
        elif row.agg.reached:
            row.note = expected.ports.get(port)
            in_rows.append(row)
        else:
            probes.agg.merge(row.agg)
            probes.sources.update(row.sources)
            probe_ports[_port_label(proto, port)] += row.agg.conns
    probes.note = ", ".join(f"{p} ({n:,})" for p, n in probe_ports.most_common(8))
    in_rows.sort(key=lambda r: (r.note is not None, -r.agg.conns))

    # DNS names looked up that nothing on the list explains.
    ptr_lookups = 0
    odd = []
    for name, look in dns.lookups.items():
        if name.endswith(".in-addr.arpa") or name.endswith(".ip6.arpa"):
            ptr_lookups += look.count
            continue
        if expected.name_note(name) is None and not any(expected.addr_note(ip) for ip in look.ips):
            odd.append((name, look))
    odd.sort(key=lambda x: -x[1].count)

    # ---- findings, most serious first
    findings, notes = [], []
    for name, state in services.items():
        if state != "active":
            findings.append(Finding(f"Logging service {name} is {state}",
                                    ["Nothing is being recorded by it. Start it: "
                                     f"sudo systemctl start {name}"]))
    for label, cov in (("Connection log", conn.coverage), ("DNS log", dns.coverage)):
        if cov.earliest is None:
            findings.append(Finding(f"{label} is empty or missing",
                                    ["Nothing has been recorded. Is netlog installed and running?"]))
            continue
        for start, end in cov.silences(silence_minutes * 60)[:3]:
            findings.append(Finding(
                f"{label} silent {fmt_time(start, tz)} -> {fmt_time(end, tz)}",
                [f"No line for {(end - start) / 3600:.1f} h. The server connects out every "
                 "few minutes, so logging was stopped, or the server was off."]))
        if cov.started_late:
            notes.append(f"{label} starts at {fmt_time(cov.earliest, tz)}: the window before "
                         "that is not covered.")
    for row in outbound:
        if row.note is not None:
            continue
        detail = [_out_line(row, tz)]
        detail.append(f"Why flagged: {row.reason}.")
        hints = [f"{a} -> {rdns[a]}" for a in sorted(row.addrs) if rdns and a in rdns]
        if hints:
            detail.append("Reverse DNS (a hint only, the address owner chooses it): "
                          + ", ".join(hints))
        if any(p.startswith(("53/", "853/")) for p in row.ports):
            detail.append("DNS sent to a server that is not this machine's resolver.")
        findings.append(Finding(f"Outbound to {_dest(row)} (not expected)", detail))
    for row in in_rows:
        if row.note is None:
            what = (f"{row.agg.answered:,} answered" if row.agg.answered
                    else f"{row.agg.long_open:,} never seen to close")
            findings.append(Finding(
                f"Inbound connections answered on port {_port_label(row.proto, row.port)} "
                "(not an expected open port)",
                [f"{row.agg.conns:,} connections, {what}, from "
                 f"{plural(len(row.sources), 'address', 'addresses')}. Something is listening "
                 "there: check with  sudo ss -tulpn"]))
    limit = sent_alert_mb * 1024 * 1024
    for row in outbound:
        if row.note is not None and row.agg.sent >= limit:
            findings.append(Finding(
                f"{fmt_bytes(row.agg.sent)} sent to {_dest(row)}",
                [_out_line(row, tz),
                 f"Expected as \"{row.note}\", but over {sent_alert_mb} MB went out to it. "
                 "Normal for a deliberate upload or backup; otherwise worth a look."]))
    if odd:
        names = ", ".join(n for n, _ in odd[:8]) + (" …" if len(odd) > 8 else "")
        findings.append(Finding(
            f"{plural(len(odd), 'name')} looked up that {'is' if len(odd) == 1 else 'are'} "
            "not on the expected list", [names]))
    if accounting is False or (conn.coverage.count and not conn.bytes_seen):
        notes.append("Byte counts are not being recorded (net.netfilter.nf_conntrack_acct is 0): "
                     "restart netlog-conntrack.service.")
    if unclassified:
        notes.append(f"{plural(len(unclassified), 'connection pair')} matched none of this "
                     "server's addresses (listed at the end): pass --local-ip if the server "
                     "has an address `hostname -I` does not show.")
    for p in expected.problems:
        notes.append(f"Expected list: {p}")

    return Report(host, since, until, tz, outbound, in_rows, probes, internal, internal_pairs,
                  sorted(unclassified.items(), key=lambda kv: -kv[1].conns), odd, ptr_lookups,
                  findings, notes, conn.coverage, dns.coverage, local, expected, services)


def _dest(row):
    if row.label in row.addrs:
        return f"{row.label} port {', '.join(sorted(row.ports))}"
    addrs = sorted(row.addrs)
    shown = ", ".join(addrs[:3]) + (f" +{len(addrs) - 3}" if len(addrs) > 3 else "")
    return f"{row.label} ({shown}) port {', '.join(sorted(row.ports))}"


def _out_line(row, tz):
    a = row.agg
    sent = fmt_bytes(a.sent) if a.bytes_known else "?"
    received = fmt_bytes(a.received) if a.bytes_known else "?"
    who = ", ".join(w for w, _ in row.initiators.most_common(3))
    open_now = a.long_open + a.recent_open
    return (f"{plural(a.conns, 'connection')}"
            + (f" ({open_now:,} still open)" if open_now else "")
            + f", {sent} sent, {received} received, {fmt_time(a.first, tz)} -> "
            f"{fmt_time(a.last, tz)}, from {who}")


def render(rep):
    tz = rep.tz
    out = []
    zone = getattr(tz, "key", None) or str(tz)
    out.append(f"Network report: {rep.host}")
    out.append(f"{fmt_time(rep.since, tz, '%a %d %b %Y %H:%M')} -> "
               f"{fmt_time(rep.until, tz, '%a %d %b %Y %H:%M')} ({zone})")
    out.append("")
    if rep.findings:
        out.append(f"NEEDS A LOOK ({len(rep.findings)})")
        for i, f in enumerate(rep.findings, 1):
            out.append(f"  {i}. {f.title}")
            for d in f.detail:
                out.append(f"     {d}")
    else:
        out.append("NOTHING UNEXPECTED: every connection went to or came from something on "
                   "the expected list, and the logs were written throughout.")
    out.append("")

    out.append("LOGGING")
    for label, cov in (("Connections", rep.conn_cov), ("DNS lookups", rep.dns_cov)):
        span = (f"{fmt_time(cov.first, tz)} -> {fmt_time(cov.last, tz)}" if cov.count
                else "nothing in this window")
        out.append(f"  {label:<12} {plural(cov.count, 'line')}, {span}")
    if rep.services:
        out.append("  Services     " + ", ".join(f"{k.split('.')[0]} {v}"
                                                 for k, v in rep.services.items()))
    public = sorted(a for a in rep.local if is_public(a))
    if public:
        out.append("  This server  " + ", ".join(public))
    for n in rep.notes:
        out.append(f"  Note: {n}")
    out.append("")

    out.append("OUTBOUND: where this server connected to")
    if rep.outbound:
        rows = []
        for r in rep.outbound:
            a = r.agg
            dest = r.label if r.label in r.addrs else (
                f"{r.label} ({len(r.addrs)} addr)" if len(r.addrs) > 1
                else f"{r.label} ({next(iter(r.addrs))})")
            rows.append([
                ("!! " if r.note is None else "   ") + dest[:60],
                ", ".join(p for p, _ in r.ports.most_common(3)),
                f"{a.conns:,}",
                fmt_bytes(a.sent) if a.bytes_known else "?",
                fmt_bytes(a.received) if a.bytes_known else "?",
                fmt_time(a.last, tz),
                ", ".join(w for w, _ in r.initiators.most_common(2)),
                (r.note or f"NOT EXPECTED: {r.reason}")[:48],
            ])
        out += _table(["Destination", "Port", "Conns", "Sent", "Received", "Last", "From",
                       "Expected as"], rows, right={2, 3, 4})
    else:
        out.append("  (none)")
    out.append("")

    out.append("INBOUND: connections to this server that were answered")
    if rep.inbound:
        rows = []
        for r in rep.inbound:
            a = r.agg
            top = ", ".join(f"{s} ({n:,})" for s, n in r.sources.most_common(3))
            rows.append([
                ("!! " if r.note is None else "   ") + _port_label(r.proto, r.port),
                (r.note or "NOT EXPECTED")[:34],
                f"{a.conns:,}", f"{a.reached:,}", f"{len(r.sources):,}",
                # The visitor opened it: what they sent came IN.
                fmt_bytes(a.sent) if a.bytes_known else "?",
                fmt_bytes(a.received) if a.bytes_known else "?",
                top,
            ])
        out += _table(["Port", "Expected as", "Conns", "Answered", "Sources", "In", "Out",
                       "Busiest sources"], rows, right={2, 3, 4, 5, 6})
        out.append("  Who actually logged in over SSH: sudo journalctl -u ssh | grep Accepted")
    else:
        out.append("  (none)")
    if rep.probes.agg.conns:
        out.append(f"  Never answered: {plural(rep.probes.agg.conns, 'connection attempt')} from "
                   f"{plural(len(rep.probes.sources), 'address', 'addresses')} to closed ports. "
                   "This is the internet's constant port scanning, not a problem.")
        out.append(f"  Most-tried ports: {rep.probes.note}")
    out.append("")

    out.append("DNS: names looked up that are not on the expected list")
    if rep.odd_lookups:
        rows = []
        for name, look in rep.odd_lookups[:40]:
            ans = ("NXDOMAIN" if look.nx == look.count else
                   ", ".join(sorted(look.ips)[:3]) + (" …" if len(look.ips) > 3 else "")
                   if look.ips else "no address")
            rows.append([name[:60], f"{look.count:,}", "/".join(sorted(look.qtypes)),
                         fmt_time(look.last, tz), ans])
        out += _table(["Name", "Lookups", "Type", "Last", "Answer"], rows, right={1})
        if len(rep.odd_lookups) > 40:
            out.append(f"  … and {len(rep.odd_lookups) - 40} more")
    else:
        out.append("  (none)")
    if rep.ptr_lookups:
        out.append(f"  Plus {plural(rep.ptr_lookups, 'reverse lookup')} (address -> name), "
                   "not listed.")
    out.append("")

    out.append(f"INSIDE THE SERVER (Docker / loopback): {plural(rep.internal.conns, 'connection')}")
    for (a, b, port), n in rep.internal_pairs.most_common(6):
        out.append(f"  {a} -> {b} {port}: {n:,}")
    if rep.unclassified:
        out.append("")
        out.append("NOT CLASSIFIED (neither end is a known address of this server)")
        for (a, b), agg in rep.unclassified[:20]:
            out.append(f"  {a} -> {b}: {agg.conns:,}")
    out.append("")
    out.append("Raw logs: /var/log/netlog/. Look into an address or name: sudo netlog --show <it>")
    out.append("Add something to the expected list: /etc/netlog/expected.local.conf")
    return "\n".join(out) + "\n"


def alert_text(rep, report_path=None):
    tz = rep.tz
    head = (f"Network report for {rep.host or 'the server'}, "
            f"{fmt_time(rep.since, tz)} -> {fmt_time(rep.until, tz)}: ")
    if not rep.findings:
        return head + "nothing unexpected."
    n = len(rep.findings)
    lines = [head + f"{plural(n, 'thing')} {'needs' if n == 1 else 'need'} a look"]
    for f in rep.findings[:FINDINGS_IN_ALERT]:
        lines.append(f"- {f.title}")
    if len(rep.findings) > FINDINGS_IN_ALERT:
        lines.append(f"- … and {len(rep.findings) - FINDINGS_IN_ALERT} more")
    lines.append("Full report: sudo netlog" + (f"  (saved: {report_path})" if report_path else ""))
    return "\n".join(lines)


# --------------------------------------------------------------------------
# Webhook (same payload shapes as the dashboard's app/notify.py)


def webhook_payload(url, fmt, text):
    fmt = (fmt or "auto").lower()
    if fmt == "auto":
        if "discord.com" in url:
            fmt = "discord"
        elif "logic.azure.com" in url or "powerplatform.com" in url:
            fmt = "teams"
        else:
            fmt = "text"
    if fmt == "discord":
        return {"content": text}
    if fmt == "teams":
        return {"type": "message", "attachments": [{
            "contentType": "application/vnd.microsoft.card.adaptive",
            "content": {
                "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
                "type": "AdaptiveCard", "version": "1.4",
                "body": [{"type": "TextBlock", "text": text, "wrap": True}],
            }}]}
    return {"text": text}


def post_webhook(url, fmt, text, timeout=10):
    """Returns (ok, error). Never raises; never prints the URL (it is a secret)."""
    data = json.dumps(webhook_payload(url, fmt, text)).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={
        "Content-Type": "application/json", "User-Agent": "netlog-report"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return 200 <= resp.status < 300, None
    except Exception as e:  # noqa: BLE001 - any failure is reported, not raised
        return False, type(e).__name__ + (f" {e.code}" if hasattr(e, "code") else "")


# --------------------------------------------------------------------------
# --show: everything about one address or name


def show(target, conn_lines, dns_lines, since, until, tz, out=sys.stdout):
    target = target.strip().lower().rstrip(".")
    dns = DnsIndex(since, until)
    dns.feed_lines(dns_lines)
    if _ip(target):
        ips = {str(_ip(target))}
        names = dns.names(ips.copy().pop())
    else:
        names = sorted(n for n in dns.ips_by_name if target in n)
        ips = set().union(*(dns.ips_by_name[n] for n in names)) if names else set()
    print(f"Looking into {target}, {fmt_time(since, tz)} -> {fmt_time(until, tz)}", file=out)
    print("", file=out)
    print("Lookups:", file=out)
    if names:
        for n in names[:50]:
            look = dns.lookups.get(n)
            count = f"{look.count:,} in window" if look else "before the window only"
            print(f"  {n} -> {', '.join(sorted(dns.ips_by_name[n])) or 'no address'}  ({count})",
                  file=out)
    else:
        print("  none seen", file=out)
    print("", file=out)
    print("Connections (initiator -> responder):", file=out)
    if not ips:
        print("  no address to look for", file=out)
        return 0
    shown = more = 0
    for line in conn_lines:
        ev = parse_conntrack(line)
        if ev is None or ev.ts < since or ev.ts > until or ev.kind == "UPDATE":
            continue
        if not ips & {ev.orig.get("src"), ev.orig.get("dst"), ev.reply.get("src"),
                      ev.reply.get("dst")}:
            continue
        if shown >= SHOW_LIMIT:
            more += 1
            continue
        shown += 1
        init, resp, port, swapped = orient(ev)
        sport = ev.orig.get("dport" if swapped else "sport")
        text = (f"  {fmt_time(ev.ts, tz, '%a %d %b %H:%M:%S')}  "
                f"{'opened' if ev.kind == 'NEW' else 'closed'}  {ev.proto:<5} "
                f"{init}{':' + sport if sport else ''} -> {resp}{':' + str(port) if port else ''}")
        if ev.kind == "DESTROY":
            s, r = _int(ev.orig.get("bytes")), _int(ev.reply.get("bytes"))
            if swapped:
                s, r = r, s
            text += (f"  sent {fmt_bytes(s)}, received {fmt_bytes(r)}, "
                     f"{'answered' if answered(ev) else 'not answered'}")
        print(text, file=out)
    if not shown:
        print("  none in this window", file=out)
    if more:
        print(f"  … and {more:,} more (narrow it with --since/--until)", file=out)
    return 0


# --------------------------------------------------------------------------
# Command line


def _parse_when(text, tz):
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=tz).timestamp()
        except ValueError:
            continue
    raise SystemExit(f"netlog: cannot read the time {text!r} (use \"YYYY-MM-DD HH:MM\")")


def prune_reports(folder, keep_days=REPORT_KEEP_DAYS, now=None):
    now = now or time.time()
    try:
        names = os.listdir(folder)
    except OSError:
        return
    for name in names:
        if not re.match(r"^\d{4}-\d{2}-\d{2}\.txt$", name):
            continue
        path = os.path.join(folder, name)
        try:
            if now - os.path.getmtime(path) > keep_days * 86400:
                os.remove(path)
        except OSError:
            pass


def main(argv=None):
    conf = read_conf()
    ap = argparse.ArgumentParser(
        prog="netlog", description="What went into and out of this server.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Expected list: expected.conf (shipped) + /etc/netlog/expected.local.conf (yours).")
    ap.add_argument("--hours", type=float, default=24, help="window length (default 24)")
    ap.add_argument("--since", help='window start, "YYYY-MM-DD HH:MM" (report time zone)')
    ap.add_argument("--until", help="window end (default: now)")
    ap.add_argument("--show", metavar="ADDRESS_OR_NAME",
                    help="every lookup and connection for an address, or for names containing this")
    ap.add_argument("--log-dir", default=setting(conf, "NETLOG_DIR", LOG_DIR))
    ap.add_argument("--expected", action="append", default=[], metavar="FILE",
                    help="another expected-list file (as well as the usual two)")
    ap.add_argument("--local-ip", action="append", default=[], metavar="IP",
                    help="an address of this server that `hostname -I` does not show")
    ap.add_argument("--tz", default=setting(conf, "NETLOG_TZ", "Australia/Melbourne"))
    ap.add_argument("--write", action="store_true", help="also save the report under reports/")
    ap.add_argument("--notify", action="store_true",
                    help="post a summary to the webhook when something needs a look")
    ap.add_argument("--no-rdns", action="store_true", help="skip reverse-DNS hints")
    args = ap.parse_args(argv)

    tz = get_tz(args.tz)
    until = _parse_when(args.until, tz) if args.until else time.time()
    since = _parse_when(args.since, tz) if args.since else until - args.hours * 3600
    if since >= until:
        raise SystemExit("netlog: the window ends before it starts")

    lead = since - DNS_LEAD_HOURS * 3600
    conn_files = log_files(args.log_dir, CONN_LOG, since)
    dns_files = log_files(args.log_dir, DNS_LOG, lead)
    for path in conn_files + dns_files:
        if not os.access(path, os.R_OK):
            raise SystemExit(f"netlog: cannot read {path}: run with sudo")

    if args.show:
        return show(args.show, read_lines(conn_files), read_lines(dns_files), since, until, tz)

    app = app_settings(setting(conf, "NETLOG_APP_CONFIG"))
    webhook = setting(conf, "NETLOG_WEBHOOK")
    webhook_fmt = setting(conf, "NETLOG_WEBHOOK_FORMAT", "auto")
    if not webhook and setting(conf, "NETLOG_USE_APP_WEBHOOK") == "1" and app:
        webhook, webhook_fmt = app["webhook_url"], app["webhook_format"]

    expected = load_expected([SHIPPED_EXPECTED, LOCAL_EXPECTED, *args.expected])
    add_runtime_expected(expected, app, webhook)

    conn = analyse_connections(read_lines(conn_files), since, until)
    dns = DnsIndex(since, until).feed_lines(read_lines(dns_files))
    local = local_addresses(args.local_ip + setting(conf, "NETLOG_LOCAL_IPS").split())
    containers = docker_names()

    # Reverse DNS only for addresses that will be flagged for having no name.
    rdns = {}
    if not args.no_rdns:
        all_local = local | conn.learned
        candidates = Counter()
        for (_p, init, resp, _port), agg in conn.flows.items():
            if (init in all_local or not is_public(init)) and is_public(resp) \
                    and resp not in all_local and not dns.names(resp) \
                    and expected.addr_note(resp) is None:
                candidates[resp] += agg.conns
        rdns = reverse_dns([a for a, _ in candidates.most_common(RDNS_LIMIT)])

    rep = build_report(
        conn, dns, expected, local, tz=tz, host=socket.gethostname(), containers=containers,
        services=service_states(), accounting=accounting_on(),
        sent_alert_mb=float(setting(conf, "NETLOG_SENT_ALERT_MB", str(SENT_ALERT_MB))),
        rdns=rdns)
    text = render(rep)
    sys.stdout.write(text)

    saved = None
    if args.write:
        folder = os.path.join(args.log_dir, REPORT_DIR)
        os.makedirs(folder, exist_ok=True)
        saved = os.path.join(folder, fmt_time(until, tz, "%Y-%m-%d") + ".txt")
        with open(saved, "w", encoding="utf-8") as fh:
            fh.write(text)
        prune_reports(folder)
    if args.notify:
        always = setting(conf, "NETLOG_NOTIFY_ALWAYS") == "1"
        if not webhook:
            print("netlog: --notify: no webhook set (see /etc/netlog/netlog.conf)", file=sys.stderr)
        elif rep.findings or always:
            ok, err = post_webhook(webhook, webhook_fmt, alert_text(rep, saved))
            if not ok:
                print(f"netlog: webhook failed: {err}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
