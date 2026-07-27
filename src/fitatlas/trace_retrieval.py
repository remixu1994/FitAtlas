import argparse
import asyncio
import logging
import sys
from datetime import datetime
from pathlib import Path

from fitatlas.config import Settings
from fitatlas.database import SessionLocal, engine
from fitatlas.services.providers import create_embedding_provider
from fitatlas.services.retrieval import RetrievalService


def configure_logging(output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter("%(asctime)s.%(msecs)03d %(levelname)s %(message)s", "%H:%M:%S")
    logger = logging.getLogger("fitatlas.retrieval_trace")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    logger.handlers.clear()

    console = logging.StreamHandler()
    console.setFormatter(formatter)
    logger.addHandler(console)

    file_handler = logging.FileHandler(output, mode="w", encoding="utf-8")
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)


async def run(query: str, limit: int, output: Path) -> None:
    configure_logging(output)
    settings = Settings(retrieval_trace=True)
    embeddings = create_embedding_provider(settings)
    retrieval = RetrievalService(settings, embeddings)
    try:
        async with SessionLocal() as session:
            response = await retrieval.search(session, query, limit)
    finally:
        await engine.dispose()

    print(f"\n检索完成：query={response.query!r}, results={len(response.results)}")
    print(f"链路日志：{output.resolve()}")


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    parser = argparse.ArgumentParser(description="执行一次真实检索并打印完整链路日志")
    parser.add_argument("query", help="要检索的问题")
    parser.add_argument("--limit", type=int, default=8, help="最终返回数量")
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("logs") / f"retrieval-trace-{datetime.now():%Y%m%d-%H%M%S}.log",
        help="链路日志文件",
    )
    args = parser.parse_args()
    asyncio.run(run(args.query, args.limit, args.output))


if __name__ == "__main__":
    main()
