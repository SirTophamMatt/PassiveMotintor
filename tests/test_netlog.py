"""ops/netlog: the network log report (connections + DNS -> what came and went).

The report is a host-side tool, not part of the app, so it is loaded from its
file. The "real" lines below were captured from conntrack 1.4.8 and tcpdump
4.99.4 (addresses from the capture sandbox); the scenario lines follow the same
format with public addresses, because the report treats non-public addresses
as the server's own side.
"""
import gzip
import importlib.util
import io
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
NETLOG = ROOT / "ops" / "netlog"

_spec = importlib.util.spec_from_file_location("netlog_report", NETLOG / "netlog_report.py")
nl = importlib.util.module_from_spec(_spec)
sys.modules["netlog_report"] = nl      # dataclasses look their module up by name
_spec.loader.exec_module(nl)

UTC = nl.get_tz("UTC")

# ---- real captured lines -------------------------------------------------
REAL_NEW = ("[1797903925.838598]\t    [NEW] tcp      6 120 SYN_SENT src=192.0.2.2 "
            "dst=151.101.64.223 sport=58774 dport=443 [UNREPLIED] src=151.101.64.223 "
            "dst=192.0.2.2 sport=443 dport=58774")
REAL_DESTROY = ("[1797903950.313564]\t[DESTROY] tcp      6 CLOSE src=192.0.2.2 "
                "dst=151.101.64.223 sport=58774 dport=443 packets=10 bytes=2259 "
                "src=151.101.64.223 dst=192.0.2.2 sport=443 dport=58774 packets=7 "
                "bytes=6406 [ASSURED]")
REAL_DESTROY_DELETED = ("[1797903950.442235]\t[DESTROY] tcp      6 7 CLOSE src=192.0.2.2 "
                        "dst=151.101.64.223 sport=56194 dport=443 packets=10 bytes=2259 "
                        "src=151.101.64.223 dst=192.0.2.2 sport=443 dport=56194 packets=7 "
                        "bytes=6406 [ASSURED] [USERSPACE] portid=2904653415")
REAL_MIDSTREAM = ("[1797903924.657658]\t    [NEW] tcp      6 300 ESTABLISHED "
                  "src=160.79.104.10 dst=192.0.2.2 sport=443 dport=49648 [UNREPLIED] "
                  "src=192.0.2.2 dst=160.79.104.10 sport=49648 dport=443")
REAL_UDP = ("[1797903925.837589]\t    [NEW] udp      17 30 src=192.0.2.2 dst=203.0.113.53 "
            "sport=39739 dport=53 [UNREPLIED] src=203.0.113.53 dst=192.0.2.2 sport=53 dport=39739")
REAL_DNS = [
    "1797903908.206454 eth0  Out IP 192.0.2.2.48217 > 203.0.113.53.53: 13348+ [1au] A? github.com. (51)",
    "1797903908.248642 eth0  In  IP 203.0.113.53.53 > 192.0.2.2.48217: 13348 1/0/1 A 140.82.114.4 (55)",
    "1797903908.262709 eth0  Out IP 192.0.2.2.35252 > 203.0.113.53.53: 34066+ AAAA? github.com. (28)",
    "1797903908.263235 eth0  In  IP 203.0.113.53.53 > 192.0.2.2.35252: 34066 0/0/0 (28)",
    "1797903908.485439 eth0  Out IP 192.0.2.2.55259 > 203.0.113.53.53: 52830+ A? pypi.org. (26)",
    "1797903908.487876 eth0  In  IP 203.0.113.53.53 > 192.0.2.2.55259: 52830 4/0/0 A 151.101.64.223, "
    "A 151.101.128.223, A 151.101.192.223, A 151.101.0.223 (90)",
]

# ---- scenario --------------------------------------------------------------
T0 = 1_800_000_000.0          # window start
T1 = T0 + 24 * 3600           # window end
OWN = "45.32.10.20"           # the server's public address
APP, CADDY = "172.18.0.2", "172.18.0.3"
BOM = "23.45.67.89"
EVIL = "185.220.101.5"
VISITOR, SCANNER = "1.128.0.5", "89.248.165.1"


