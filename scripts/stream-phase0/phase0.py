#!/usr/bin/env python3
"""Phase 0 streaming spike helper (stdlib only, nothing to install).

Run on the VPS as the `company` user from /home/company/app:

    python3 scripts/stream-phase0/phase0.py <command> [options]

  preflight      check config, ports, containers and API access
  ingress        create (or show) the RTMP ingress for the X6
  token          print a watch-only viewer link for the stage room
  participants   list who is in the stage room, with track sizes
  egress-start   start one Room Composite Egress -> MediaMTX stage/mix
  egress-status  show egresses for the stage room
  egress-stop    stop every active egress in the stage room
  mix-check      is MediaMTX receiving the mix? codec, size, bitrate
  measure        sample host CPU, NIC bandwidth and per-container CPU to CSV
  cleanup        stop egresses and delete the Phase 0 ingress

Secrets are read from .env next to compose.yml and never printed, except the
RTMP stream key (you need it for the camera) and the viewer token in the link.
The test room is `stage:phase0`. It is not a Company channel ID, so the
voice-ingress webhook rejects its events with a 404 at the channel lookup and
writes no voice state.
"""
import argparse
import base64
import hashlib
import hmac
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

APP_DIR = Path(os.environ.get("APP_DIR", Path(__file__).resolve().parents[2]))
LK_API = os.environ.get("LK_API", "http://127.0.0.1:7880")
LK_PUBLIC_WS = os.environ.get("LK_PUBLIC_WS", "wss://voice.company.earthservers.net")
RTMP_FALLBACK = "rtmp://voice.company.earthservers.net:1935/x"
ROOM = "stage:phase0"
X6_IDENTITY = "x6:phase0"
INGRESS_NAME = "x6-phase0"
MIX_PATH = "stage/mix"
OUT_DIR = Path.home() / "stream-phase0"
MEDIA_PROJECT = "company-media"


# --- small helpers -----------------------------------------------------------

def die(msg):
    print(f"error: {msg}", file=sys.stderr)
    sys.exit(1)


def read_env():
    path = APP_DIR / ".env"
    if not path.is_file():
        die(f"{path} not found (set APP_DIR if the app lives elsewhere)")
    vals = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
            val = val[1:-1]
        vals[key.strip()] = val
    return vals


def need(env, key):
    val = env.get(key, "")
    if not val or val == "CHANGE_ME":
        die(f"{key} is not set in {APP_DIR / '.env'} (see .env.example)")
    return val


def field(d, key, default=None):
    """Read a protobuf JSON field whether the server sent snake_case or camelCase."""
    if key in d:
        return d[key]
    camel = re.sub(r"_([a-z])", lambda m: m.group(1).upper(), key)
    return d.get(camel, default)


