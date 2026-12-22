"""Which sound packets really pass? Run as root inside WSL during one call: python3 scripts/rtp-watch.py 185.98.113. [minutes]
Prints the first packets, then one line per second and direction; ends 8 s after the last packet."""
import socket, struct, sys, time
net, limit = sys.argv[1], 60 * float(sys.argv[2] if len(sys.argv) > 2 else 20)
s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.ntohs(3)); s.settimeout(0.5)
t0 = first = last = None; start = time.time(); sec, n, shown = {}, 0, {}
def flush():
    for k, v in sorted(sec.items()): print(f"{k[0]:4d}s {' '.join(map(str, k[1:]))} x{v[0]} bytes {v[1]} peak {v[2]}", flush=True)
    sec.clear()
while time.time() - start < limit:
    now = time.time()
    if last and now - last > 8: break
    try: p, a = s.recvfrom(4096)
    except socket.timeout: flush(); continue
    if len(p) < 42 or p[12:14] != b"\x08\x00": continue
    h = 14 + (p[14] & 15) * 4; src, dst = socket.inet_ntoa(p[26:30]), socket.inet_ntoa(p[30:34])
    if not (src.startswith(net) or dst.startswith(net)): continue
    now = time.time()
    if p[23] == 1:
        print(f"ICMP {a[0]} {src}>{dst} type {p[h]} code {p[h+1]}", flush=True); continue
    if p[23] != 17: continue
    sp, dp = struct.unpack(">HH", p[h:h + 4])
    if 5060 in (sp, dp): continue
    first = first or now; last = now
    k = (a[0], "out" if a[2] == 4 else "in", f"{src}:{sp}>{dst}:{dp}")
    pay = p[h + 20:]; peak = max((abs((lambda x: (((x & 15) << 4) + 8 if not (x & 112) else (((x & 15) << 4) + 264) << (((x >> 4) & 7) - 1)))((b ^ 0x55) & 127)) for b in pay[:160]), default=0)
    if shown.get(k, 0) < 3:
        shown[k] = shown.get(k, 0) + 1
        print(f"{now - first:7.3f} {' '.join(k)} len {len(p) - h - 8} pt {p[h + 9] & 127} ssrc {p[h + 16:h + 20].hex()} peak {peak}", flush=True)
    if sec and next(iter(sec))[0] != int(now - first): flush()
    v = sec.setdefault((int(now - first),) + k, [0, 0, 0]); v[0] += 1; v[1] += len(pay); v[2] = max(v[2], peak)
flush(); print("end", flush=True)
