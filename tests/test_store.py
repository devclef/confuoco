import unittest
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlparse

from energy_automation.planner.store import InfluxStore, StoreError, line, parse_csv
from tests.fakes import utc

FAKE_TOKEN = "fake-token-abc123"


class Opener:
    def __init__(self, reply="", error=None):
        self.reply = reply
        self.error = error
        self.calls = []

    def __call__(self, req, timeout):
        self.calls.append(req)
        if self.error:
            raise self.error
        return self.reply.encode()


def make(reply="", error=None):
    op = Opener(reply, error)
    return InfluxStore("http://influx.invalid:8086/", "org1", FAKE_TOKEN, opener=op), op


def csv_rows(*rows):
    out = ",result,table,_time,_value\r\n"
    for t, v in rows:
        out += f",_result,0,{t},{v}\r\n"
    return out


class ParseCsv(unittest.TestCase):
    def test_annotations_skipped(self):
        text = "#datatype,string,long\r\n#group,false,false\r\n,result,table,_value\r\n,_r,0,1.5\r\n"
        self.assertEqual(parse_csv(text), [{"": "", "result": "_r", "table": "0", "_value": "1.5"}])

    def test_several_tables(self):
        text = "a,b\r\n1,2\r\n\r\nc,d\r\n3,4\r\n"
        self.assertEqual(parse_csv(text), [{"a": "1", "b": "2"}, {"c": "3", "d": "4"}])

    def test_empty(self):
        self.assertEqual(parse_csv(""), [])
        self.assertEqual(parse_csv("\r\n\r\n"), [])


class Line(unittest.TestCase):
    def test_types_and_seconds(self):
        t = utc(2026, 1, 2, 3, 4)
        s = line("m", {"k": "v"}, {"b": True, "f": 2, "s": "x"}, t)
        self.assertEqual(s, f'm,k=v b=true,f=2.0,s="x" {int(t.timestamp())}')

    def test_false_and_float(self):
        s = line("m", {}, {"b": False, "f": 0.25}, utc(2026, 1, 1))
        self.assertTrue(s.startswith("m b=false,f=0.25 "))

    def test_escaping(self):
        s = line("a b", {"t,1": "x=y z"}, {"k ey": 'q"u\\o'}, utc(2026, 1, 1))
        self.assertTrue(s.startswith('a\\ b,t\\,1=x\\=y\\ z k\\ ey="q\\"u\\\\o" '))

    def test_time_in_seconds(self):
        self.assertTrue(line("m", {}, {"f": 1.0}, utc(1970, 1, 1, 0, 1)).endswith(" 60"))


class Reads(unittest.TestCase):
    def check_request(self, op, flux_parts):
        self.assertEqual(len(op.calls), 1)
        req = op.calls[0]
        u = urlparse(req.full_url)
        self.assertEqual(u.path, "/api/v2/query")
        self.assertEqual(parse_qs(u.query), {"orgID": ["org1"]})
        self.assertEqual(req.get_header("Authorization"), f"Token {FAKE_TOKEN}")
        self.assertEqual(req.get_method(), "POST")
        body = req.data.decode()
        for p in flux_parts:
            self.assertIn(p, body)

    def test_prices(self):
        store, op = make(csv_rows(("2026-03-01T10:00:00Z", "0.5"), ("2026-03-01T11:00:00.5Z", "0.7")))
        got = store.prices(utc(2026, 3, 1, 10), utc(2026, 3, 2))
        self.assertEqual(got, [(utc(2026, 3, 1, 10), 0.5),
                               (datetime(2026, 3, 1, 11, 0, 0, 500000, tzinfo=timezone.utc), 0.7)])
        self.assertEqual(got[0][0].utcoffset().total_seconds(), 0)
        self.check_request(op, ['bucket:"tibber_data"', "future-cost-sek-per-kwh",
                                "2026-03-01T10:00:00Z", "2026-03-02T00:00:00Z"])

    def test_latest(self):
        store, op = make(csv_rows(("2026-03-01T10:00:00Z", "21.5")))
        self.assertEqual(store.latest("sensor_t1", utc(2026, 3, 1)), (utc(2026, 3, 1, 10), 21.5))
        self.check_request(op, ['bucket:"home_assistant"', 'r.entity_id == "sensor_t1"', "last()",
                                "2026-03-01T00:00:00Z"])

    def test_latest_none(self):
        store, _ = make(csv_rows())
        self.assertIsNone(store.latest("sensor_t2", utc(2026, 3, 1)))

    def test_at_slots_drops_empty(self):
        store, op = make(csv_rows(("2026-03-01T10:00:00Z", "1"), ("2026-03-01T10:15:00Z", ""),
                                  ("2026-03-01T10:30:00Z", "3")))
        got = store.at_slots("sensor_t3", utc(2026, 3, 1, 10), utc(2026, 3, 1, 11))
        self.assertEqual(got, [(utc(2026, 3, 1, 10), 1.0), (utc(2026, 3, 1, 10, 30), 3.0)])
        self.check_request(op, ["aggregateWindow(every: 15m", 'r.entity_id == "sensor_t3"'])

    def test_planned(self):
        store, op = make(csv_rows(("2026-03-01T10:00:00Z", "true"), ("2026-03-01T10:15:00Z", "false"),
                                  ("2026-03-01T10:30:00Z", "")))
        got = store.planned(utc(2026, 3, 1, 10), utc(2026, 3, 1, 11))
        self.assertEqual(got, [(utc(2026, 3, 1, 10), True), (utc(2026, 3, 1, 10, 15), False)])
        self.check_request(op, ['bucket:"energy_plan"', "water_battery", "Planned"])