def b64url(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def make_token(env, video, identity="phase0-script", ttl=600, name=None):
    """HS256 LiveKit access token, signed in-process (the secret never hits argv)."""
    now = int(time.time())
    claims = {"iss": need(env, "LIVEKIT_API_KEY"), "sub": identity,
              "nbf": now - 10, "exp": now + ttl, "video": video}
    if name:
        claims["name"] = name
    head = b64url(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    body = b64url(json.dumps(claims, separators=(",", ":")).encode())
    sig = hmac.new(need(env, "LIVEKIT_API_SECRET").encode(), f"{head}.{body}".encode(),
                   hashlib.sha256).digest()
    return f"{head}.{body}.{b64url(sig)}"


def twirp(env, service, method, body, video, fatal=True):
    """Call the LiveKit server API (Twirp JSON) on the loopback port."""
    req = urllib.request.Request(
        f"{LK_API}/twirp/livekit.{service}/{method}",
        data=json.dumps(body).encode(), method="POST",
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + make_token(env, video)})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as err:
        msg = f"{service}/{method}: HTTP {err.code} {err.read().decode(errors='replace')[:400]}"
    except urllib.error.URLError as err:
        msg = f"can't reach LiveKit at {LK_API}: {err.reason}"
    if fatal:
        die(msg)
    raise RuntimeError(msg)


def run(cmd, check=False, timeout=60):
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as err:
        if check:
            die(f"{' '.join(cmd[:4])}…: {err}")
        return 1, "", str(err)
    if check and res.returncode != 0:
        die(f"{' '.join(cmd[:4])}… failed: {res.stderr.strip()[:400]}")
    return res.returncode, res.stdout, res.stderr


def media(*args):
    return ["docker", "compose", "-f", str(APP_DIR / "compose.media.yml"), *args]


INGRESS_GRANT = {"ingressAdmin": True}
EGRESS_GRANT = {"roomRecord": True}
ROOM_GRANT = {"roomAdmin": True, "room": ROOM}


def phase0_ingresses(env):
    res = twirp(env, "Ingress", "ListIngress", {"room_name": ROOM}, INGRESS_GRANT)
    return [i for i in field(res, "items", []) if field(i, "name") == INGRESS_NAME]


def active_egresses(env):
    res = twirp(env, "Egress", "ListEgress", {"room_name": ROOM, "active": True}, EGRESS_GRANT)
    return field(res, "items", [])


# --- commands ----------------------------------------------------------------

def cmd_preflight(args):
    fails = 0

    def report(ok, what, detail=""):
        nonlocal fails
        tag = {True: "ok  ", False: "FAIL", None: "warn"}[ok]
        if ok is False:
            fails += 1
        print(f"[{tag}] {what}{(' — ' + detail) if detail else ''}")

    for name in ("compose.yml", "compose.media.yml", "mediamtx.template.yml", ".env", "livekit.yaml"):
        report((APP_DIR / name).is_file(), f"{name} present in {APP_DIR}")

    env = read_env()
    for key in ("LIVEKIT_API_KEY", "LIVEKIT_API_SECRET", "MEDIAMTX_PUBLISH_PASS", "MEDIAMTX_READ_PASS"):
        val = env.get(key, "")
        report(bool(val) and val != "CHANGE_ME", f".env {key} set")
    for key in ("MEDIAMTX_PUBLISH_PASS", "MEDIAMTX_READ_PASS"):
        val = env.get(key, "")
        if val and val != "CHANGE_ME":
            report(bool(re.fullmatch(r"[0-9a-f]{16,}", val)), f".env {key} is hex (16+ chars)",
                   "generate with: openssl rand -hex 24")

    lk_yaml = APP_DIR / "livekit.yaml"
    if lk_yaml.is_file():
        text = "\n".join(l for l in lk_yaml.read_text().splitlines() if not l.lstrip().startswith("#"))
        report(bool(re.search(r"^\s+udp_port:\s*7882\b", text, re.M)), "livekit.yaml rtc.udp_port: 7882")
        report(not re.search(r"^\s+port_range_(start|end):", text, re.M),
               "livekit.yaml has no port_range_start/end", "udp_port is ignored while a range is set")
        report(bool(re.search(r"^ingress:\s*$", text, re.M) and "rtmp_base_url" in text) or None,
               "livekit.yaml ingress.rtmp_base_url", "optional: without it the API returns no RTMP URL")
        key = env.get("LIVEKIT_API_KEY", "")
        m = re.search(rf"^\s+{re.escape(key)}:\s*['\"]?([^'\"\s]+)", text, re.M) if key else None
        report(bool(m) and m.group(1) == env.get("LIVEKIT_API_SECRET"),
               f"livekit.yaml keys.{key or '?'} matches LIVEKIT_API_SECRET in .env")

    code, out, _ = run(["docker", "ps", "--filter", "label=com.docker.compose.service=livekit",
                        "--format", "{{.Names}}\t{{.Ports}}"])
    lk_line = next((l for l in out.splitlines() if l.strip()), "")
    report(bool(lk_line), "livekit container running", lk_line.split("\t")[0] if lk_line else "")
    report("7882->7882/udp" in lk_line, "livekit publishes 7882/udp",
           "push the compose.yml change" if lk_line and "7882" not in lk_line else "")

    net = env.get("COMPANY_DOCKER_NETWORK") or "app_internal"
    code, _, err = run(["docker", "network", "inspect", net])
    report(code == 0, f"docker network {net} exists",
           "" if code == 0 else "set COMPANY_DOCKER_NETWORK in .env; see: docker network ls")

    code, out, _ = run(["docker", "ps", "-a", "--filter", f"label=com.docker.compose.project={MEDIA_PROJECT}",
                        "--format", '{{.Label "com.docker.compose.service"}}\t{{.Status}}'])
    status = dict(l.split("\t", 1) for l in out.splitlines() if "\t" in l)
    for svc in ("ingress", "egress", "mediamtx"):
        st = status.get(svc, "not created")
        report(st.startswith("Up"), f"media stack: {svc}", st)

    try:
        twirp(env, "Ingress", "ListIngress", {}, INGRESS_GRANT, fatal=False)
        report(True, f"LiveKit API at {LK_API} accepts our token")
    except RuntimeError as err:
        report(False, "LiveKit API", str(err))

    code, out, err = run(media("exec", "-T", "mediamtx", "wget", "-qO-",
                               "http://127.0.0.1:9997/v3/paths/list"))
    report(code == 0 and out.strip().startswith("{"), "MediaMTX API answers (via exec)",
           (err or out).strip()[:200] if code else "")

    code, out, _ = run(media("logs", "--since", "15m", "--no-color", "ingress", "egress", "mediamtx"))
    bad = [l for l in out.splitlines() if re.search(r"\b(error|fatal|panic)\b", l, re.I)]
    report(None if bad else True, "no errors in media stack logs (last 15 min)",
           f"{len(bad)} line(s); last: {bad[-1][:200]}" if bad else "")

    print("\nImage digests (record these; pin them once Phase 0 passes):")
    for img in ("livekit/livekit-server:latest", "livekit/ingress:latest",
                "livekit/egress:latest", "bluenviron/mediamtx:1-ffmpeg"):
        code, out, _ = run(["docker", "image", "inspect", "--format", "{{index .RepoDigests 0}}", img])
        print(f"  {img:32} {out.strip() if code == 0 else '(not pulled)'}")

    print(f"\n{'All checks passed.' if not fails else f'{fails} check(s) failed.'}")
    sys.exit(1 if fails else 0)


def cmd_ingress(args):
    env = read_env()
    existing = phase0_ingresses(env)
    if existing and args.recreate:
        for ing in existing:
            twirp(env, "Ingress", "DeleteIngress", {"ingress_id": field(ing, "ingress_id")}, INGRESS_GRANT)
            print(f"deleted {field(ing, 'ingress_id')}")
        existing = []
    if existing:
        ing = existing[0]
        print("Phase 0 ingress already exists (use --recreate for a new key or preset).")
    else:
        body = {"input_type": "RTMP_INPUT", "name": INGRESS_NAME, "room_name": ROOM,
                "participant_identity": X6_IDENTITY, "participant_name": "Insta360 X6 (phase 0)",
                "video": {"preset": args.preset}}
        ing = twirp(env, "Ingress", "CreateIngress", body, INGRESS_GRANT)
        print("Created the Phase 0 ingress.")
    base = field(ing, "url") or RTMP_FALLBACK
    key = field(ing, "stream_key")
    state = field(field(ing, "state", {}) or {}, "status", "ENDPOINT_INACTIVE")
    print(f"  ingress id : {field(ing, 'ingress_id')}")
    print(f"  room       : {ROOM}   identity: {X6_IDENTITY}")
    print(f"  status     : {state}")
    print(f"  server URL : {base}")
    print(f"  stream key : {key}")
    print(f"  X6 'custom RTMP' full URL:\n    {base.rstrip('/')}/{key}")
    print("Treat the key like a password; `cleanup` deletes this ingress and its key.")


def cmd_token(args):
    env = read_env()
    ident = f"viewer-{args.name}"
    video = {"room": ROOM, "roomJoin": True, "canSubscribe": True,
             "canPublish": False, "canPublishData": False}
    tok = make_token(env, video, identity=ident, ttl=args.minutes * 60, name=ident)
    link = ("https://meet.livekit.io/custom?liveKitUrl=" + urllib.parse.quote(LK_PUBLIC_WS, safe="")
            + "&token=" + tok)
    print(f"Watch-only viewer '{ident}' for {ROOM}, join within {args.minutes} min:\n\n{link}\n")
    print("The link carries the token to meet.livekit.io (LiveKit's hosted test client).")
    print("Make one per browser/device; reusing an identity kicks the earlier session.")


def cmd_participants(args):
    env = read_env()
    try:
        res = twirp(env, "RoomService", "ListParticipants", {"room": ROOM}, ROOM_GRANT, fatal=False)
    except RuntimeError as err:
        die(f"{err}\n(the room exists only while someone, e.g. the X6 ingress, is in it)")
    parts = field(res, "participants", [])
    if not parts:
        print(f"{ROOM}: empty")
    for p in parts:
        print(f"{field(p, 'identity')}  kind={field(p, 'kind', 'STANDARD')}  state={field(p, 'state', '?')}")
        for t in field(p, "tracks", []):
            size = f"{field(t, 'width', 0)}x{field(t, 'height', 0)}" if field(t, "type") == "VIDEO" else ""
            layers = ", ".join(f"{field(l, 'width', 0)}x{field(l, 'height', 0)}"
                               f"@{int(field(l, 'bitrate', 0)) // 1000}k" for l in field(t, "layers", []))
            print(f"    {field(t, 'type', '?'):5} {field(t, 'source', '?'):10} {field(t, 'mime_type', ''):12} "
                  f"{size} {('layers ' + layers) if layers else ''}".rstrip())


def cmd_egress_start(args):
    env = read_env()
    running = active_egresses(env)
    if running and not args.force:
        die(f"{len(running)} egress(es) already active in {ROOM}; `egress-stop` first or pass --force")
    url = f"rtmp://mediamtx:1935/{MIX_PATH}?user=egress&pass={need(env, 'MEDIAMTX_PUBLISH_PASS')}"
    body = {"room_name": ROOM, "layout": args.layout, "preset": args.preset,
            "stream_outputs": [{"protocol": "RTMP", "urls": [url]}]}
    info = twirp(env, "Egress", "StartRoomCompositeEgress", body, EGRESS_GRANT)
    print(f"egress {field(info, 'egress_id')}: {field(info, 'status', 'EGRESS_STARTING')}")
    print(f"  room composite of {ROOM}, layout={args.layout}, preset={args.preset}")
    print(f"  output rtmp://mediamtx:1935/{MIX_PATH} (password hidden)")
    print("Give it ~10 s, then: egress-status and mix-check.")


def cmd_egress_status(args):
    env = read_env()
    res = twirp(env, "Egress", "ListEgress", {"room_name": ROOM}, EGRESS_GRANT)
    # The server doesn't return them in time order.
    items = sorted(field(res, "items", []), key=lambda e: int(field(e, "started_at", 0) or 0))
    if not items:
        print(f"no egresses for {ROOM}")
    for e in items[-args.last:]:
        started = int(field(e, "started_at", 0) or 0) // 1_000_000_000
        line = f"{field(e, 'egress_id')}  {field(e, 'status', '?')}"
        if started:
            line += f"  started {time.strftime('%H:%M:%S', time.localtime(started))}"
        print(line)
        if field(e, "error"):
            print(f"    error: {field(e, 'error')}")
        for s in field(e, "stream_results", []):
            print(f"    stream {field(s, 'status', '?')}  {field(s, 'error', '')}".rstrip())


def cmd_egress_stop(args):
    env = read_env()
    running = active_egresses(env)
    if not running:
        print(f"no active egress in {ROOM}")
    for e in running:
        twirp(env, "Egress", "StopEgress", {"egress_id": field(e, "egress_id")}, EGRESS_GRANT)
        print(f"stopped {field(e, 'egress_id')}")


def mix_path_info():
    code, out, err = run(media("exec", "-T", "mediamtx", "wget", "-qO-",
                               "http://127.0.0.1:9997/v3/paths/list"))
    if code != 0:
        die(f"MediaMTX API via exec failed: {(err or out).strip()[:300]}")
    items = json.loads(out).get("items", [])
    return next((i for i in items if i.get("name") == MIX_PATH), None)


def cmd_mix_check(args):
    a = mix_path_info()
    if not a or not (a.get("ready") or a.get("available") or a.get("online")):
        die(f"MediaMTX path {MIX_PATH} has no publisher. Check egress-status and "
            "`docker compose -f compose.media.yml logs egress mediamtx`.")
    time.sleep(5)
    b = mix_path_info() or a
    rate = (b.get("bytesReceived", 0) - a.get("bytesReceived", 0)) * 8 / 5 / 1e6
    print(f"{MIX_PATH}: publishing since {a.get('readyTime') or a.get('availableTime') or '?'}")
    print(f"  tracks   : {a.get('tracks')}")
    print(f"  inbound  : {rate:.2f} Mbps (5 s average)")
    print(f"  readers  : {len(b.get('readers', []))}")
    code, out, err = run(media("exec", "-T", "mediamtx", "ffprobe", "-v", "error", "-show_entries",
                               "stream=codec_type,codec_name,profile,width,height,avg_frame_rate,"
                               "sample_rate,channels", "-of", "compact=p=0",
                               f"rtmp://127.0.0.1:1935/{MIX_PATH}"), timeout=30)
    print("  ffprobe  :")
    for line in (out or err).strip().splitlines():
        print(f"    {line}")


def cpu_sample():
    with open("/proc/stat") as f:
        vals = [int(x) for x in f.readline().split()[1:9]]
    return sum(vals), vals[3] + vals[4]


def nic_sample(iface):
    with open("/proc/net/dev") as f:
        for line in f:
            name, _, rest = line.partition(":")
            if name.strip() == iface:
                cols = rest.split()
                return int(cols[0]), int(cols[8])
    die(f"interface {iface} not found in /proc/net/dev")


def default_iface():
    _, out, _ = run(["ip", "route", "show", "default"])
    words = out.split()
    return words[words.index("dev") + 1] if "dev" in words else "eth0"


def cmd_measure(args):
    iface = args.iface or default_iface()
    ncpu = os.cpu_count() or 1
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    label = re.sub(r"[^A-Za-z0-9_.-]+", "-", args.label)
    csv_path = OUT_DIR / f"{label}-{stamp}.csv"
    pattern = re.compile(args.containers)
    print(f"Sampling every {args.interval}s for {args.minutes} min on {iface} ({ncpu} CPUs) → {csv_path}")
    print("Ctrl-C stops early and still writes the summary.")
    series = {}

    def add(metric, name, val):
        series.setdefault((metric, name), []).append(val)
        out.write(f"{time.strftime('%H:%M:%S')},{metric},{name},{val:.2f}\n")

    end = time.time() + args.minutes * 60
    c0, n0, t0 = cpu_sample(), nic_sample(iface), time.time()
    with open(csv_path, "w") as out:
        out.write("time,metric,name,value\n")
        try:
            while time.time() < end:
                time.sleep(args.interval)
                _, stats, _ = run(["docker", "stats", "--no-stream", "--format", "{{json .}}"], timeout=30)
                c1, n1, t1 = cpu_sample(), nic_sample(iface), time.time()
                dt = max(t1 - t0, 0.001)
                busy = 1 - (c1[1] - c0[1]) / max(c1[0] - c0[0], 1)
                add("host_cpu_pct", "all", busy * 100)
                add("nic_rx_mbps", iface, (n1[0] - n0[0]) * 8 / dt / 1e6)
                add("nic_tx_mbps", iface, (n1[1] - n0[1]) * 8 / dt / 1e6)
                for line in stats.splitlines():
                    try:
                        s = json.loads(line)
                    except ValueError:
                        continue
                    if pattern.search(s.get("Name", "")):
                        add("container_cpu_pct", s["Name"], float(s.get("CPUPerc", "0%").rstrip("%") or 0))
                out.flush()
                c0, n0, t0 = c1, n1, t1
        except KeyboardInterrupt:
            print("\nstopped early")

    def stat(metric, name):
        v = series.get((metric, name), [])
        return (sum(v) / len(v), max(v), len(v)) if v else (0, 0, 0)

    lines = [f"== {args.label}  ({stamp}, {ncpu} CPUs, NIC {iface})"]
    avg, mx, n = stat("host_cpu_pct", "all")
    lines.append(f"host CPU      avg {avg:5.1f}%  max {mx:5.1f}%   = {avg * ncpu / 100:.1f} / "
                 f"{mx * ncpu / 100:.1f} cores   ({n} samples)")
    for metric, word in (("nic_rx_mbps", "in "), ("nic_tx_mbps", "out")):
        avg, mx, _ = stat(metric, iface)
        lines.append(f"NIC {word}       avg {avg:6.1f} Mbps   max {mx:6.1f} Mbps")
    lines.append("container CPU (100% = 1 core)          avg      max")
    for (metric, name) in sorted(k for k in series if k[0] == "container_cpu_pct"):
        avg, mx, _ = stat(metric, name)
        lines.append(f"  {name:36} {avg:6.0f}%  {mx:6.0f}%")
    summary = "\n".join(lines)
    print("\n" + summary)
    with open(OUT_DIR / "summary.txt", "a") as f:
        f.write(summary + "\n\n")
    print(f"\nappended to {OUT_DIR / 'summary.txt'}; raw samples in {csv_path}")


def cmd_cleanup(args):
    cmd_egress_stop(args)
    env = read_env()
    for ing in phase0_ingresses(env):
        twirp(env, "Ingress", "DeleteIngress", {"ingress_id": field(ing, "ingress_id")}, INGRESS_GRANT)
        print(f"deleted ingress {field(ing, 'ingress_id')} (its stream key no longer works)")
    print("Media containers keep running; stop them with: docker compose -f compose.media.yml down")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("preflight").set_defaults(fn=cmd_preflight)
    p = sub.add_parser("ingress")
    p.add_argument("--preset", default="H264_1080P_30FPS_3_LAYERS",
                   help="ingress transcode preset, e.g. H264_720P_30FPS_3_LAYERS")
    p.add_argument("--recreate", action="store_true", help="delete and recreate (new stream key)")
    p.set_defaults(fn=cmd_ingress)
    p = sub.add_parser("token")
    p.add_argument("--name", default=str(int(time.time()) % 100000))
    p.add_argument("--minutes", type=int, default=60)
    p.set_defaults(fn=cmd_token)
    sub.add_parser("participants").set_defaults(fn=cmd_participants)
    p = sub.add_parser("egress-start")
    p.add_argument("--layout", default="grid")
    p.add_argument("--preset", default="H264_1080P_30", help="e.g. H264_720P_30, H264_1080P_60")
    p.add_argument("--force", action="store_true")
    p.set_defaults(fn=cmd_egress_start)
    p = sub.add_parser("egress-status")
    p.add_argument("--last", type=int, default=5)
    p.set_defaults(fn=cmd_egress_status)
    sub.add_parser("egress-stop").set_defaults(fn=cmd_egress_stop)
    sub.add_parser("mix-check").set_defaults(fn=cmd_mix_check)
    p = sub.add_parser("measure")
    p.add_argument("--label", required=True, help="e.g. baseline, ingress+viewers, ingress+egress")
    p.add_argument("--minutes", type=float, default=5)
    p.add_argument("--interval", type=float, default=5)
    p.add_argument("--iface", help="public NIC (default: the default-route interface)")
    p.add_argument("--containers", default=r"livekit|ingress|egress|mediamtx|delta",
                   help="regex of container names to record")
    p.set_defaults(fn=cmd_measure)
    sub.add_parser("cleanup").set_defaults(fn=cmd_cleanup)
    args = ap.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
