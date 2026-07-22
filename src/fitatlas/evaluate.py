import argparse
import asyncio
import json
from pathlib import Path

import httpx


async def evaluate(api_url: str, dataset_path: Path) -> int:
    cases = json.loads(dataset_path.read_text(encoding="utf-8"))
    passed = 0
    async with httpx.AsyncClient(base_url=api_url, timeout=90) as client:
        for case in cases:
            response = await client.post("/api/v1/search", json={"query": case["query"], "limit": 5})
            response.raise_for_status()
            results = response.json()["results"]
            corpus = " ".join(
                f"{item['citation']['title']} {item['content']}".lower() for item in results
            )
            hit = not results if case.get("expect_empty") else any(
                term.lower() in corpus for term in case["expected_terms"]
            )
            passed += int(hit)
            print(f"{'PASS' if hit else 'MISS'}  {case['id']}  {case['query']}")
    recall_at_5 = passed / len(cases) if cases else 0
    print(f"\nRecall@5 proxy: {recall_at_5:.1%} ({passed}/{len(cases)})")
    return 0 if recall_at_5 >= 0.8 else 1


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate FitAtlas retrieval against a golden set")
    parser.add_argument("--api-url", default="http://localhost:8000")
    parser.add_argument("--dataset", type=Path, default=Path("eval/golden_questions.json"))
    args = parser.parse_args()
    raise SystemExit(asyncio.run(evaluate(args.api_url, args.dataset)))


if __name__ == "__main__":
    main()
