#!/usr/bin/env python3
"""Tune how QEMU KVM runs ljrseals-dev/Zero. Rankings use measured numbers only.

Env:
  BRUTE_SERVER     path to redesigned-fiesta/server.py
  ZERO_DIR         Zero checkout with build/zero-app-os.elf and zappm/ weights
  ZERO_BENCH_CMD   optional: run as `$ZERO_BENCH_CMD run_NN.sh`; its last stdout
                   line must be {"prefill_tps":..,"decode_tps":..,"warm_ms":..}
Without ZERO_BENCH_CMD, run the scripts yourself and fill results.csv.
"""
import argparse, asyncio, csv, itertools, json, os, shlex, statistics, subprocess, sys
from pathlib import Path

# Integer-coded so the registry objective never sees strings.
SPACE = {"vcpus": [4, 8, 16], "pin": [0, 1], "fifo": [0, 1],
         "mlock": [0, 1], "align2m": [0, 1]}
BASE = {"prefill_tps": 277.6, "decode_tps": 37.6, "warm_ms": 93.0}  # from your notes
ELF_BASE = 115160
OUT = Path("zero_tune_out")

def configs():
    return [dict(zip(SPACE, v)) for v in itertools.product(*SPACE.values())]

def command(c, zdir):
    mem = ("memory-backend-file,id=zmodel,mem-path="
           f"{zdir}/zappm/minicpm5-2b-zeroapp-v21-q8_0.zappm,"
           "size=2684620800,readonly=on" + (",align=2M" if c["align2m"] else ""))
    cmd = ["qemu-system-x86_64", "-enable-kvm", "-cpu", "host",
           "-machine", "pc,nvdimm=on", "-smp", str(c["vcpus"]),
           "-m", "3G,slots=2,maxmem=8G", "-vga", "std", "-object", mem,
           "-device", "nvdimm,id=nv1,memdev=zmodel,unarmed=on",
           "-kernel", f"{zdir}/build/zero-app-os.elf"]
    if c["mlock"]:
        cmd += ["-overcommit", "mem-lock=on"]
    if c["pin"]:
        cmd = ["taskset", "-c", f"0-{c['vcpus'] - 1}"] + cmd
    if c["fifo"]:
        cmd = ["chrt", "-f", "10"] + cmd
    if c["fifo"] or c["mlock"]:
        cmd = ["sudo"] + cmd
    return shlex.join(cmd)

def privilege(c):
    if c["fifo"]:
        return "host root; real-time class can stall the host"
    if c["mlock"]:
        return "host root (or raised memlock limit)"
    return "unprivileged (needs /dev/kvm access)"

async def brute(server, max_cost):
    from fastmcp import Client
    space = {k: list(v) for k, v in SPACE.items()}
    async with Client(server) as cl:
        tools = {t.name: t for t in await cl.list_tools()}
        args = {"space": space, "objective": "linear_sum", "max_cost_usd": max_cost}
        if "chip" in tools["brute_genius_plan"].inputSchema.get("properties", {}):
            args["chip"] = "cpu"
        else:
            print("note: plan() has no 'chip' argument; not sent")

        async def call(name, **kw):
            r = await cl.call_tool(name, kw)
            return r.data if r.data is not None else json.loads(r.content[0].text)

        plan = await call("brute_genius_plan", **args)
        print("plan:", plan)
        pid = plan["plan_id"]
        try:
            print("launch:", await call("brute_genius_launch", plan_id=pid))
            for _ in range(60):
                status = await call("brute_genius_status", plan_id=pid)
                print("status:", status)
                if any(w in json.dumps(status, default=str).lower()
                       for w in ("complete", "done", "finished", "failed")):
                    break
                await asyncio.sleep(2)
            print("registry results (NOT Zero performance):",
                  await call("brute_genius_results", plan_id=pid, top_k=5))
        finally:
            await call("brute_genius_kill", plan_id=pid)

def measure(script, reps):
    runs = []
    for _ in range(reps):
        p = subprocess.run(shlex.split(os.environ["ZERO_BENCH_CMD"]) + [str(script)],
                           capture_output=True, text=True, timeout=600, check=True)
        runs.append(json.loads(p.stdout.strip().splitlines()[-1]))
    return {k: statistics.median(float(r[k]) for r in runs) for k in BASE}

def score(m):
    parts = {"prefill": m["prefill_tps"] / BASE["prefill_tps"],
             "decode": m["decode_tps"] / BASE["decode_tps"],
             "warm": BASE["warm_ms"] / m["warm_ms"]}
    return sum(parts.values()) / 3, parts

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--no-brute", action="store_true")
    a = ap.parse_args()
    zdir = Path(os.environ.get("ZERO_DIR", ".")).resolve()
    if not a.no_brute:
        asyncio.run(brute(os.environ["BRUTE_SERVER"], 0.50))

    OUT.mkdir(exist_ok=True)
    cpus = os.cpu_count() or 1
    allc = configs()
    for i, c in enumerate(allc):
        (OUT / f"run_{i:02d}.sh").write_text(f"#!/bin/sh\nexec {command(c, zdir)}\n")
        (OUT / f"run_{i:02d}.sh").chmod(0o755)

    table = OUT / "results.csv"
    measured = {}
    if table.exists():
        for r in csv.DictReader(table.open()):
            if all(r.get(k) for k in BASE):
                measured[int(r["id"])] = {k: float(r[k]) for k in BASE}

    if os.environ.get("ZERO_BENCH_CMD"):
        for i, c in enumerate(allc):
            # Keep one host CPU free for any real-time or oversized run.
            if i in measured or c["vcpus"] > cpus or (c["fifo"] and c["vcpus"] >= cpus):
                continue
            try:
                measured[i] = measure(OUT / f"run_{i:02d}.sh", a.reps)
            except Exception as e:
                print(f"run_{i:02d} failed: {e}", file=sys.stderr)

    with table.open("w", newline="") as f:
        w = csv.DictWriter(f, ["id", *SPACE, *BASE])
        w.writeheader()
        for i, c in enumerate(allc):
            w.writerow({"id": i, **c, **measured.get(i, {})})

    elf = zdir / "build/zero-app-os.elf"
    if elf.exists():
        print(f"ELF bytes: {elf.stat().st_size} (baseline {ELF_BASE}; same for all configs)")
    if not measured:
        print(f"{len(allc)} run scripts written. No measurements yet, so no ranking.")
        return
    ranked = sorted(measured, key=lambda i: score(measured[i])[0], reverse=True)
    print(f"Top {min(10, len(ranked))} of {len(measured)} measured:")
    for n, i in enumerate(ranked[:10], 1):
        total, parts = score(measured[i])
        print(f"\n#{n} run_{i:02d} score={total:.3f} "
              + " ".join(f"{k}={v:.3f}" for k, v in parts.items()))
        print("  ", measured[i], "|", privilege(allc[i]))
        print("  ", command(allc[i], zdir))

if __name__ == "__main__":
    main()
