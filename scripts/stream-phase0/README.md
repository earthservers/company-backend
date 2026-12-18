# Streaming Phase 0: self-hosted spike on the VPS

Goal: prove the self-hosted path on the Contabo Cloud VPS 50 before any
Phase 2 code, and record real numbers:

1. Insta360 X6 → RTMP → LiveKit Ingress → stage room. Measure the delay.
2. One Room Composite Egress of the stage room → MediaMTX (`stage/mix`).
3. CPU (htop and per container) and bandwidth for each step.

Plan: "Company live streaming plan" artifact (revised 17 Dec 2026).

## What Phase 0 changes

| File | Change |
|---|---|
| `compose.yml` | LiveKit UDP: `7882/udp` (one mux port) replaces `50000-50020/udp` |
| `livekit.example.yml` | `rtc.udp_port: 7882`, no port range, `ingress.rtmp_base_url` |
| `compose.media.yml` | New, separate compose project `company-media`: ingress, egress, mediamtx on the main stack's network |
| `mediamtx.template.yml` | New: RTMP and HLS only, password auth, one path `stage/mix` |
| `.env.example` | New vars: `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`, `MEDIAMTX_PUBLISH_PASS`, `MEDIAMTX_READ_PASS` |
| `scripts/stream-phase0/phase0.py` | Test helper (stdlib Python; nothing to install) |

No Rust changes. The Docker build copies only `crates/` and the Cargo files, so
the push reuses the cached image, and delta, bonfire and voice-ingress keep running.
Only the `livekit` container is recreated, because its ports change.

### Current code checked against the test

| Location | What it does | Blocks Phase 0? |
|---|---|---|
| `compose.yml:47` | Publishes only UDP 50000–50020 | **Yes, fixed.** About 21 UDP connections, and `rtc.udp_port` needs its own port |
| `voice-ingress api.rs:186` | Looks up every participant as a Company user | No. The test room `stage:phase0` isn't a channel ID, so `as_channel` fails first (`api.rs:64/119/184`) with a 404, which LiveKit doesn't retry. No voice state is written. Phase 2 fix |
| `voice-ingress api.rs:203` | Resolution cap on camera-source tracks | No, same reason (never reached). The rehearsal confirmed that the ingress publishes a **CAMERA** track at 1920×1080, so this *would* kick the X6 once the stage room uses a real channel ID. Phase 2 fix |
| `delta voice_join.rs:207` | `raise_if_in_voice` also blocks viewer joins | No. Test viewers use tokens from `phase0.py`, not Delta. Phase 2 fix |

Expect 404 lines for `stage:phase0` in the voice-ingress logs during the test.
They are harmless.

### Rehearsed locally (17 Dec 2026, podman, same images and the same compose config)

Ran LiveKit 1.14.1, Ingress, Egress and MediaMTX 1.22.1 from `compose.media.yml`,
with an ffmpeg 1080p30 test pattern standing in for the X6:

- RTMP → Ingress → `stage:phase0`: participant `kind=INGRESS`, H.264 with 3
  simulcast layers (1080p at 3.5 Mbps, 540p, 270p) plus Opus.
- Room Composite Egress → `rtmp://mediamtx:1935/stage/mix?user=egress&pass=…`:
  ACTIVE, 1920×1080 H.264 at about 30 fps plus AAC, about 4.8 Mbps into MediaMTX.
- MediaMTX auth: anonymous, a wrong password and the publish user all get 401
  on HLS; the viewer gets 200; unknown paths are refused. The container refuses to start if a
  password is missing or not hex.
- Not tested locally: the Docker bridge → public IP loop (below), delay
  with the real camera over LTE, and CPU on the VPS.

## 1. Server prep (Marius, by hand, as your admin user)

Run nothing here until the diff has been reviewed.

```bash
# a) Back up and edit livekit.yaml
sudo cp /home/company/app/livekit.yaml /home/company/app/livekit.yaml.bak-phase0
sudo -u company nano /home/company/app/livekit.yaml
```

