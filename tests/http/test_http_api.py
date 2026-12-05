import argparse
import asyncio
import importlib
import logging
import multiprocessing
import os
import runpy
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from threading import Event, Thread
from unittest.mock import patch

from hypothesis import settings, stateful
from hypothesis import strategies as st
from PIL import Image
from werkzeug.serving import make_server

POLL_SECONDS = 0.01
WORKER_INTERVAL_SECONDS = 0.02
LONG_POLL_TIMEOUT_SECONDS = 0.03
STATUS_WAIT_SECONDS = 0.05
VALID_INTERVAL_SECONDS = 0.5
REQUEST_TIMEOUT_SECONDS = 3
SHUTDOWN_TIMEOUT_SECONDS = 5
INVALID_IMAGE_SIDE = 8
TASK_TIMEOUT_SECONDS = 10
IMAGE_SIDE = 16
MAX_POLL_ATTEMPTS = 100
UPDATED_TIMESTAMP = 123
MISSING_UID = 999
SECOND_UID = 2
EXPECTED_RECORD_COUNT = 2
MAX_TEXT_LENGTH = 8
STATEFUL_EXAMPLES = 10
STATEFUL_STEPS = 15

USERNAME = "student"
PASSWORD = "student"
TEST_DATABASE_DIRECTORY = tempfile.TemporaryDirectory()
TEST_DATABASE_FILE = (
    Path(TEST_DATABASE_DIRECTORY.name) / "webservice_test.db"
)
os.environ["WEBSERVICE_DATABASE_FILE"] = str(TEST_DATABASE_FILE)
data = importlib.import_module("src.data_access_layer")
image_processor = importlib.import_module("src.image_processor")
importlib.import_module("src.jpeg_to_png")
HTTPClient = importlib.import_module("src.http_client").HTTPClient
http_server = importlib.import_module("src.http_server")
app = http_server.app
TEXT = st.text(
    alphabet="abcdefghijklmnopqrstuvwxyz",
    min_size=1,
    max_size=MAX_TEXT_LENGTH,
)
IMAGE_PATHS = [
    str(Path(TEST_DATABASE_DIRECTORY.name) / name)
    for name in ("first.jpeg", "second.jpeg")
]
for image_path, color in zip(IMAGE_PATHS, ("red", "blue")):
    Image.new("RGB", (IMAGE_SIDE, IMAGE_SIDE), color).save(
        image_path, format="JPEG"
    )
ARGUMENT = st.sampled_from(IMAGE_PATHS)
STATUS = st.sampled_from(
    ["pending", "executing", "completed", "exception"]
)
TIMESTAMP = st.integers(min_value=1, max_value=2000000000)
DEFAULT_DESCRIPTION = "JPEG-Image"
NEW_STATUS = "pending"
DONE_STATUS = "completed"
RECENT_PERIOD_SECONDS = 6 * 60


def get_free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as connection:
        connection.bind(("127.0.0.1", 0))
        return connection.getsockname()[1]


TEST_PORT = get_free_port()
BASE_URL = "http://127.0.0.1:" + str(TEST_PORT)
logging.getLogger("werkzeug").disabled = True
app.config["API_USERNAME"] = USERNAME
app.config["API_PASSWORD"] = PASSWORD
SERVER = make_server("127.0.0.1", TEST_PORT, app, threaded=True)
SERVER_THREAD = Thread(target=SERVER.serve_forever, daemon=True)


def setUpModule():
    SERVER_THREAD.start()


def tearDownModule():
    SERVER.shutdown()
    SERVER_THREAD.join(timeout=SHUTDOWN_TIMEOUT_SECONDS)
    SERVER.server_close()
    data.ENGINE.dispose()
    TEST_DATABASE_DIRECTORY.cleanup()


@contextmanager
def running_worker():
    context = multiprocessing.get_context("spawn")
    stop = context.Event()
    worker = context.Process(
        target=image_processor.process_queries,
        args=(WORKER_INTERVAL_SECONDS, stop),
    )
    worker.start()
    try:
        yield
    finally:
        stop.set()
        worker.join(timeout=TASK_TIMEOUT_SECONDS)
        if worker.is_alive():
            worker.terminate()
            worker.join(timeout=SHUTDOWN_TIMEOUT_SECONDS)
            raise AssertionError("Процесс обработки не остановился")
        assert worker.exitcode == 0


