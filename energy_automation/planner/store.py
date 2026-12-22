"""Store interface and InfluxDB client (standard library only)."""
from __future__ import annotations

import csv
import re
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Callable, Mapping, Protocol, Sequence

Reading = tuple[datetime, float]

_ENTITY = re.compile(r"[A-Za-z0-9_]+")
_FRACTION = re.compile(r"\.(\d+)")


class StoreError(Exception):
    """A request to InfluxDB failed. The text never holds request headers."""


class Store(Protocol):
    def prices(self, start: datetime, stop: datetime) -> list[Reading]: ...

    def latest(self, entity_id: str, since: datetime, *,
               field: str = "value") -> Reading | None: ...

    def at_slots(self, entity_id: str, start: datetime, stop: datetime, *,
                 field: str = "value") -> list[Reading]: ...

    def latest_many(self, entity_ids: Sequence[str], since: datetime, *,
                    field: str = "value") -> dict[str, Reading]: ...

    def planned(self, start: datetime, stop: datetime) -> list[tuple[datetime, bool]]: ...

    def write(self, lines: Sequence[str]) -> None: ...


def parse_csv(text: str) -> list[dict[str, str]]:
    """Parse Influx annotated CSV into one dict per data row.

    Lines starting with `#` and empty lines are skipped. A header line starts
    each table: the first row after the start of the text or after a blank line.
    """
    rows: list[dict[str, str]] = []
    header: list[str] | None = None
    for raw in text.splitlines():
        if not raw.strip():
            header = None
            continue
        if raw.startswith("#"):
            continue
        cells = next(csv.reader([raw]))
        if header is None:
            header = cells
            continue
        rows.append(dict(zip(header, cells)))
    return rows


def _escape(value: str, chars: str) -> str:
    for c in chars:
        value = value.replace(c, "\\" + c)
    return value


def _field(value: bool | float | str) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return repr(float(value))


def line(measurement: str, tags: Mapping[str, str], fields: Mapping[str, bool | float | str],
         time: datetime) -> str:
    """One line-protocol line, time in whole seconds."""
    key_chars = ", ="
    head = _escape(measurement, key_chars)
    for k, v in tags.items():
        head += "," + _escape(k, key_chars) + "=" + _escape(v, key_chars)
    body = ",".join(_escape(k, key_chars) + "=" + _field(v) for k, v in fields.items())
    return f"{head} {body} {int(time.timestamp())}"