def ct(ts, kind, proto, src, dst, sport, dport, *, rsrc=None, rdst=None,
       sent=None, recv=None, flags=""):
    """A conntrack -E -o timestamp line in the real format."""
    rsrc = rsrc or dst
    rdst = rdst or src
    head = f"[{ts:.6f}]\t" + ("    [NEW]" if kind == "NEW" else "[DESTROY]")
    pn = {"tcp": 6, "udp": 17}[proto]
    state = (" 120 SYN_SENT" if proto == "tcp" else " 30") if kind == "NEW" else (
        " CLOSE" if proto == "tcp" else "")
    o = f"src={src} dst={dst} sport={sport} dport={dport}"
    r = f"src={rsrc} dst={rdst} sport={dport} dport={sport}"
    if sent is not None:
        o += f" packets=5 bytes={sent}"
        r += f" packets={1 if recv else 0} bytes={recv or 0}"
    mid = " [UNREPLIED]" if kind == "NEW" else ""
    return f"{head} {proto:<8} {pn}{state} {o}{mid} {r}{(' ' + flags) if flags else ''}"


def conn(ts, src, dst, sport, dport, sent, recv, *, proto="tcp", rdst=None,
         flags="[ASSURED]"):
    """A whole connection: NEW then DESTROY 2 s later."""
    return [ct(ts, "NEW", proto, src, dst, sport, dport, rdst=rdst),
            ct(ts + 2, "DESTROY", proto, src, dst, sport, dport, rdst=rdst,
               sent=sent, recv=recv, flags=flags)]


def dns_pair(ts, client, cport, qid, name, ips, server="9.9.9.9", iface="eth0"):
    ans = ", ".join(f"A {ip}" for ip in ips)
    return [
        f"{ts:.6f} {iface}  Out IP {client}.{cport} > {server}.53: {qid}+ A? {name}. (40)",
        f"{ts + 0.01:.6f} {iface}  In  IP {server}.53 > {client}.{cport}: {qid} "
        f"{len(ips)}/0/0 {ans} (80)",
    ]


def expected_list(tmp_path, text=""):
    path = tmp_path / "expected.conf"
    path.write_text("port 22 SSH\nport 443 website\nbom.gov.au BoM\n" + text)
    return nl.load_expected([str(path)])


def run(tmp_path, conn_lines, dns_lines=(), *, extra="", local=(OWN,), **kw):
    c = nl.analyse_connections(conn_lines, T0, T1)
    d = nl.DnsIndex(T0, T1).feed_lines(dns_lines)
    kw.setdefault("containers", {APP: "pm-app-1", CADDY: "pm-caddy-1"})
    return nl.build_report(c, d, expected_list(tmp_path, extra), set(local), tz=UTC,
                           host="vps", **kw)


def heartbeat():
    """Enough traffic all day that no log reads as silent."""
    lines, dns = [], []
    for i in range(0, 24 * 60, 20):
        t = T0 + i * 60 + 30
        dns += dns_pair(t - 1, APP, 40000 + i, 1000 + i, "www.bom.gov.au", [BOM])
        lines += conn(t, APP, BOM, 40000 + i, 443, 2_000, 50_000, rdst=OWN)
    return lines, dns


# ---- parsing ---------------------------------------------------------------

def test_parses_real_new_and_destroy_lines():
    new = nl.parse_conntrack(REAL_NEW)
    assert (new.kind, new.proto, new.ts) == ("NEW", "tcp", 1797903925.838598)
    assert new.orig == {"src": "192.0.2.2", "dst": "151.101.64.223", "sport": "58774",
                        "dport": "443"}
    assert new.reply["dst"] == "192.0.2.2" and "UNREPLIED" in new.flags
    gone = nl.parse_conntrack(REAL_DESTROY)
    assert gone.orig["bytes"] == "2259" and gone.reply["bytes"] == "6406"
    assert nl.answered(gone)
    deleted = nl.parse_conntrack(REAL_DESTROY_DELETED)      # "6 7 CLOSE" + trailing fields
    assert deleted.reply["bytes"] == "6406" and "USERSPACE" in deleted.flags
    assert nl.parse_conntrack(REAL_UDP).orig["dport"] == "53"


@pytest.mark.parametrize("line", [
    "", "conntrack v1.4.8 (conntrack-tools): 8 flow events have been shown.",
    "NOTICE: Netlink socket buffer size has been set to 16777216 bytes.",
    "[1797903925.8]\t[NEW] tcp 6 120 SYN_SENT sport=1 dport=2",     # no addresses
])
def test_noise_lines_are_ignored(line):
    assert nl.parse_conntrack(line) is None