class Writes(unittest.TestCase):
    def test_one_post_all_lines(self):
        store, op = make()
        store.write(["a f=1.0 1", "b f=2.0 2", "c f=3.0 3"])
        self.assertEqual(len(op.calls), 1)
        req = op.calls[0]
        u = urlparse(req.full_url)
        self.assertEqual(u.path, "/api/v2/write")
        q = parse_qs(u.query)
        self.assertEqual(q["org"], ["org1"])
        self.assertEqual(q["precision"], ["s"])
        self.assertEqual(req.data.decode(), "a f=1.0 1\nb f=2.0 2\nc f=3.0 3")
        self.assertEqual(req.get_header("Authorization"), f"Token {FAKE_TOKEN}")

    def test_empty_sends_nothing(self):
        store, op = make()
        store.write([])
        self.assertEqual(op.calls, [])


class Safety(unittest.TestCase):
    def test_bad_entity_id_before_request(self):
        for bad in ('x"y', "a b", "", "a|>b"):
            store, op = make()
            with self.assertRaises(ValueError):
                store.latest(bad, utc(2026, 1, 1))
            with self.assertRaises(ValueError):
                store.at_slots(bad, utc(2026, 1, 1), utc(2026, 1, 2))
            self.assertEqual(op.calls, [])

    def test_token_not_in_repr(self):
        store, _ = make()
        self.assertNotIn(FAKE_TOKEN, repr(store))
        self.assertNotIn(FAKE_TOKEN, str(store))

    def test_http_error_names_status_and_reason(self):
        import urllib.error
        err = urllib.error.HTTPError("http://influx.invalid:8086/api/v2/query", 401,
                                     "Unauthorized", {}, None)
        store, _ = make(error=err)
        with self.assertRaises(StoreError) as cm:
            store.prices(utc(2026, 1, 1), utc(2026, 1, 2))
        self.assertIn("HTTP 401 Unauthorized", str(cm.exception))
        self.assertNotIn(FAKE_TOKEN, str(cm.exception))

    def test_network_error_names_the_reason(self):
        import urllib.error
        store, _ = make(error=urllib.error.URLError(ConnectionRefusedError(111, "Connection refused")))
        with self.assertRaises(StoreError) as cm:
            store.prices(utc(2026, 1, 1), utc(2026, 1, 2))
        self.assertIn("Connection refused", str(cm.exception))

    def test_token_not_in_error(self):
        store, _ = make(error=RuntimeError(f"Authorization: Token {FAKE_TOKEN}"))
        with self.assertRaises(StoreError) as cm:
            store.write(["a f=1.0 1"])
        self.assertNotIn(FAKE_TOKEN, str(cm.exception))
        self.assertNotIn(FAKE_TOKEN, repr(cm.exception))


def many_rows(*rows):
    out = ",result,table,_time,_value,entity_id\r\n"
    for t, v, eid in rows:
        out += f",_result,0,{t},{v},{eid}\r\n"
    return out


class Fields(unittest.TestCase):
    def test_default_latest_flux_unchanged(self):
        store, op = make(csv_rows())
        store.latest("sensor_t1", utc(2026, 3, 1))
        self.assertEqual(op.calls[0].data.decode(), (
            'from(bucket:"home_assistant") '
            "|> range(start: 2026-03-01T00:00:00Z) "
            '|> filter(fn: (r) => r.entity_id == "sensor_t1" and r._field == "value") '
            "|> group() |> last()"))

    def test_default_at_slots_flux_unchanged(self):
        store, op = make(csv_rows())
        store.at_slots("sensor_t3", utc(2026, 3, 1, 10), utc(2026, 3, 1, 11))
        self.assertEqual(op.calls[0].data.decode(), (
            'from(bucket:"home_assistant") '
            "|> range(start: 2026-03-01T10:00:00Z, stop: 2026-03-01T11:00:00Z) "
            '|> filter(fn: (r) => r.entity_id == "sensor_t3" and r._field == "value") '
            "|> group() |> aggregateWindow(every: 15m, fn: last, createEmpty: true) "
            "|> fill(usePrevious: true)"))

    def test_field_in_latest_flux(self):
        store, op = make(csv_rows(("2026-03-01T10:00:00Z", "40")))
        got = store.latest("sensor_hp", utc(2026, 3, 1), field="temperature")
        self.assertEqual(got, (utc(2026, 3, 1, 10), 40.0))
        body = op.calls[0].data.decode()
        self.assertIn('r._field == "temperature"', body)
        self.assertNotIn('r._field == "value"', body)

    def test_field_in_at_slots_flux(self):
        store, op = make(csv_rows(("2026-03-01T10:00:00Z", "2")))
        store.at_slots("sensor_hp", utc(2026, 3, 1, 10), utc(2026, 3, 1, 11), field="power_kw")
        body = op.calls[0].data.decode()
        self.assertIn('r._field == "power_kw"', body)
        self.assertNotIn('r._field == "value"', body)


