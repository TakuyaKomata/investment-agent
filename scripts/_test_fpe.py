import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from committee.meeting import fetch_ticker_factors, format_factor_summary

f = fetch_ticker_factors("1950.T")
print(f"forward_pe: {f.get('forward_pe')}")
print(f"per: {f.get('per')}")
summary, warnings = format_factor_summary(f, None)
print()
for w in warnings:
    print(f"WARNING: {w}")
print()
# forwardPE 行を summary から抽出
for line in summary.split("\n"):
    if "forward" in line.lower() or "forwardPE" in line:
        print(line)
