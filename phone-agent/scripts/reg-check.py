"""Register-only check (review H1/M1/M5): start Asterisk with registration and the SIP logger on, show the
REGISTER exchange (numbers masked), then unregister and stop. Makes one binding and removes it."""
import asyncio, os, re, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from pathlib import Path
from phone_agent import config as C
from phone_agent.pbx.supervisor import Asterisk


async def main():
    cfg = C.load()
    run = Path(os.path.expanduser(C.get(cfg, "asterisk.run_dir")))
    ast = Asterisk(cfg, run)
    await ast.start(register=True, reg_expires=300)
    await ast.cli("pjsip set logger on")
    await ast.cli("pjsip send register asiatech-reg")
    await asyncio.sleep(12)
    print("\n".join(x for x in (await ast.cli("pjsip show registrations")).splitlines() if "asiatech" in x))
    await ast.cli("pjsip send unregister asiatech-reg")
    await asyncio.sleep(3)
    print("\n".join(x for x in (await ast.cli("pjsip show registrations")).splitlines() if "asiatech" in x))
    await ast.stop()
    log = (run / "var/log/full").read_text(errors="replace")[-60000:]
    keep = re.findall(r"^(?:<--- .*|---> .*|REGISTER .*|SIP/2.0 .*|Contact: .*|Via: .*|WWW-Authenticate: .*)$", log, re.M)
    for line in keep[-40:]:
        print(re.sub(r"\d{9,}", "<num>", re.sub(r'response="[0-9a-f]+"', 'response="..."', line)))


asyncio.run(main())