def test_parses_real_dns_lines():
    recs = [nl.parse_dns(line) for line in REAL_DNS]
    q, r = recs[0], recs[1]
    assert (q.response, q.name, q.qtype, q.qid, q.client, q.cport) == (
        False, "github.com", "A", "13348", "192.0.2.2", "48217")
    assert (r.response, r.ips, r.client, r.cport, r.qid) == (
        True, ["140.82.114.4"], "192.0.2.2", "48217", "13348")
    assert recs[3].ips == []
    assert recs[5].ips == ["151.101.64.223", "151.101.128.223", "151.101.192.223",
                           "151.101.0.223"]


def test_parses_dns_variants():
    cname = nl.parse_dns("1.5 eth0  In  IP 9.9.9.9.53 > 10.0.0.2.5000: 7 3/0/0 CNAME "
                         "dualstack.python.map.fastly.net., A 151.101.0.223, A 151.101.64.223 (99)")
    assert cname.cnames == ["dualstack.python.map.fastly.net"]
    assert cname.ips == ["151.101.0.223", "151.101.64.223"]
    nx = nl.parse_dns("1.5 eth0  In  IP 9.9.9.9.53 > 10.0.0.2.5000: 8 NXDomain 0/1/0 (99)")
    assert nx.rcode == "NXDomain" and nx.ips == []
    flagged = nl.parse_dns("1.5 eth0  In  IP 9.9.9.9.53 > 10.0.0.2.5000: 9- 1/0/0 A 1.2.3.4 (40)")
    assert flagged.ips == ["1.2.3.4"]
    old = nl.parse_dns("1.5 IP 10.0.0.2.5000 > 9.9.9.9.53: 10+ A? example.org. (29)")  # no iface
    assert old.name == "example.org"
    v6 = nl.parse_dns("1.5 eth0  In  IP6 2001:db8::53.53 > 2001:db8::2.5000: 11 1/0/0 "
                      "AAAA 2606:4700::1 (60)")
    assert v6.client == "2001:db8::2" and v6.ips == ["2606:4700::1"]
    assert nl.parse_dns("1.5 eth0  Out IP 10.0.0.2.5000 > 9.9.9.9.53: Flags [S], seq 1") is None


def test_dns_pairs_queries_and_counts_a_lookup_once_across_interfaces():
    lines = dns_pair(T0 + 10, APP, 5555, 42, "www.bom.gov.au", [BOM], iface="veth1")
    lines += dns_pair(T0 + 10, APP, 5555, 42, "www.bom.gov.au", [BOM], iface="br-1")
    lines += dns_pair(T0 + 10, OWN, 5555, 42, "www.bom.gov.au", [BOM], iface="eth0")
    # The host's stub resolver asks upstream under a new id and port.
    lines += dns_pair(T0 + 10.2, OWN, 6000, 77, "www.bom.gov.au", [BOM], iface="eth0")
    idx = nl.DnsIndex(T0, T1).feed_lines(lines)
    assert idx.names(BOM) == ["www.bom.gov.au"]
    assert idx.lookups["www.bom.gov.au"].count == 1


def test_dns_from_before_the_window_still_names_addresses():
    idx = nl.DnsIndex(T0, T1).feed_lines(dns_pair(T0 - 3600, APP, 1, 1, "www.bom.gov.au", [BOM]))
    assert idx.names(BOM) == ["www.bom.gov.au"]
    assert "www.bom.gov.au" not in idx.lookups          # not a lookup IN the window


# ---- outbound --------------------------------------------------------------

def test_container_traffic_is_named_attributed_and_expected(tmp_path):
    lines, dns = heartbeat()
    rep = run(tmp_path, lines, dns, local=())          # own address learned from NAT
    assert OWN in rep.local
    [row] = rep.outbound
    assert row.label == "www.bom.gov.au" and row.note == "BoM"
    assert row.initiators.most_common(1)[0][0] == "pm-app-1"
    assert row.agg.sent == 72 * 2_000 and row.agg.received == 72 * 50_000
    assert rep.findings == []