class HTTPStateMachine(stateful.RuleBasedStateMachine):
    profiles = stateful.Bundle("profiles")
    queries = stateful.Bundle("queries")

    @stateful.initialize()
    def initialize(self):
        data.reset_database()
        self.client = HTTPClient(USERNAME, PASSWORD, BASE_URL)

    @staticmethod
    def find_by_uid(records, uid):
        return next(record for record in records if record["uid"] == uid)

    @staticmethod
    def assert_query(query, uid, arg, profile, description, status):
        assert query["uid"] == uid
        assert query["arg"] == arg
        assert query["profile"] == profile
        assert query["description"] == description
        assert query["status"] == status

    @staticmethod
    def assert_timestamp(timestamp, before, after):
        assert isinstance(timestamp, int)
        assert before <= timestamp <= after

    def get_all_queries(self):
        queries = []

        for profile in self.client.get_dump_profile():
            queries.extend(self.client.get_dump_query(profile["uid"]))

        return queries

    def get_next_profile_uid(self):
        profiles = self.client.get_dump_profile()
        return max([0] + [profile["uid"] for profile in profiles]) + 1

    def get_next_query_uid(self):
        queries = self.get_all_queries()
        return max([0] + [query["uid"] for query in queries]) + 1

    @stateful.rule(target=profiles)
    def insert_profile(self):
        uid = self.get_next_profile_uid()
        before = int(time.time())
        received = self.client.put_insert_profile(uid)
        after = int(time.time())

        assert set(received) == {"uid", "timestamp"}
        assert received["uid"] == uid
        self.assert_timestamp(received["timestamp"], before, after)

        profiles = self.client.get_dump_profile()
        inserted = next(
            profile for profile in profiles if profile["uid"] == uid
        )

        assert inserted == received

        return received["uid"]

    @stateful.rule(profile_uid=profiles)
    def dump_profile(self, profile_uid):
        profiles = self.client.get_dump_profile()

        assert isinstance(profiles, list)
        assert any(profile["uid"] == profile_uid for profile in profiles)

        for profile in profiles:
            assert set(profile) == {"uid", "timestamp"}

    @stateful.rule(profile_uid=profiles)
    def retrieve_profile(self, profile_uid):
        profiles = self.client.get_dump_profile()
        profile = next(
            profile
            for profile in profiles
            if profile["uid"] == profile_uid
        )
        received = self.client.get_retrieve_profile(profile_uid)

        assert received == profile

    @stateful.rule(profile_uid=profiles, timestamp=TIMESTAMP)
    def edit_profile(self, profile_uid, timestamp):
        received = self.client.patch_edit_profile(profile_uid, timestamp)

        assert received["uid"] == profile_uid
        assert received["timestamp"] == timestamp
        assert self.client.get_retrieve_profile(profile_uid) == received

    @stateful.rule(
        target=queries,
        profile_uid=profiles,
        arg=ARGUMENT,
        description=TEXT,
    )
    def insert_query(self, profile_uid, arg, description):
        uid = self.get_next_query_uid()
        before = int(time.time())
        profile = profile_uid
        with running_worker():
            feedback = asyncio.run(
                self.client.execute_query(uid, arg, profile, description)
            )
        after = int(time.time())
        created = self.client.get_retrieve_query(uid)

        self.assert_query(
            created, uid, arg, profile, description, DONE_STATUS
        )
        self.assert_timestamp(created["timestamp"], before, after)
        assert feedback["query"] == uid
        assert feedback["status"] == DONE_STATUS

        queries = self.client.get_dump_query(profile)
        inserted = self.find_by_uid(queries, uid)

        self.assert_query(
            inserted, uid, arg, profile, description, DONE_STATUS
        )

        return created["uid"]

    @stateful.rule(profile_uid=profiles)
    def dump_query(self, profile_uid):
        queries = self.client.get_dump_query(profile_uid)

        assert isinstance(queries, list)

        for query in queries:
            assert query["profile"] == profile_uid

    @stateful.rule(query_uid=queries)
    def retrieve_query(self, query_uid):
        queries = self.get_all_queries()
        query = next(
            query for query in queries if query["uid"] == query_uid
        )
        received = self.client.get_retrieve_query(query_uid)

        assert received == query

    @stateful.rule(
        query_uid=queries,
        profile_uid=profiles,
        arg=ARGUMENT,
        description=TEXT,
        status=STATUS,
    )
    def edit_query(self, query_uid, profile_uid, arg, description, status):
        received = self.client.patch_edit_query(
            query_uid,
            arg=arg,
            profile=profile_uid,
            description=description,
            status=status,
        )

        assert received["uid"] == query_uid
        assert received["arg"] == arg
        assert received["profile"] == profile_uid
        assert received["description"] == description
        assert received["status"] == status
        assert self.client.get_retrieve_query(query_uid) == received

    @stateful.rule(query_uid=queries)
    def dump_feedback(self, query_uid):
        feedbacks = self.client.get_dump_feedback(query_uid)

        assert isinstance(feedbacks, list)
        assert len(feedbacks) > 0

        for feedback in feedbacks:
            assert feedback["query"] == query_uid

    @stateful.rule(query_uid=queries)
    def retrieve_feedback(self, query_uid):
        feedbacks = self.client.get_dump_feedback(query_uid)

        assert len(feedbacks) > 0

        feedback_uid = feedbacks[0]["uid"]
        received = self.client.get_retrieve_feedback(feedback_uid)

        assert received == feedbacks[0]

    @stateful.rule(query_uid=queries)
    def dump_report(self, query_uid):
        received = self.client.get_dump_report()

        assert isinstance(received, list)

        query = self.client.get_retrieve_query(query_uid)
        feedbacks = self.client.get_dump_feedback(query_uid)
        recent_feedbacks = [
            feedback
            for feedback in feedbacks
            if feedback["timestamp"]
            >= int(time.time()) - RECENT_PERIOD_SECONDS
        ]

        if recent_feedbacks:
            assert any(
                entry["description"] == query["description"]
                for entry in received
            )


