"""The sample Service's check (tests only, #437): it does what ``plan.json``
in its setup says, so a test can script any outcome."""
import json
import time


def check(ctx):
    try:
        plan = json.loads((ctx.dir / "plan.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        plan = {}
    if plan.get("sleep"):
        time.sleep(float(plan["sleep"]))
    (ctx.dir / "seen.txt").open("a", encoding="utf-8").write(f"{ctx.now}\n")
    ctx.log(f"in hours: {ctx.in_hours}")
    if plan.get("model"):
        ctx.model(plan["model"])
    if plan.get("model2"):
        ctx.model(plan["model2"])
    if plan.get("raise"):
        raise RuntimeError(plan["raise"])
    if plan.get("fail"):
        return {"ok": False, "error": plan["fail"]}
    return {k: plan[k] for k in ("handoffs", "ask", "wait") if k in plan} or None
