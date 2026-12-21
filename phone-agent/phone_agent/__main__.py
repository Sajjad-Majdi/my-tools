"""CLI: python -m phone_agent <command>."""
from __future__ import annotations

import argparse
import sys

from . import config as C

STUBS = ("up", "down", "show", "sip-trace", "analyze")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="pa", description="Phone agent")
    ap.add_argument("--config", help="path to config.toml (default local/config.toml)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    pr = sub.add_parser("probe", help="SIP probe steps (spec 2.3)")
    pr.add_argument("step", choices=("secret", "dns", "options", "challenge", "fetch",
                                     "register", "unregister", "ghost"))
    pr.add_argument("--expires", type=int, default=60, help="register: binding lifetime in s")
    pr.add_argument("--auth-user", help="digest username (one form per day)")
    pr.add_argument("--listen", type=float, help="register: seconds to listen for INVITEs")

    c = sub.add_parser("call", help="place one outbound call")
    c.add_argument("number")
    c.add_argument("--agent", required=True)
    c.add_argument("--task", default="")
    c.add_argument("--max-min", type=int)

    lp = sub.add_parser("live-probe", help="stream a WAV to the model and log every event (no phone line)")
    lp.add_argument("wav")
    lp.add_argument("--prompt", default="")

    st = sub.add_parser("selftest", help="no SIP: Asterisk Local channel bridged to the model")
    st.add_argument("--agent", default="demo-fa")
    st.add_argument("--sound", default="hello-world")

    an = sub.add_parser("answer", help="always-on: stay registered, answer incoming calls, accept call requests")
    an.add_argument("--agent", help="agent for incoming calls (default answer.agent)")
    sub.add_parser("status", help="state of the running answer daemon")

    cl = sub.add_parser("calls", help="list recent calls")
    cl.add_argument("-n", type=int, default=10)

    for name in STUBS:
        s = sub.add_parser(name, help="not built yet")
        s.add_argument("rest", nargs=argparse.REMAINDER)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.cmd in STUBS:
        print(f"{args.cmd}: not built yet")
        return 2
    cfg = C.load(args.config)
    if args.cmd == "selftest":
        import asyncio, json, logging
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
        from . import runner
        res = asyncio.run(runner.selftest(cfg, args.agent, args.sound))
        print(json.dumps({k: res.get(k) for k in ("end_cause", "seconds", "uplink_chunks", "folder", "trims")},
                         ensure_ascii=False))
        return 0
    if args.cmd == "answer":
        import asyncio, logging
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
        from .daemon import Daemon
        return asyncio.run(Daemon(cfg, args.agent or C.get(cfg, "answer.agent", "secretary-fa")).run())
    if args.cmd == "status":
        import asyncio, json
        from .daemon import control_request
        res = asyncio.run(control_request(cfg, {"cmd": "status"}, 5))
        print(json.dumps(res, ensure_ascii=False) if res else "no answer daemon running")
        return 0 if res else 1
    if args.cmd in ("call", "live-probe"):
        import asyncio, json, logging
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
        from . import runner
        if args.cmd == "call":
            from .daemon import control_request
            req = {"cmd": "call", "number": args.number, "agent": args.agent, "task": args.task,
                   "max_min": args.max_min}
            res = asyncio.run(control_request(cfg, req))   # a running daemon owns the line: ask it
            if res is None:
                res = asyncio.run(runner.outbound(cfg, args.number, args.agent, args.task, args.max_min))
            keys = ("end_cause", "seconds", "latency_ms", "trims", "dropped_ms", "max_depth_ms", "rtp",
                    "hangup_cause", "unregistered", "uplink_silence_fills", "uplink_frame_drops")
            print(json.dumps({k: res.get(k) for k in keys}, ensure_ascii=False))
            bad = ("error", "live_failed", "runner_timeout")
            ec = str(res.get("end_cause") or "")
            return 1 if (not ec or ec in bad or ec.startswith("originate")) else 0
        out = C.data_dir(cfg) / "live-probe"
        print(asyncio.run(runner.live_probe(cfg, __import__("pathlib").Path(args.wav), args.prompt, out)))
        return 0
    if args.cmd == "calls":
        import json
        root = C.data_dir(cfg) / "calls"
        for d in sorted(root.glob("*"), reverse=True)[:args.n] if root.exists() else []:
            j = d / "call.json"
            meta = json.loads(j.read_text(encoding="utf-8")) if j.exists() else {}
            print(d.name, meta.get("end_cause", "?"), meta.get("seconds", "?"))
        return 0
    from .probe import steps
    return steps.run(args.step, cfg, expires=args.expires, auth_user=args.auth_user,
                     listen=args.listen)


if __name__ == "__main__":
    sys.exit(main())