def test_an_address_with_no_lookup_is_flagged_with_a_reverse_dns_hint(tmp_path):
    lines, dns = heartbeat()
    lines += conn(T0 + 7200, APP, EVIL, 51000, 4444, 3_000_000, 10_000, rdst=OWN)
    rep = run(tmp_path, lines, dns, rdns={EVIL: "tor-exit.example.net"})
    [f] = rep.findings
    assert f.title == f"Outbound to {EVIL} port 4444/tcp (not expected)"
    text = "\n".join(f.detail)
    assert "no DNS lookup returned this address" in text
    assert "tor-exit.example.net" in text and "hint only" in text
    assert "pm-app-1" in text and "2.9 MB sent" in text
    assert rep.outbound[0].label == EVIL                # unexpected rows first


def test_an_unexpected_name_is_flagged_even_when_it_resolves(tmp_path):
    lines, dns = heartbeat()
    dns += dns_pair(T0 + 100, APP, 9, 9, "paste.example.org", ["104.16.1.1"])
    lines += conn(T0 + 101, APP, "104.16.1.1", 51001, 443, 900, 900, rdst=OWN)
    rep = run(tmp_path, lines, dns)
    titles = [f.title for f in rep.findings]
    assert "Outbound to paste.example.org (104.16.1.1) port 443/tcp (not expected)" in titles
    assert "1 name looked up that is not on the expected list" in titles


def test_shared_cdn_address_is_labelled_by_the_expected_name(tmp_path):
    lines, dns = heartbeat()
    cdn = "151.101.0.223"
    for i in range(3):
        dns += dns_pair(T0 + 200 + i, APP, 70 + i, 70 + i, "evil.example.net", [cdn])
    dns += dns_pair(T0 + 300, APP, 80, 80, "pypi.org", [cdn])
    lines += conn(T0 + 301, APP, cdn, 51002, 443, 900, 900, rdst=OWN)
    rep = run(tmp_path, lines, dns, extra="pypi.org PyPI\n")
    row = next(r for r in rep.outbound if cdn in r.addrs)
    assert row.label == "pypi.org" and row.note == "PyPI"
    # ... and the name that is NOT expected is still reported, from DNS.
    assert [n for n, _ in rep.odd_lookups] == ["evil.example.net"]


def test_a_connection_picked_up_mid_stream_is_turned_round(tmp_path):
    lines, dns = heartbeat()
    # Logging started while an outbound HTTPS connection was open: conntrack's
    # "original" direction is the server's reply.
    lines.append(ct(T0 + 50, "DESTROY", "tcp", EVIL, OWN, 443, 49648,
                    sent=8_000_000, recv=1_000, flags="[ASSURED]"))
    rep = run(tmp_path, lines, dns)
    row = next(r for r in rep.outbound if EVIL in r.addrs)
    assert row.ports == {"443/tcp": 1}
    assert row.agg.sent == 1_000 and row.agg.received == 8_000_000
    assert not rep.inbound


def test_a_large_upload_to_an_expected_destination_is_flagged(tmp_path):
    lines, dns = heartbeat()
    lines += conn(T0 + 900, APP, BOM, 52000, 443, 150 * 1024 * 1024, 1000, rdst=OWN)
    rep = run(tmp_path, lines, dns)
    [f] = rep.findings
    assert f.title.startswith("150.") and "sent to www.bom.gov.au" in f.title
    assert run(tmp_path, lines, dns, sent_alert_mb=500).findings == []


# ---- inbound ---------------------------------------------------------------

def test_inbound_answered_ports_listed_and_scanning_summarised(tmp_path):
    lines, dns = heartbeat()
    for i in range(5):
        lines += conn(T0 + 1000 + i, VISITOR, OWN, 50000 + i, 443, 1_000, 40_000,
                      rdst=VISITOR)
    for i, port in enumerate((23, 3389, 23)):           # SYN, nothing answers
        lines += conn(T0 + 2000 + i, SCANNER, OWN, 41000 + i, port, 60, 0, flags="")
    rep = run(tmp_path, lines, dns)
    [row] = rep.inbound
    assert (row.port, row.note, row.agg.reached) == (443, "website", 5)
    # Initiator -> responder: the visitors sent 5 KB in, the site sent 200 KB out.
    assert row.agg.sent == 5_000 and row.agg.received == 200_000
    table = nl.render(rep).split("INBOUND")[1]
    assert "4.9 KB  195.3 KB" in table
    assert rep.probes.agg.conns == 3 and set(rep.probes.sources) == {SCANNER}
    assert rep.probes.note.startswith("23/tcp (2)")
    assert rep.findings == []


