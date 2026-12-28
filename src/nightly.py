"""
One command that runs the whole loop in the right order.

    predict  -> publish the slate, archive it for CLV
    outcomes -> score every archived pick against final results
    ledger   -> cumulative P&L, ROI, closing-line value
    evaluate -> walk-forward comparison of every fair-price method
    report   -> rebuild the workbook

Usage:  python3 src/nightly.py [--min-train 20] [--skip-eval]
"""
from __future__ import annotations
import argparse, os, subprocess, sys, time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(HERE, "src")


def run(script, args=()):
    cmd = [sys.executable, os.path.join(SRC, script), *args]
    print(f"\n=== {script} {' '.join(args)} ===")
    t = time.time()
    r = subprocess.run(cmd, cwd=HERE, capture_output=True, text=True)
    tail = (r.stdout or "").strip().splitlines()
    for line in tail[-40:]:
        print("  ", line)
    if r.returncode != 0:
        print("  !! failed:", (r.stderr or "").strip().splitlines()[-3:])
    print(f"   ({time.time()-t:.1f}s, exit {r.returncode})")
    return r.returncode


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--min-train", type=int, default=20)
    ap.add_argument("--skip-eval", action="store_true")
    a = ap.parse_args()
    run("predict.py", ["--min-train", str(a.min_train)])
    run("outcomes.py")
    run("ledger.py")
    if not a.skip_eval:
        run("evaluate.py", ["--block", "20", "--min-train", str(max(10, a.min_train // 2))])
        run("ou_eval.py", ["--block", "15", "--min-train", str(max(8, a.min_train // 2))])
    run("edges.py")
    run("report.py")
    print("\nnightly complete", time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))


if __name__ == "__main__":
    main()
