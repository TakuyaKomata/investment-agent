import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8")

from committee.meeting import _fetch_tdnet_forecast

for t in ["1950.T", "2726.T", "8715.T"]:
    print(f"=== {t} ===")
    result = _fetch_tdnet_forecast(t, progress=print)
    if result:
        print(result[:500])
    else:
        print("(なし)")
    print()