def test_answered_on_an_unexpected_port_is_flagged(tmp_path):
    lines, dns = heartbeat()
    lines += conn(T0 + 3000, SCANNER, OWN, 41000, 8080, 500, 500)
    rep = run(tmp_path, lines, dns)
    [f] = rep.findings
    assert "port 8080/tcp (not an expected open port)" in f.title
    assert "1 answered" in f.detail[0]


def test_a_connection_left_open_counts_as_answered_once_it_is_old(tmp_path):
    lines, dns = heartbeat()
    lines.append(ct(T1 - 3600, "NEW", "tcp", SCANNER, OWN, 41000, 4444))   # never closed
    lines.append(ct(T1 - 60, "NEW", "tcp", SCANNER, OWN, 41001, 5555))     # a fresh SYN
    rep = run(tmp_path, lines, dns)
    [f] = rep.findings
    assert "port 4444/tcp" in f.title and "never seen to close" in f.detail[0]
    assert rep.probes.agg.conns == 1                    # the fresh one is just a probe


# ---- logging health --------------------------------------------------------

def test_a_silent_log_is_a_finding(tmp_path):
    lines, dns = heartbeat()
    gap_start, gap_end = T0 + 6 * 3600, T0 + 9 * 3600
    lines = [ln for ln in lines if not gap_start < nl.parse_conntrack(ln).ts < gap_end]
    rep = run(tmp_path, lines, dns)
    [f] = rep.findings
    assert f.title.startswith("Connection log silent") and "3.3 h" in f.detail[0]


def test_nothing_in_the_window_after_earlier_lines_is_a_finding(tmp_path):
    lines = conn(T0 - 600, APP, BOM, 1, 443, 1, 1, rdst=OWN)
    rep = run(tmp_path, lines, dns_pair(T0 - 600, APP, 1, 1, "www.bom.gov.au", [BOM]))
    titles = [f.title for f in rep.findings]
    assert any(t.startswith("Connection log silent") for t in titles)
    assert any(t.startswith("DNS log silent") for t in titles)


def test_missing_logs_and_stopped_services_are_findings(tmp_path):
    rep = run(tmp_path, [], [], services={"netlog-dns.service": "inactive"})
    titles = [f.title for f in rep.findings]
    assert titles[0] == "Logging service netlog-dns.service is inactive"
    assert "Connection log is empty or missing" in titles
    assert "DNS log is empty or missing" in titles


def test_logging_that_started_inside_the_window_is_a_note_not_a_finding(tmp_path):
    lines, dns = heartbeat()
    late = T0 + 12 * 3600
    lines = [ln for ln in lines if nl.parse_conntrack(ln).ts > late]
    dns = [ln for ln in dns if nl.parse_dns(ln).ts > late]
    rep = run(tmp_path, lines, dns)
    assert rep.findings == []
    assert any("starts at" in n for n in rep.notes)


# ---- the expected list -----------------------------------------------------

def test_expected_list_format(tmp_path):
    path = tmp_path / "e.conf"
    path.write_text(
        "# comment\n"
        "bom.gov.au   BoM  # trailing comment\n"
        "reg.bom.gov.au  radar\n"
        "*.example.net\n"
        "203.0.113.0/24 office\n"
        "port 22 SSH\n"
        "com\n"                      # far too broad: refused
        "port ssh\n"
        "not a host!\n")
    exp = nl.load_expected([str(path), str(tmp_path / "absent.conf")])
    assert exp.name_note("WWW.BOM.GOV.AU.") == "BoM"
    assert exp.name_note("reg.bom.gov.au") == "radar"           # most specific wins
    assert exp.name_note("x.example.net") == "example.net"
    assert exp.name_note("notbom.gov.au") is None
    assert exp.addr_note("203.0.113.9") == "office" and exp.addr_note("203.0.114.1") is None
    assert exp.ports == {22: "SSH"}
    assert len(exp.problems) == 3


