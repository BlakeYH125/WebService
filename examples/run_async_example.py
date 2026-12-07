import asyncio
from pathlib import Path
from time import time_ns

from src.http_client import HTTPClient


async def main():
    client = HTTPClient("student", "student")
    uid = time_ns()
    client.put_insert_profile(uid)
    image = str(Path(__file__).with_name("example_1.jpeg").resolve())
    result = await client.execute_query(uid, image, uid)
    print(result)


if __name__ == "__main__":
    asyncio.run(main())
