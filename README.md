# WebService

Веб-приложение с HTTP API для асинхронного преобразования файлов из формата JPEG в формат PNG.

## Структура проекта

```text
WebService/
├── examples/
│   └── run_examples.sh
├── src/
│   ├── __init__.py
│   ├── data_access_layer.py
│   ├── demo_rpc.py
│   ├── http_client.py
│   ├── http_server.py
│   ├── image_processor.py
│   ├── jpeg_to_png.py
│   ├── rpc_client.py
│   └── rpc_server.py
├── tests/
│   ├── http/
│   │   └── test_http_api.py
│   └── rpc/
│       └── test_rpc.py
├── .coveragerc
├── .gitignore
├── requirements.txt
├── run.sh
└── README.md
```

## Установка зависимостей

Из корня проекта выполните:

```bash
python -m pip install -r requirements.txt
```

## Преобразование JPEG в PNG

Файл `src/jpeg_to_png.py` получает JPEG через стандартный поток ввода и записывает PNG в стандартный поток вывода.

Для запуска примеров выполните:

```bash
bash examples/run_examples.sh
```

PNG-файлы будут созданы в папке `examples`.

## Слой доступа к данным

Файл `src/data_access_layer.py` хранит профили, запросы и результаты обработки в реляционной базе данных SQLite. Для взаимодействия с базой используется ORM SQLAlchemy.

Файл базы данных `webservice.db` автоматически создаётся в корне проекта при первом запуске.

Слой данных выполняет следующие действия:

- создаёт записи с явно указанным положительным UID;
- проверяет, что UID ещё не занят;
- получает и редактирует записи;
- проверяет существование связанных записей;
- формирует отчёт по результатам обработки за последние шесть минут.

## HTTP API

Сервер работает по адресу:

```text
http://127.0.0.1:8888
```

Данные для авторизации:

```text
Логин: student
Пароль: student
```

Доступные методы:

| Метод | Адрес | Назначение |
| --- | --- | --- |
| PUT | `/rest/api/v3/insert-profile/<uid>` | Создание профиля |
| GET | `/rest/api/v3/dump-profile` | Получение всех профилей |
| GET | `/rest/api/v3/retrieve-profile?uid=<uid>` | Получение профиля |
| PATCH | `/rest/api/v3/edit-profile/<uid>` | Редактирование профиля |
| PUT | `/rest/api/v3/insert-query/<uid>` | Создание запроса |
| GET | `/rest/api/v3/dump-query/<profile>` | Получение запросов профиля |
| GET | `/rest/api/v3/retrieve-query?uid=<uid>` | Получение запроса |
| PATCH | `/rest/api/v3/edit-query/<uid>` | Редактирование запроса |
| GET | `/rest/api/v3/dump-feedback/<query>` | Получение результатов запроса |
| GET | `/rest/api/v3/retrieve-feedback?uid=<uid>` | Получение результата |
| GET | `/rest/api/v3/dump-report` | Получение отчёта |

При создании запроса передаются параметры:

- `arg` – абсолютный путь к JPEG-файлу;
- `profile` – UID существующего профиля;
- `description` – необязательное описание.

Новый запрос получает статус `pending`. PUT только сохраняет задачу. Отдельный процесс последовательно обрабатывает задачи со статусами `pending` и `executing`, перед запуском утилиты сохраняет `executing`, после обработки устанавливает `completed` или `exception`. Результат и конечный статус сохраняются одной транзакцией. Незавершённые задачи со статусом `executing` повторяются после перезапуска.

Последний аргумент запуска – положительное число N, период ожидания в секундах при пустой очереди. При непустой очереди процесс сразу продолжает работу. Все этапы обработки журналируются в стандартный вывод. При остановке сервера процесс завершает текущую задачу и останавливается.

Результат обработки получает собственный UID и ссылается на запрос через поле `query`. При успешном преобразовании поле `response` содержит абсолютный путь к созданному PNG-файлу.

## Асинхронный клиент

Метод `await client.execute_query(uid, arg, profile, description=None)` создаёт задачу, ожидает её завершения через Long Polling и возвращает запись Feedback. Профиль должен быть создан заранее. Путь к PNG находится в поле `response`. При ошибке обработки метод вызывает `ValueError` с сообщением из поля `exception`.

Для Long Polling метод `GET /rest/api/v3/retrieve-query?uid=<uid>&status=<status>` удерживает запрос до изменения переданного статуса, завершения задачи или истечения 25 секунд. После тайм-аута клиент повторяет запрос. Без параметра `status` метод возвращает задачу сразу. HTTP-запросы выполняются через `asyncio.to_thread`, поэтому ожидание не блокирует цикл событий.

```python
import asyncio

from src.http_client import HTTPClient

async def main():
    client = HTTPClient("student", "student")
    feedback = await client.execute_query(1, "/absolute/path/image.jpeg", 1)
    print(feedback["response"])

asyncio.run(main())
```

## Запуск сервера

Из корня проекта выполните:

```bash
bash run.sh student student 2
```

Сервер будет доступен по адресу:

```text
http://127.0.0.1:8888
```

Для остановки сервера нажмите `Ctrl+C`.

## Тестирование HTTP API

Запуск HTTP-тестов:

```bash
python -m unittest discover -s tests/http -v
```

Проверка покрытия:

```bash
python -m coverage erase
python -m coverage run -m unittest discover -s tests/http
python -m coverage combine
python -m coverage report -m
```

## Примеры асинхронного выполнения

После запуска сервера выполните из корня проекта:

```bash
python3 -m examples.run_async_examples
```

Пример использует существующие файлы `examples/example_1.jpeg` и `examples/example_2.jpeg`, отправляет задачи через HTTP API, ожидает завершения и проверяет формат, размеры и пиксели полученных PNG. Печатает исходный и конечный статусы, а также результаты проверки. PNG-файлы сохраняются рядом с исходными изображениями в `examples`. Сервер и пример должны работать на одной машине.