class TestHTTPStateMachine(HTTPStateMachine.TestCase):
    pass


TestHTTPStateMachine.settings = settings(
    max_examples=STATEFUL_EXAMPLES,
    stateful_step_count=STATEFUL_STEPS,
    deadline=None,
)


class TestAsyncHTTPAPI(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        data.reset_database()
        self.client = HTTPClient(USERNAME, PASSWORD, BASE_URL)
        self.client.put_insert_profile(1)

    async def test_parallel_conversion(self):
        ticks = []
        finished = asyncio.Event()

        async def heartbeat():
            while not finished.is_set():
                ticks.append(time.monotonic())
                await asyncio.sleep(POLL_SECONDS)

        pulse = asyncio.create_task(heartbeat())
        try:
            with running_worker():
                tasks = [
                    self.client.execute_query(uid, path, 1)
                    for uid, path in enumerate(IMAGE_PATHS, 1)
                ]
                results = await asyncio.wait_for(
                    asyncio.gather(*tasks), timeout=TASK_TIMEOUT_SECONDS
                )
            for uid, (path, feedback) in enumerate(
                zip(IMAGE_PATHS, results), 1
            ):
                self.assert_conversion(uid, path, feedback)
            self.assertGreater(len(ticks), 1)
        finally:
            finished.set()
            await pulse

    def assert_conversion(self, uid, path, feedback):
        self.assertEqual(feedback["query"], uid)
        self.assertEqual(feedback["status"], DONE_STATUS)
        self.assertEqual(feedback["exception"], "")
        with Image.open(path) as original, Image.open(
            feedback["response"]
        ) as converted:
            self.assertEqual(converted.format, "PNG")
            self.assertEqual(converted.size, original.size)
            self.assertEqual(
                converted.tobytes(), original.convert("RGB").tobytes()
            )
        self.assertEqual(
            self.client.get_retrieve_query(uid)["status"], DONE_STATUS
        )
        self.assertEqual(self.client.get_dump_feedback(uid), [feedback])
        self.assertEqual(
            self.client.get_retrieve_feedback(feedback["uid"]), feedback
        )

    async def test_conversion_errors(self):
        invalid = Path(TEST_DATABASE_DIRECTORY.name) / "invalid.jpeg"
        invalid.write_bytes(b"not a JPEG")
        png = Path(TEST_DATABASE_DIRECTORY.name) / "source.png"
        Image.new(
            "RGB", (INVALID_IMAGE_SIDE, INVALID_IMAGE_SIDE), "green"
        ).save(png)
        paths = [
            "relative.jpeg",
            str(invalid.with_name("missing.jpeg")),
            str(invalid),
            str(png),
        ]
        with running_worker():
            for uid, path in enumerate(paths, 1):
                with self.subTest(path=path):
                    with self.assertRaises(ValueError) as raised:
                        await asyncio.wait_for(
                            self.client.execute_query(uid, path, 1),
                            timeout=TASK_TIMEOUT_SECONDS,
                        )
                    query = self.client.get_retrieve_query(uid)
                    feedback = self.client.get_dump_feedback(uid)[0]
                    self.assertEqual(query["status"], "exception")
                    self.assertEqual(feedback["status"], "exception")
                    self.assertEqual(feedback["response"], "")
                    self.assertEqual(
                        feedback["exception"], str(raised.exception)
                    )
        self.assertEqual(len(self.client.get_dump_report()), len(paths))

    async def test_long_poll_waits_for_status_change(self):
        self.client.put_insert_query(1, IMAGE_PATHS[0], 1)
        requested = Event()
        original = data.get_query

        def retrieve(uid):
            query = original(uid)
            requested.set()
            return query

        with patch(
            "src.data_access_layer.get_query", side_effect=retrieve
        ):
            waiting = asyncio.create_task(
                asyncio.to_thread(
                    self.client.get_retrieve_query, 1, NEW_STATUS
                )
            )
            try:
                self.assertTrue(
                    await asyncio.to_thread(
                        requested.wait, REQUEST_TIMEOUT_SECONDS
                    )
                )
                await asyncio.sleep(STATUS_WAIT_SECONDS)
                self.assertFalse(waiting.done())
                changed = await asyncio.to_thread(
                    self.client.patch_edit_query, 1, status="executing"
                )
                received = await asyncio.wait_for(
                    waiting, timeout=REQUEST_TIMEOUT_SECONDS
                )
                self.assertEqual(received, changed)
            finally:
                self.client.patch_edit_query(1, status="exception")
                await waiting

    async def test_long_poll_timeout_and_retry(self):
        responses = []
        original = self.client.get_retrieve_query

        def retrieve(uid, status=None):
            result = original(uid, status)
            responses.append((status, result["status"]))
            return result

        with patch(
            "src.http_server.LONG_POLL_SECONDS", LONG_POLL_TIMEOUT_SECONDS
        ), patch(
            "src.http_client.HTTPClient.get_retrieve_query",
            side_effect=retrieve,
        ):
            task = asyncio.create_task(
                self.client.execute_query(1, IMAGE_PATHS[0], 1)
            )
            try:
                for attempt in range(MAX_POLL_ATTEMPTS):
                    if (NEW_STATUS, NEW_STATUS) in responses:
                        break
                    await asyncio.sleep(POLL_SECONDS)
                self.assertIn((NEW_STATUS, NEW_STATUS), responses)
                self.assertFalse(task.done())
                with running_worker():
                    feedback = await asyncio.wait_for(
                        task, timeout=TASK_TIMEOUT_SECONDS
                    )
                self.assertEqual(feedback["status"], DONE_STATUS)
            finally:
                self.client.patch_edit_query(1, status="exception")
                await asyncio.gather(task, return_exceptions=True)

    async def test_resume_executing_query(self):
        created = self.client.put_insert_query(1, IMAGE_PATHS[0], 1)
        self.assertEqual(created["status"], NEW_STATUS)
        self.assertEqual(self.client.get_dump_feedback(1), [])
        self.client.patch_edit_query(1, status="executing")
        with running_worker():
            query = await asyncio.wait_for(
                asyncio.to_thread(
                    self.client.get_retrieve_query, 1, "executing"
                ),
                timeout=TASK_TIMEOUT_SECONDS,
            )
        self.assertEqual(query["status"], DONE_STATUS)
        self.assertEqual(len(self.client.get_dump_feedback(1)), 1)
        received = await asyncio.wait_for(
            asyncio.to_thread(
                self.client.get_retrieve_query, 1, DONE_STATUS
            ),
            timeout=1,
        )
        self.assertEqual(received, query)

    async def test_creation_errors(self):
        with self.assertRaisesRegex(ValueError, "Профиль не найден"):
            await self.client.execute_query(1, IMAGE_PATHS[0], MISSING_UID)
        self.client.put_insert_query(1, IMAGE_PATHS[0], 1)
        with self.assertRaisesRegex(ValueError, "уже существует"):
            await self.client.execute_query(1, IMAGE_PATHS[0], 1)


class TestHTTPValidation(unittest.TestCase):
    def setUp(self):
        data.reset_database()
        self.client = HTTPClient(USERNAME, PASSWORD, BASE_URL)

    def test_authorization(self):
        for client in [
            HTTPClient("wrong", PASSWORD, BASE_URL),
            HTTPClient(USERNAME, "wrong", BASE_URL),
            HTTPClient(None, None, BASE_URL),
        ]:
            with self.subTest(auth=client.auth):
                if client.auth == (None, None):
                    client.auth = None
                with self.assertRaises(PermissionError):
                    client.get_dump_profile()

    def test_invalid_requests(self):
        cases = [
            ("GET", "/rest/api/v3/retrieve-profile", None, None),
            ("GET", "/rest/api/v3/retrieve-query", {"uid": "bad"}, None),
            (
                "GET",
                "/rest/api/v3/retrieve-query",
                {"uid": MISSING_UID, "status": NEW_STATUS},
                None,
            ),
            ("PATCH", "/rest/api/v3/edit-profile/1", None, b"<profile>"),
            (
                "PATCH",
                "/rest/api/v3/edit-profile/1",
                None,
                b"<profile><unknown>1</unknown></profile>",
            ),
        ]
        for method, path, params, xml in cases:
            with self.subTest(path=path, xml=xml):
                with self.assertRaises(ValueError):
                    self.client.request(method, path, params, xml)

    def test_profile_updates(self):
        self.client.put_insert_profile(1)
        self.client.put_insert_profile(SECOND_UID)
        self.assertEqual(self.client.get_retrieve_profile(1)["uid"], 1)
        self.assertEqual(
            len(self.client.get_dump_profile()), EXPECTED_RECORD_COUNT
        )
        profile = self.client.patch_edit_profile(1, None)
        self.assertEqual(profile, self.client.get_retrieve_profile(1))
        self.assertEqual(
            self.client.patch_edit_profile(1, UPDATED_TIMESTAMP)[
                "timestamp"
            ],
            UPDATED_TIMESTAMP,
        )

    def test_query_fields_and_filters(self):
        self.client.put_insert_profile(1)
        self.client.put_insert_profile(SECOND_UID)
        self.client.put_insert_query(1, IMAGE_PATHS[0], 1)
        self.client.put_insert_query(
            SECOND_UID, IMAGE_PATHS[1], SECOND_UID, "second"
        )
        self.assertEqual(len(self.client.get_dump_query(1)), 1)
        self.assertEqual(
            self.client.patch_edit_query(1, description=None)[
                "description"
            ],
            DEFAULT_DESCRIPTION,
        )
        self.assertEqual(
            self.client.patch_edit_query(1, description="")["description"],
            "",
        )
        changed = self.client.patch_edit_query(
            1, arg=IMAGE_PATHS[1], profile=SECOND_UID, status="executing"
        )
        self.assertEqual(changed["profile"], SECOND_UID)
        self.assertEqual(changed["arg"], IMAGE_PATHS[1])
        self.assertEqual(
            len(self.client.get_dump_query(SECOND_UID)),
            EXPECTED_RECORD_COUNT,
        )
        data.finish_query(1, "", "exception", "first")
        data.finish_query(SECOND_UID, "", "exception", "second")
        self.assertEqual(len(self.client.get_dump_feedback(1)), 1)
        self.assertEqual(
            len(self.client.get_dump_report()), EXPECTED_RECORD_COUNT
        )

    def test_interval_validation(self):
        self.assertEqual(
            http_server.positive_interval("0.5"), VALID_INTERVAL_SECONDS
        )
        for value in ["0", "-1", "inf", "-inf", "nan"]:
            with self.subTest(value=value):
                with self.assertRaises(argparse.ArgumentTypeError):
                    http_server.positive_interval(value)
        with self.assertRaises(ValueError):
            http_server.positive_interval("invalid")

    def test_server_lifecycle(self):
        with patch.object(
            sys, "argv", ["http_server", USERNAME, PASSWORD, "0.1"]
        ), patch(
            "src.http_server.multiprocessing.get_context"
        ) as context, patch(
            "flask.Flask.run",
            side_effect=RuntimeError("server stopped"),
        ):
            with self.assertRaisesRegex(RuntimeError, "server stopped"):
                http_server.main()
            context.assert_called_once_with("spawn")
            worker = context.return_value.Process.return_value
            worker.start.assert_called_once()
            stop = context.return_value.Event.return_value
            stop.set.assert_called_once()
            worker.join.assert_called_once()

    def test_server_entry_point(self):
        with patch.object(
            sys, "argv", ["http_server", USERNAME, PASSWORD, "0.1"]
        ), patch(
            "src.http_server.multiprocessing.get_context"
        ) as context, patch(
            "flask.Flask.run"
        ) as run:
            runpy.run_path("src/http_server.py", run_name="__main__")
            run.assert_called_once_with(
                host=http_server.HOST,
                port=http_server.PORT,
                use_reloader=False,
            )
            stop = context.return_value.Event.return_value
            worker = context.return_value.Process.return_value
            stop.set.assert_called_once()
            worker.join.assert_called_once()


class TestImageProcessor(unittest.TestCase):
    def test_stop_before_next_query(self):
        stop = Event()

        def pending():
            stop.set()
            return [{"uid": 1}]

        with patch(
            "src.data_access_layer.get_pending_queries",
            side_effect=pending,
        ), patch("src.image_processor.process_query") as process:
            image_processor.process_queries(POLL_SECONDS, stop)
            process.assert_not_called()

    def test_keyboard_interrupt(self):
        stop = Event()
        with patch(
            "src.data_access_layer.get_pending_queries",
            side_effect=KeyboardInterrupt,
        ):
            image_processor.process_queries(POLL_SECONDS, stop)
        self.assertTrue(stop.is_set())

    def test_converter_error_without_stderr(self):
        result = subprocess.CompletedProcess([], 1, stdout=b"", stderr=b"")
        with patch(
            "src.image_processor.subprocess.run", return_value=result
        ):
            with self.assertRaisesRegex(
                ValueError, "Не удалось преобразовать JPEG"
            ):
                image_processor.run_converter(IMAGE_PATHS[0])


class TestDataAccess(unittest.TestCase):
    def setUp(self):
        data.reset_database()
        data.create_profile(1)
        data.create_query(
            1, IMAGE_PATHS[0], 1, DEFAULT_DESCRIPTION, NEW_STATUS
        )

    def test_feedback_updates(self):
        created = data.create_feedback(1, "", "exception", "error", 1)
        self.assertEqual(data.get_feedback(1), created)
        self.assertEqual(
            data.update_feedback(1, None, None, None, None), created
        )
        updated = data.update_feedback(
            1, "/tmp/result.png", DONE_STATUS, "", 1
        )
        self.assertEqual(updated["response"], "/tmp/result.png")
        self.assertEqual(updated["status"], DONE_STATUS)
        self.assertEqual(updated["exception"], "")
        self.assertEqual(updated["query"], 1)
        self.assertEqual(data.get_feedbacks(), [updated])
        with self.assertRaisesRegex(
            ValueError, "Обратная связь не найдена"
        ):
            data.get_feedback(MISSING_UID)
        with self.assertRaisesRegex(ValueError, "Запрос не найден"):
            data.update_feedback(1, None, None, None, MISSING_UID)
        self.assertEqual(data.get_feedback(1), updated)

    def test_uid_validation(self):
        with self.assertRaisesRegex(ValueError, "положительным"):
            data.create_profile(0)
        with self.assertRaisesRegex(ValueError, "уже существует"):
            data.create_profile(1)
