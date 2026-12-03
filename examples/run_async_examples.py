import tempfile
import time
from pathlib import Path

from PIL import Image

from src.http_client import HTTPClient

WAIT_SECONDS = 30
POLL_SECONDS = 0.1
EXAMPLES = {"red": (24, 16), "blue": (16, 32)}


def wait_for_result(client, uid):
    deadline = time.monotonic() + WAIT_SECONDS
    while time.monotonic() < deadline:
        query = client.get_retrieve_query(uid)
        if query["status"] in {"completed", "exception"}:
            feedback = client.get_dump_feedback(uid)[-1]
            if query["status"] == "exception":
                raise ValueError(feedback["exception"])
            return feedback
        time.sleep(POLL_SECONDS)
    raise TimeoutError("Задача не завершилась за отведённое время")


def main():
    client = HTTPClient("student", "student")
    uid = time.time_ns()
    client.put_insert_profile(uid)
    with tempfile.TemporaryDirectory() as directory:
        for offset, (color, size) in enumerate(EXAMPLES.items()):
            source = Path(directory) / f"{color}.jpeg"
            Image.new("RGB", size, color).save(source, format="JPEG")
            query = client.put_insert_query(uid + offset, str(source), uid)
            assert query["status"] == "pending"
            print(f"{source.name}: {query['status']}", flush=True)
            feedback = wait_for_result(client, query["uid"])
            with Image.open(source) as original, Image.open(feedback["response"]) as result:
                assert result.format == "PNG"
                assert result.size == size
                assert result.convert("RGB").tobytes() == original.convert("RGB").tobytes()
            print(f"{source.name}: completed, формат, размеры и пиксели проверены")


if __name__ == "__main__":
    main()
