import subprocess
import sys
from pathlib import Path

from src import data_access_layer as data

SUCCESS_CODE = 0


def run_converter(filename):
    source = Path(filename)
    if not source.is_absolute():
        raise ValueError("Путь к JPEG должен быть абсолютным")
    if not source.is_file():
        raise ValueError("Файл JPEG не найден")
    script = Path(__file__).with_name("jpeg_to_png.py")
    print(
        f"Запуск jpeg_to_png.py для {source}, передача JPEG в stdin",
        flush=True,
    )
    result = subprocess.run(
        [sys.executable, str(script)],
        input=source.read_bytes(),
        capture_output=True,
    )
    if result.returncode != SUCCESS_CODE:
        message = result.stderr.decode("utf-8", errors="replace").strip()
        raise ValueError(message or "Не удалось преобразовать JPEG")
    print("PNG получен из stdout утилиты", flush=True)
    destination = source.with_suffix(".png")
    destination.write_bytes(result.stdout)
    return str(destination)


def process_query(query):
    uid = query["uid"]
    data.update_query(uid, status="executing")
    print(f"Задача {uid}: executing сохранён", flush=True)
    try:
        filename = run_converter(query["arg"])
    except (ValueError, OSError) as error:
        data.finish_query(uid, "", "exception", str(error))
        print(
            f"Задача {uid}: Feedback и exception сохранены, "
            f"ошибка: {error}",
            flush=True,
        )
    else:
        data.finish_query(uid, filename, "completed", "")
        print(f"Задача {uid}: Feedback и completed сохранены", flush=True)


def process_queries(interval, stop):
    print(
        f"Процесс обработки изображений запущен, N = {interval} секунд",
        flush=True,
    )
    try:
        while not stop.is_set():
            queries = data.get_pending_queries()
            count = len(queries)
            print(
                f"Поиск задач pending и executing: найдено {count}",
                flush=True,
            )
            if not queries:
                print(
                    f"Очередь пуста, ожидание {interval} секунд",
                    flush=True,
                )
                stop.wait(interval)
            for query in queries:
                if stop.is_set():
                    break
                process_query(query)
    except KeyboardInterrupt:
        stop.set()
    finally:
        print("Процесс обработки изображений остановлен", flush=True)