In `rtc:`, delete `port_range_start` and `port_range_end` and add `udp_port: 7882`.
Keep `tcp_port: 7881`, `use_external_ip: true` and the `turn:` block as they are.
Add the top-level `ingress:` block:

```yaml
rtc:
  tcp_port: 7881
  udp_port: 7882
  use_external_ip: true
ingress:
  rtmp_base_url: rtmp://voice.company.earthservers.net:1935/x
```

```bash
# b) Add the media-stack secrets to .env
sudo -u company bash -c 'cd ~/app && printf "\n# streaming media stack (compose.media.yml)\nLIVEKIT_API_KEY=worldwide\nLIVEKIT_API_SECRET=PASTE_SAME_AS_livekit.yaml_keys.worldwide\nMEDIAMTX_PUBLISH_PASS=%s\nMEDIAMTX_READ_PASS=%s\n" "$(openssl rand -hex 24)" "$(openssl rand -hex 24)" >> .env'
sudo -u company nano /home/company/app/.env     # paste the real LIVEKIT_API_SECRET
```

```bash
# c) Network name of the main stack (expect app_internal)
docker network ls --filter name=internal
#    if it isn't app_internal: add COMPANY_DOCKER_NETWORK=<name> to .env

# d) ufw. Docker-published ports are reachable from the internet whatever ufw
#    says, but ingress/egress reach LiveKit through the VPS's OWN public IP,
#    and that loop goes through the host's INPUT chain, where ufw applies.
sudo ufw allow 7882/udp comment 'LiveKit WebRTC UDP mux'
sudo ufw allow 7881/tcp comment 'LiveKit ICE/TCP'
#    if an old rule exists: sudo ufw delete allow 50000:50020/udp
#    Contabo panel firewall (if enabled): allow 7882/udp, 7881/tcp, 1935/tcp
```

Order matters: edit `livekit.yaml` **before** the push. The push recreates
`livekit`, which then reads the new file. If compose deploys first, LiveKit
advertises ports that are no longer published, and clients fall back to TCP.

## 2. Deploy (only after the go-ahead)

Pick a time when nobody is on a public stream: recreating `livekit` drops
LiveKit sessions for a few seconds. P2P voice is unaffected.

```bash
# workstation
cd Company/workingdir/stoatchat-build
git log --oneline production/main..main          # should list only the Phase 0 commit
git push production main                         # hook: docker compose up -d --build --remove-orphans
```

```bash
# VPS, as company
sudo -iu company
cd ~/app
docker compose ps livekit                        # Ports: 7882/udp, no 50000-50020
docker compose -f compose.media.yml up -d
docker compose -f compose.media.yml logs --tail 30
python3 scripts/stream-phase0/phase0.py preflight
```

`preflight` must end with "All checks passed". Copy the image digests it prints
into the results.

## 3. Tests

Use two SSH sessions: one runs `measure` while the other drives the test.
Run all commands as `company` in `~/app`; `P` is shorthand:

```bash
P="python3 scripts/stream-phase0/phase0.py"
```

**Delay method.** Put a millisecond clock in front of the X6 (a phone
stopwatch, or a laptop running
`while :; do printf '\r%s' "$(date +%T.%3N)"; sleep 0.03; done` in a large
font). Put the viewer window beside the same clock, and photograph both with
another phone. Delay = clock − clock in the video. Take 3 photos and use the
median.

**X6 settings.** Use a flat view (not 360°), 1080p30, 4–6 Mbps, and a 2 s
keyframe interval if the app offers it. Stream over the phone hotspot (LTE),
the way it will run live.

### T0: baseline (nothing streaming)

```bash
$P measure --label baseline --minutes 2
```

### T1: X6 → Ingress → stage room, with viewers

```bash
$P ingress                    # prints the RTMP URL + stream key for the X6 app
#   start streaming from the X6 (custom RTMP, full URL as printed)
$P participants               # x6:phase0 kind=INGRESS, VIDEO CAMERA 1920x1080 + layers
$P token --name laptop        # open the link in a browser (LiveKit's hosted test client)
$P token --name phone         # one link per device
$P measure --label "x6+2viewers" --minutes 5
```