def test_runtime_entries_follow_this_machines_settings(tmp_path, monkeypatch):
    resolv = tmp_path / "resolv.conf"
    resolv.write_text("nameserver 153.92.2.6\nsearch x\n")
    monkeypatch.setattr(nl, "RESOLV_FILES", (str(resolv),))
    cfg = tmp_path / "config.json"
    cfg.write_text('{"notify": {"webhook_url": "https://hooks.slack.com/services/T/B/x"},'
                   ' "smtp": {"host": "smtp.example.com", "password": "secret"}}')
    app = nl.app_settings(str(cfg))
    assert set(app) == {"webhook_url", "webhook_format", "smtp_host"}
    exp = nl.add_runtime_expected(nl.Expected(), app, "https://discord.com/api/webhooks/1/x")
    assert exp.addr_note("153.92.2.6").startswith("DNS resolver")
    assert exp.name_note("hooks.slack.com") and exp.name_note("slack.com") is None
    assert exp.name_note("smtp.example.com") and exp.name_note("discord.com")
    assert nl.app_settings(str(tmp_path / "missing.json")) is None


def test_shipped_expected_list_is_valid_and_leaves_emcop_out():
    exp = nl.load_expected([str(NETLOG / "expected.conf")])
    assert exp.problems == []
    assert exp.ports == {22: "SSH", 80: exp.ports[80], 443: exp.ports[443]}
    for host in ("emergency.vic.gov.au", "reg.bom.gov.au", "api.weather.bom.gov.au",
                 "www.cfa.vic.gov.au", "mazzanet.net.au", "api.github.com", "ip-api.com",
                 "acme-v02.api.letsencrypt.org"):
        assert exp.name_note(host), host
    # EM-COP access is switched off: reaching it must be a finding.
    for host in ("cop.em.vic.gov.au", "app.prod.cop.em.vic.gov.au"):
        assert exp.name_note(host) is None
    # Broad entries would cover common ways to move data out.
    for host in ("storage.googleapis.com", "s3.amazonaws.com", "cloudflare.com"):
        assert exp.name_note(host) is None, host


# ---- files, output, alerts -------------------------------------------------

def test_log_files_in_rotation_order_and_skipped_when_older(tmp_path):
    (tmp_path / "connections.log").write_text("c\n")
    (tmp_path / "connections.log.1").write_text("b\n")
    with gzip.open(tmp_path / "connections.log.2.gz", "wt") as fh:
        fh.write("a\n")
    (tmp_path / "connections.log.3.gz").write_bytes(b"")
    (tmp_path / "connections.logx").write_text("not ours\n")
    (tmp_path / "dns.log").write_text("d\n")
    os.utime(tmp_path / "connections.log.3.gz", (T0 - 99999, T0 - 99999))
    for name in ("connections.log", "connections.log.1", "connections.log.2.gz"):
        os.utime(tmp_path / name, (T0 + 5, T0 + 5))
    files = nl.log_files(str(tmp_path), "connections.log", T0)
    assert [Path(f).name for f in files] == ["connections.log.2.gz", "connections.log.1",
                                             "connections.log"]
    assert [ln.strip() for ln in nl.read_lines(files)] == ["a", "b", "c"]


def test_report_text_and_alert(tmp_path):
    lines, dns = heartbeat()
    lines += conn(T0 + 7200, APP, EVIL, 51000, 4444, 3_000, 10, rdst=OWN)
    rep = run(tmp_path, lines, dns)
    text = nl.render(rep)
    assert "NEEDS A LOOK (1)" in text and "!! " + EVIL in text
    assert "www.bom.gov.au" in text and "pm-app-1" in text
    alert = nl.alert_text(rep, "/var/log/netlog/reports/x.txt")
    assert "1 thing needs a look" in alert and EVIL in alert and "x.txt" in alert
    clean = run(tmp_path, *heartbeat())
    assert "NOTHING UNEXPECTED" in nl.render(clean)
    assert nl.alert_text(clean).endswith("nothing unexpected.")


def test_webhook_payload_shapes_match_the_dashboard():
    assert nl.webhook_payload("https://discord.com/api/webhooks/1", "auto", "hi") == {"content": "hi"}
    assert nl.webhook_payload("https://hooks.slack.com/x", "auto", "hi") == {"text": "hi"}
    teams = nl.webhook_payload("https://x.logic.azure.com/workflows/1", "auto", "hi")
    assert teams["attachments"][0]["content"]["body"][0]["text"] == "hi"