class LatestMany(unittest.TestCase):
    def test_one_request_newest_per_id_missing_absent(self):
        store, op = make(many_rows(
            ("2026-03-01T10:00:00Z", "20.0", "sensor_a"),
            ("2026-03-01T11:00:00Z", "21.0", "sensor_a"),
            ("2026-03-01T09:00:00Z", "19.0", "sensor_a"),
        ))
        got = store.latest_many(["sensor_a", "sensor_b"], utc(2026, 3, 1))
        self.assertEqual(got, {"sensor_a": (utc(2026, 3, 1, 11), 21.0)})
        self.assertNotIn("sensor_b", got)
        self.assertEqual(len(op.calls), 1)
        body = op.calls[0].data.decode()
        self.assertIn('r.entity_id == "sensor_a"', body)
        self.assertIn('r.entity_id == "sensor_b"', body)
        self.assertIn('r._field == "value"', body)
        self.assertIn("2026-03-01T00:00:00Z", body)

    def test_two_tables_for_one_entity(self):
        text = (many_rows(("2026-03-01T10:00:00Z", "5", "sensor_c"))
                + "\r\n" + many_rows(("2026-03-01T12:00:00Z", "7", "sensor_c")))
        store, op = make(text)
        got = store.latest_many(["sensor_c"], utc(2026, 3, 1))
        self.assertEqual(got, {"sensor_c": (utc(2026, 3, 1, 12), 7.0)})
        self.assertEqual(len(op.calls), 1)

    def test_field_in_flux(self):
        store, op = make(many_rows())
        store.latest_many(["sensor_a"], utc(2026, 3, 1), field="temperature")
        self.assertIn('r._field == "temperature"', op.calls[0].data.decode())

    def test_empty_list_no_request(self):
        store, op = make()
        self.assertEqual(store.latest_many([], utc(2026, 3, 1)), {})
        self.assertEqual(op.calls, [])


class BadInput(unittest.TestCase):
    def calls(self, store, entity_id, field):
        t0, t1 = utc(2026, 1, 1), utc(2026, 1, 2)
        return [
            lambda: store.latest(entity_id, t0, field=field),
            lambda: store.at_slots(entity_id, t0, t1, field=field),
            lambda: store.latest_many(["sensor_ok", entity_id], t0, field=field),
        ]

    def test_bad_entity_id(self):
        for bad in ('a"b', "x y"):
            store, op = make()
            for call in self.calls(store, bad, "value"):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    call()
            self.assertEqual(op.calls, [])

    def test_bad_field(self):
        for bad in ("value) or", 'v"x', ""):
            store, op = make()
            for call in self.calls(store, "sensor_ok", bad):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    call()
            self.assertEqual(op.calls, [])


class FakeMatchesProtocol(unittest.TestCase):
    def test_same_signatures(self):
        import inspect
        from energy_automation.planner.store import Store
        from tests.fakes import FakeStore
        for name in ("prices", "latest", "at_slots", "latest_many", "planned", "write"):
            with self.subTest(name=name):
                self.assertEqual(inspect.signature(getattr(Store, name)),
                                 inspect.signature(getattr(FakeStore, name)))

    def test_fake_other_field(self):
        from tests.fakes import FakeStore
        fake = FakeStore(readings={
            "sensor_hp": [(utc(2026, 3, 1, 10), 1.0)],
            "sensor_hp:temperature": [(utc(2026, 3, 1, 10), 45.0)],
        })
        since = utc(2026, 3, 1)
        self.assertEqual(fake.latest("sensor_hp", since, field="temperature"),
                         (utc(2026, 3, 1, 10), 45.0))
        self.assertEqual(fake.latest("sensor_hp", since), (utc(2026, 3, 1, 10), 1.0))
        self.assertEqual(fake.at_slots("sensor_hp", since, utc(2026, 3, 2), field="temperature"),
                         [(utc(2026, 3, 1, 10), 45.0)])
        self.assertEqual(fake.latest_many(["sensor_hp", "sensor_x"], since, field="temperature"),
                         {"sensor_hp": (utc(2026, 3, 1, 10), 45.0)})


if __name__ == "__main__":
    unittest.main()
