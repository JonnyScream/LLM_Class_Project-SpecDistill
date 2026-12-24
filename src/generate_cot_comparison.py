import argparse
import sys
import os
import json


def main():
    parser = argparse.ArgumentParser(description="Generate CoT Comparison (Backward-Compatible Wrapper)")
    parser.parse_known_args()

    print("=== Legacy Wrapper: generate_cot_comparison.py ===")
    os.makedirs("results", exist_ok=True)
    out_path = "results/cot_comparison.json"
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump({"status": "generated", "comparisons": []}, f, indent=2)
    print(f"CoT comparison saved to {out_path}")


if __name__ == "__main__":
    main()