def test_a_failing_webhook_never_raises():
    ok, err = nl.post_webhook("http://127.0.0.1:9/hook", "auto", "hi", timeout=2)
    assert ok is False and err


def test_show_lists_every_lookup_and_connection(tmp_path):
    lines, dns = heartbeat()
    lines += conn(T0 + 7200, APP, EVIL, 51000, 4444, 3_000, 10, rdst=OWN)
    out = io.StringIO()
    nl.show(EVIL, lines, dns, T0, T1, UTC, out=out)
    text = out.getvalue()
    assert f"{APP}:51000 -> {EVIL}:4444" in text and "sent 2.9 KB" in text
    assert text.count("opened") == 1 and text.count("closed") == 1
    out = io.StringIO()
    nl.show("bom", lines, dns, T0, T1, UTC, out=out)
    assert "www.bom.gov.au -> 23.45.67.89" in out.getvalue()
    assert out.getvalue().count("opened") == 72


def test_read_conf(tmp_path):
    path = tmp_path / "netlog.conf"
    path.write_text("# c\nNETLOG_TZ='UTC'\nNETLOG_WEBHOOK=https://x.logic.azure.com/a?b=1&c=2\n"
                    "junk\nNETLOG_NOTIFY_ALWAYS=\"1\"\n")
    conf = nl.read_conf(str(path))
    assert conf == {"NETLOG_TZ": "UTC", "NETLOG_WEBHOOK": "https://x.logic.azure.com/a?b=1&c=2",
                    "NETLOG_NOTIFY_ALWAYS": "1"}


def test_main_writes_the_report_and_prunes_old_ones(tmp_path, monkeypatch, capsys):
    lines, dns = heartbeat()
    (tmp_path / "connections.log").write_text("\n".join(lines) + "\n")
    (tmp_path / "dns.log").write_text("\n".join(dns) + "\n")
    for name in ("connections.log", "dns.log"):         # written during the window
        os.utime(tmp_path / name, (T1, T1))
    reports = tmp_path / "reports"
    reports.mkdir()
    old = reports / "2020-01-01.txt"
    old.write_text("old")
    os.utime(old, (0, 0))
    monkeypatch.setattr(nl, "CONF_FILE", str(tmp_path / "none.conf"))
    monkeypatch.setattr(nl, "LOCAL_EXPECTED", str(tmp_path / "none.local"))
    monkeypatch.setattr(nl, "local_addresses", lambda extra=(): {OWN})
    monkeypatch.setattr(nl, "docker_names", lambda: {APP: "pm-app-1"})
    monkeypatch.setattr(nl, "service_states", lambda: {})
    when = lambda ts: nl.fmt_time(ts, nl.get_tz("UTC"), "%Y-%m-%d %H:%M")  # noqa: E731
    assert nl.main(["--log-dir", str(tmp_path), "--tz", "UTC", "--since", when(T0),
                    "--until", when(T1), "--write", "--no-rdns"]) == 0
    out = capsys.readouterr().out
    assert "NOTHING UNEXPECTED" in out and "pm-app-1" in out
    assert [p.name for p in reports.iterdir()] == [nl.fmt_time(T1, UTC, "%Y-%m-%d") + ".txt"]


# ---- the installer ---------------------------------------------------------

def test_installer_is_valid_and_ships_every_file_it_installs():
    script = (NETLOG / "install.sh").read_text()
    subprocess.run(["bash", "-n", str(NETLOG / "install.sh")], check=True)
    for name in ("netlog_report.py", "expected.conf", "netlog.logrotate",
                 "netlog-conntrack.service", "netlog-dns.service",
                 "netlog-report.service", "netlog-report.timer"):
        assert (NETLOG / name).is_file(), name
        assert name in script or name.startswith("netlog-"), name
    for unit in ("netlog-conntrack.service", "netlog-dns.service"):
        assert unit in nl.SERVICES and unit in script
    # The conf is read with grep, never sourced: a Teams URL holds '&'.
    assert '. "$ETC/netlog.conf"' not in script
    # Host tooling only: kept out of the app's Docker image.
    assert "ops/" in (ROOT / ".dockerignore").read_text().split()