def _flux_time(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_time(text: str) -> datetime:
    text = _FRACTION.sub(lambda m: "." + m.group(1)[:6].ljust(6, "0"), text)
    t = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return t.replace(tzinfo=timezone.utc) if t.tzinfo is None else t.astimezone(timezone.utc)


def _reason(reason: object) -> str:
    """A URLError's reason without anything that could hold a header: the OS error's
    text when it is one, else the exception type."""
    if isinstance(reason, OSError) and reason.strerror:
        return reason.strerror
    return reason if isinstance(reason, str) else type(reason).__name__


def _default_opener(req: urllib.request.Request, timeout: float) -> bytes:
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
        return resp.read()


class InfluxStore:
    def __init__(self, url: str, org: str, token: str, *,
                 opener: Callable[[urllib.request.Request, float], bytes] | None = None,
                 timeout: float = 20.0) -> None:
        self._url = url.rstrip("/")
        self._org = org
        self._token = token
        self._opener = opener or _default_opener
        self._timeout = timeout

    def __repr__(self) -> str:
        return f"InfluxStore(url={self._url!r}, org={self._org!r})"

    # -- transport ---------------------------------------------------------

    def _send(self, path: str, body: str, content_type: str, accept: str | None) -> str:
        headers = {"Authorization": f"Token {self._token}", "Content-Type": content_type}
        if accept:
            headers["Accept"] = accept
        req = urllib.request.Request(
            self._url + path, data=body.encode("utf-8"), headers=headers, method="POST")
        try:
            out = self._opener(req, self._timeout)
        except urllib.error.HTTPError as exc:
            # Status code and reason only: never the request.
            raise StoreError(f"InfluxDB request failed: HTTP {exc.code} {exc.reason}") from None
        except urllib.error.URLError as exc:
            raise StoreError(f"InfluxDB request failed: {_reason(exc.reason)}") from None
        except Exception as exc:
            # Only the exception type: its text may carry header values.
            raise StoreError(f"InfluxDB request failed ({type(exc).__name__})") from None
        if isinstance(out, bytes):
            return out.decode("utf-8")
        return out or ""

    def _query(self, flux: str) -> list[dict[str, str]]:
        text = self._send(f"/api/v2/query?orgID={self._org}", flux,
                          "application/vnd.flux", "application/csv")
        return parse_csv(text)

    @staticmethod
    def _check(entity_id: str) -> str:
        if not _ENTITY.fullmatch(entity_id):
            raise ValueError("invalid entity id")
        return entity_id

    @staticmethod
    def _check_field(field: str) -> str:
        if not isinstance(field, str) or not _ENTITY.fullmatch(field):
            raise ValueError("invalid field")
        return field

    @staticmethod
    def _readings(rows: Sequence[Mapping[str, str]]) -> list[Reading]:
        out: list[Reading] = []
        for r in rows:
            if r.get("_value", "") == "" or not r.get("_time"):
                continue
            out.append((_parse_time(r["_time"]), float(r["_value"])))
        return out

    # -- reads -------------------------------------------------------------

    def prices(self, start: datetime, stop: datetime) -> list[Reading]:
        flux = (
            'from(bucket:"tibber_data") '
            f"|> range(start: {_flux_time(start)}, stop: {_flux_time(stop)}) "
            '|> filter(fn: (r) => r._measurement == "future-cost-sek-per-kwh" '
            'and r._field == "future_cost")'
        )
        return self._readings(self._query(flux))

    def latest(self, entity_id: str, since: datetime, *,
               field: str = "value") -> Reading | None:
        self._check(entity_id)
        self._check_field(field)
        flux = (
            'from(bucket:"home_assistant") '
            f"|> range(start: {_flux_time(since)}) "
            f'|> filter(fn: (r) => r.entity_id == "{entity_id}" and r._field == "{field}") '
            "|> group() |> last()"
        )
        got = self._readings(self._query(flux))
        return max(got) if got else None

    def at_slots(self, entity_id: str, start: datetime, stop: datetime, *,
                 field: str = "value") -> list[Reading]:
        self._check(entity_id)
        self._check_field(field)
        flux = (
            'from(bucket:"home_assistant") '
            f"|> range(start: {_flux_time(start)}, stop: {_flux_time(stop)}) "
            f'|> filter(fn: (r) => r.entity_id == "{entity_id}" and r._field == "{field}") '
            "|> group() |> aggregateWindow(every: 15m, fn: last, createEmpty: true) "
            "|> fill(usePrevious: true)"
        )
        return self._readings(self._query(flux))

    def latest_many(self, entity_ids: Sequence[str], since: datetime, *,
                    field: str = "value") -> dict[str, Reading]:
        """Newest reading per entity id in one query. Ids with no row are absent."""
        if isinstance(entity_ids, str):
            raise ValueError("entity_ids must be a sequence of ids, not one string")
        ids = [self._check(e) for e in entity_ids]
        self._check_field(field)
        if not ids:
            return {}
        wanted = " or ".join(f'r.entity_id == "{e}"' for e in dict.fromkeys(ids))
        flux = (
            'from(bucket:"home_assistant") '
            f"|> range(start: {_flux_time(since)}) "
            f'|> filter(fn: (r) => r._field == "{field}" and ({wanted})) '
            '|> group(columns: ["entity_id"]) |> sort(columns: ["_time"]) |> last() '
            '|> keep(columns: ["_time", "_value", "entity_id"])'
        )
        out: dict[str, Reading] = {}
        wanted_ids = set(ids)
        for r in self._query(flux):
            eid = r.get("entity_id", "")
            if eid not in wanted_ids or r.get("_value", "") == "" or not r.get("_time"):
                continue
            got = (_parse_time(r["_time"]), float(r["_value"]))
            if eid not in out or got[0] > out[eid][0]:
                out[eid] = got
        return out

    def planned(self, start: datetime, stop: datetime) -> list[tuple[datetime, bool]]:
        flux = (
            'from(bucket:"energy_plan") '
            f"|> range(start: {_flux_time(start)}, stop: {_flux_time(stop)}) "
            '|> filter(fn: (r) => r._measurement == "water_battery" and r._field == "Planned")'
        )
        out: list[tuple[datetime, bool]] = []
        for r in self._query(flux):
            v = r.get("_value", "").strip().lower()
            if v in ("true", "false") and r.get("_time"):
                out.append((_parse_time(r["_time"]), v == "true"))
        return out

    # -- writes ------------------------------------------------------------

    def write(self, lines: Sequence[str]) -> None:
        if not lines:
            return
        self._send(f"/api/v2/write?org={self._org}&bucket=energy_plan&precision=s",
                   "\n".join(lines), "text/plain; charset=utf-8", None)