Record the delay (3 photos). Optional: pull the hotspot for about 10 s and
restore it. Note how long the picture takes to come back, and whether the
viewers recover on their own.

### T2: + Room Composite Egress → MediaMTX

```bash
$P egress-start               # default: layout grid, H264_1080P_30
sleep 15
$P egress-status              # EGRESS_ACTIVE, stream ACTIVE
$P mix-check                  # tracks H264 + AAC, ~4–6 Mbps, ffprobe 1920x1080
$P measure --label "x6+2viewers+egress" --minutes 10
```

Mix delay: tunnel HLS to your workstation, then measure with the clock method
(it adds HLS buffering, so expect several seconds more than T1):

```bash
ssh -L 8888:127.0.0.1:8888 <admin-user>@voice.company.earthservers.net
# browser: http://localhost:8888/stage/mix   user: viewer   pass: MEDIAMTX_READ_PASS from .env
```

**htop.** During T2, run `htop` (sort by CPU with F6), photograph it, and take a
`docker stats --no-stream`. If a container sits at its cap (`ingress` or
`egress` at 600%, `mediamtx` at 200%), it is being throttled. Note that next to the delay.

Optional T3: `$P ingress --recreate --preset H264_720P_30FPS_3_LAYERS` (this
gives a new key, so re-enter it in the X6), then repeat T1 to compare ingress CPU.

### Cleanup

```bash
$P cleanup                                   # stops egresses, deletes the test ingress + key
docker compose -f compose.media.yml down     # optional: stop the media stack
```

## 4. Results (fill in)

| Run | Delay (median) | Host CPU avg / max | ingress | egress | livekit | NIC in | NIC out |
|---|---|---|---|---|---|---|---|
| T0 baseline | — | | — | — | | | |
| T1 X6 + 2 viewers | WebRTC: | | | — | | | |
| T2 + egress | WebRTC: · HLS mix: | | | | | | |

`measure` appends each summary to `~/stream-phase0/summary.txt` (CSV per run
alongside). Also record: image digests, X6 settings, LTE signal, and anything
odd in `docker compose -f compose.media.yml logs`.

Suggested go/no-go for Phase 1: X6 visible over LTE with a delay of 2 s or less;
the egress holds ACTIVE for 10 min without drops; and during T2 the host keeps
at least 8 vCPU idle (room for chat, the delay/BRB stage and the relays).

## 5. Troubleshooting

- **Ingress shows ENDPOINT_PUBLISHING but the room has no tracks, or egress
  fails with ICE / "could not connect".** The container → public-IP loop is
  blocked. Check ufw (step 1d) and
  `docker compose -f compose.media.yml logs ingress egress | grep -i ice`.
  The fallback is LiveKit's documented layout: run `ingress` and `egress` with
  `network_mode: host`, `ws_url: ws://127.0.0.1:7880`, and Redis published on
  loopback in `compose.yml` (`127.0.0.1:6380:6379`, not 6379, which
  EarthSocial's host Redis uses). Publishing Redis recreates KeyDB, which
  drops in-memory voice state, so do it when nobody is in voice.
- **Egress FAILED with `NetStream.Publish.Unauthorized`.** `.env` changed
  after mediamtx started:
  `docker compose -f compose.media.yml up -d --force-recreate mediamtx`.
- **mediamtx exits with "must be set and hex-only".** Regenerate the
  passwords with `openssl rand -hex 24`.
- **`egress-start` returns 503 / "no response from servers".** Egress isn't
  connected to Redis, or its CPU check refused the job. See
  `docker compose -f compose.media.yml logs egress`.
- **404s for `stage:phase0` in voice-ingress or LiveKit webhook logs.** Expected (see above).

## 6. Rollback

```bash
docker compose -f compose.media.yml down
sudo cp /home/company/app/livekit.yaml.bak-phase0 /home/company/app/livekit.yaml
# workstation: git revert <phase0 commit> && git push production main
```

After Phase 0: pin the image digests in `compose.media.yml`, and update
DEPLOY.md section D5, which still says `.env` has exactly five vars.
